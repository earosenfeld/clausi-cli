"""Local scan orchestration: runs files through an AI provider concurrently,
with on-disk caching, and post-processes findings for report generation.
"""

import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

from clausi.core.ai_provider import (
    EST_OUTPUT_TOKENS_PER_CALL,
    MAX_ANALYSIS_TOKENS,
    AIProvider,
    AIProviderError,
    analysis_fingerprint,
    build_prompt,
    estimate_tokens,
    prompt_overhead_tokens,
)
from clausi.core.cache import LocalCache

# Characters of a file actually sent for analysis. 8,000 (~2k tokens) was set
# when context windows were small and cut 25 of 86 files on a real repository -
# one at 44% coverage - which for a compliance scan means "not examined" for the
# majority of the file. 60,000 (~15k tokens) covers essentially all hand-written
# source at a cost that is still dominated by the clause text. Files past this
# are still truncated, and still disclosed as truncated in the manifest and both
# reports. Override with scan.max_file_chars in ~/.clausi/config.yml.
MAX_FILE_CHARS = 60000
MAX_WORKERS = 8

# Anthropic will not cache a prefix shorter than roughly this, and does so
# silently - a small regulation simply gets the old, uncached behaviour.
MIN_CACHEABLE_TOKENS = 1024

# A cache hit costs nothing and spends no tokens.
NO_USAGE = {
    "prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0,
    "cache_read_tokens": 0, "cache_write_tokens": 0,
}

# The canonical severity ladder, low to high. Everything downstream - report
# grouping, the --min-severity filter, risk scoring - assumes a value from this
# list, so normalization happens once, at the provider boundary.
SEVERITY_ORDER = ["info", "low", "medium", "high", "critical"]

# A model returns whatever word it likes. The prompt asks for lowercase
# severities but shows "High|Medium|Low" for finding_certainty a few lines
# later, so capitalized values arrive routinely. Anything unrecognized becomes
# UNKNOWN_SEVERITY rather than raising: the scan is already paid for by the
# time findings are post-processed, and one odd word must not cost the user
# the whole run.
SEVERITY_MAP = {
    "warning": "medium",
    "moderate": "medium",
    "informational": "info",
    "information": "info",
    "note": "info",
    "minor": "low",
    "major": "high",
    "severe": "critical",
    "blocker": "critical",
    "blocking": "critical",
}
UNKNOWN_SEVERITY = "medium"


def normalize_severity(raw: Any) -> str:
    """Map a provider's severity word onto SEVERITY_ORDER. Never raises."""
    if raw is None:
        return UNKNOWN_SEVERITY
    value = str(raw).strip().lower()
    value = SEVERITY_MAP.get(value, value)
    return value if value in SEVERITY_ORDER else UNKNOWN_SEVERITY


# Clauses treated as architecture/governance-level - findings against them
# get their remediation effort bumped up (never down). Keyed by regulation name
# because clause IDs repeat across packs (EU AI Act and GDPR both have an
# "Article-15"). IDs must match `id:` in data/regulations/*.yml exactly: until
# 2026-12-04 this list used IDs like "EUAIA-9" that never existed, so it never
# matched anything.
ARCHITECTURE_GOVERNANCE_CLAUSES: Dict[str, Tuple[str, ...]] = {
    "EU AI Act": ("Article-9", "Article-10", "Article-12", "Article-14"),
    "GDPR": ("Article-25", "Article-32", "Article-35"),
    "ISO/IEC 42001:2023": ("Clause-4", "Clause-5", "Clause-6"),
    "HIPAA": ("Security-Rule-164.308", "Security-Rule-164.316"),
    "SOC 2": ("CC6-Logical-Access", "CC7-System-Operations"),
}

EFFORT_BUMP_KEYWORDS = (
    "risk management system", "policy program", "data retention program",
    "governance framework", "compliance framework", "audit trail",
    "documentation system",
)

EFFORT_ORDER = ["Low", "Medium", "High"]


def _confidence_to_certainty(confidence: float) -> str:
    if confidence >= 0.8:
        return "High"
    if confidence >= 0.5:
        return "Medium"
    return "Low"


def _remap_finding(raw: Dict[str, Any], file_path: str) -> Dict[str, Any]:
    """Map a provider's raw JSON finding into the report-generator schema."""
    reported_severity = raw.get("severity", "medium")
    severity = normalize_severity(reported_severity)
    try:
        confidence = float(raw.get("confidence", 0.5))
    except (TypeError, ValueError):
        confidence = 0.5
    line_start = raw.get("line_start")
    line_end = raw.get("line_end")
    location = f"lines {line_start}-{line_end}" if line_start else "N/A"

    def bounded_score(value):
        try:
            score = int(value)
        except (TypeError, ValueError):
            return None
        return score if 1 <= score <= 5 else None

    return {
        "clause_id": raw.get("clause_id", ""),
        "violation": True,
        "severity": severity,
        # Kept when we had to reinterpret the model's word, so a reader can see
        # what it actually said.
        "severity_reported": (
            str(reported_severity) if str(reported_severity) != severity else ""
        ),
        "location": location,
        "explanation": raw.get("violation", ""),
        "statement": raw.get("clause_text", ""),
        "recommended_solution": raw.get("recommendation", ""),
        "code_snippet": raw.get("code_snippet", ""),
        "file_path": file_path,
        "confidence": confidence,
        "auto_fixable": bool(raw.get("auto_fixable", False)),
        "evidence": raw.get("evidence", ""),
        "finding_certainty": raw.get("finding_certainty") or _confidence_to_certainty(confidence),
        "remediation_complexity": raw.get("remediation_complexity", "Medium"),
        "responsible_party": raw.get("responsible_party", "Engineering"),
        "why_this_matters": raw.get("why_this_matters", ""),
        "business_impact": raw.get("business_impact", ""),
        "impact_score": bounded_score(raw.get("impact_score")),
        "likelihood_score": bounded_score(raw.get("likelihood_score")),
        "risk_rationale": raw.get("risk_rationale", ""),
        "verification_criteria": raw.get("verification_criteria", ""),
        "cached": False,
    }


def apply_effort_bumping(findings: List[Dict[str, Any]],
                         regulation: str = "") -> List[Dict[str, Any]]:
    """Escalate remediation_complexity for findings that look architecturally significant."""
    counts_by_clause: Dict[str, int] = {}
    for f in findings:
        if f.get("clause_id") == "TOKEN-USAGE":
            continue
        clause_id = f.get("clause_id", "")
        counts_by_clause[clause_id] = counts_by_clause.get(clause_id, 0) + 1

    for f in findings:
        clause_id = f.get("clause_id", "")
        if clause_id == "TOKEN-USAGE":
            continue

        should_bump = False
        if counts_by_clause.get(clause_id, 0) > 3:
            should_bump = True
        if clause_id in ARCHITECTURE_GOVERNANCE_CLAUSES.get(regulation, ()):
            should_bump = True
        text = f"{f.get('explanation', '')} {f.get('statement', '')}".lower()
        if any(keyword in text for keyword in EFFORT_BUMP_KEYWORDS):
            should_bump = True

        if should_bump:
            current = f.get("remediation_complexity", "Medium")
            idx = EFFORT_ORDER.index(current) if current in EFFORT_ORDER else 1
            if idx < len(EFFORT_ORDER) - 1:
                f["effort_bumped"] = True
                f["effort_original"] = current
                f["remediation_complexity"] = EFFORT_ORDER[idx + 1]

    return findings


def select_clauses(clauses: List[Dict[str, Any]],
                    include: Optional[List[str]] = None,
                    exclude: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Apply --include/--exclude scoping. Shared so the estimate and the scan
    can never disagree about which clauses are in play."""
    if include:
        return [c for c in clauses if c.get("id") in include]
    if exclude:
        return [c for c in clauses if c.get("id") not in exclude]
    return clauses


VALID_ABSTENTION_REASONS = {
    "not_applicable", "not_observable_in_code", "insufficient_context",
}


def _compact(text: str) -> str:
    key = "".join(ch for ch in str(text).lower() if ch.isalnum())
    if key.startswith("art") and not key.startswith("article"):
        key = "article" + key[3:]  # "Art. 14" -> "article14"
    return key


def canonical_clause_id(raw_id: Any, clauses: List[Dict[str, Any]]) -> str:
    """The pack's own ID for whatever form of it the model returned.

    Models write "Article 14", "article-14" or "EU AI Act Article-14" for
    "Article-14". A finding whose ID matches no clause drops out of the
    traceability matrix and the per-clause counts, so map spacing, case and
    a leading regulation name back onto the real ID. Anything still
    ambiguous or unknown is returned unchanged.
    """
    raw = str(raw_id or "").strip()
    ids = [str(c.get("id", "")) for c in clauses if c.get("id")]
    if not raw or raw in ids:
        return raw
    key = _compact(raw)
    by_key = {_compact(i): i for i in ids}
    if key in by_key:
        return by_key[key]
    suffix = [real for k, real in by_key.items() if k and key.endswith(k)]
    return suffix[0] if len(suffix) == 1 else raw


def _remap_not_assessed(raw_entries: Any, file_path: str) -> List[Dict[str, Any]]:
    """Normalize the model's abstentions.

    A clause the model could not judge is not a clean clause. Silence used to be
    the only way to express that, and silence is indistinguishable from "no
    violation found" - which is exactly the false clean result a compliance
    report must never produce.
    """
    entries = []
    for raw in (raw_entries or []):
        if not isinstance(raw, dict):
            continue
        reason = str(raw.get("reason", "")).strip().lower()
        entries.append({
            "file_path": file_path,
            "clause_id": str(raw.get("clause_id", "")).strip(),
            "reason": reason if reason in VALID_ABSTENTION_REASONS else "insufficient_context",
            "explanation": str(raw.get("explanation", "")).strip(),
        })
    return entries


def scoped_content(content: str, max_file_chars: int = MAX_FILE_CHARS) -> str:
    """The text actually sent for a file - truncation included.

    Shared by the estimator and the scan so a quote can never be based on more
    content than the scan will send.
    """
    if len(content) > max_file_chars:
        return content[:max_file_chars] + "\n... [TRUNCATED] ..."
    return content


def estimate_scan(files: List[Dict[str, Any]], regulation: str,
                   clauses: List[Dict[str, Any]], provider: AIProvider,
                   max_file_chars: int = MAX_FILE_CHARS,
                   passes: int = 1) -> Dict[str, Any]:
    """Estimate one regulation's scan. Returns per-file and total figures.

    Counts what is actually sent: the prompt scaffold for every file plus the
    (possibly truncated) file text, and a flat per-call output allowance.
    """
    overhead = prompt_overhead_tokens(regulation, clauses)
    # With prompt caching the scaffold is written once and then read back at a
    # tenth of the price for every remaining file - which on small source files
    # is most of the bill. Quoting the full rate for every file would now
    # overstate a Claude scan by roughly the cache discount.
    cached = getattr(provider, "supports_prompt_caching", lambda: False)()
    per_file = []
    for index, file_data in enumerate(files):
        overhead_tokens = overhead
        cache_read = cache_write = 0
        if cached and overhead >= MIN_CACHEABLE_TOKENS:
            overhead_tokens = 0
            if index == 0:
                cache_write = overhead
            else:
                cache_read = overhead
        input_tokens = overhead_tokens + estimate_tokens(
            scoped_content(file_data["content"], max_file_chars)
        )
        # Every pass is a full request: N passes cost N times as much.
        multiplier = max(1, passes)
        input_tokens *= multiplier
        cache_read *= multiplier
        output_tokens = EST_OUTPUT_TOKENS_PER_CALL * multiplier
        per_file.append({
            "path": file_data["path"],
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "cost": provider.estimate_cost(input_tokens, output_tokens,
                                            cache_read, cache_write),
        })
    return {
        "prompt_overhead_tokens": overhead,
        "prompt_caching": cached and overhead >= MIN_CACHEABLE_TOKENS,
        "cache_read_tokens": sum(f["cache_read_tokens"] for f in per_file),
        "cache_write_tokens": sum(f["cache_write_tokens"] for f in per_file),
        "per_file": per_file,
        "input_tokens": sum(f["input_tokens"] for f in per_file),
        "output_tokens": sum(f["output_tokens"] for f in per_file),
        "cost": sum(f["cost"] for f in per_file),
    }


class CostBudgetExceeded(AIProviderError):
    """Raised instead of making a call that would push spend past --max-cost."""


def worst_case_cost(provider: AIProvider, regulation: str, clauses: List[Dict[str, Any]],
                    file_path: str, content: str) -> float:
    """The most one analysis call can cost.

    A token is never shorter than one byte, and MAX_ANALYSIS_TOKENS caps the
    reply. Input is priced both plain and as a cache write; the dearer wins.
    """
    prompt = build_prompt(regulation, clauses, file_path, content)
    input_tokens = len(prompt.encode("utf-8", "replace")) + 1000  # plus message wrapping
    return max(
        provider.estimate_cost(input_tokens, MAX_ANALYSIS_TOKENS),
        provider.estimate_cost(0, MAX_ANALYSIS_TOKENS, 0, input_tokens),
    )


class CostBudget:
    """Enforces --max-cost against money actually spent, not just the quote.

    The pre-scan estimate is a guess, so each call reserves the most it can
    cost before it starts and settles to its real cost afterwards. Calls that
    do not fit wait for the ones in flight to settle, and are refused once
    nothing is left to wait for. Cache hits cost nothing and are never counted.
    """

    def __init__(self, limit: Optional[float]):
        self.limit = limit
        self.spent = 0.0
        self.stopped = False
        self.exceeded = False
        self._in_flight = 0
        self._settled = threading.Condition()

    def reserve(self, worst_case: float) -> None:
        """Claim room for one call, or raise if it could break the ceiling."""
        if self.limit is None:
            return
        with self._settled:
            while self.spent + worst_case > self.limit and self._in_flight:
                self._settled.wait()
            if self.spent + worst_case > self.limit:
                self.stopped = True
                raise CostBudgetExceeded(
                    f"skipped to stay under --max-cost ${self.limit:.2f} "
                    f"(${self.spent:.4f} spent, and this file could cost up to ${worst_case:.4f})"
                )
            self.spent += worst_case
            self._in_flight += 1

    def record(self, worst_case: float, actual: float) -> None:
        """Settle a call: swap its reservation for what it really cost."""
        if self.limit is None:
            return
        with self._settled:
            self.spent += actual - worst_case
            self._in_flight -= 1
            if self.spent > self.limit + 1e-9:
                self.exceeded = True
            self._settled.notify_all()


def analyze_file(provider: AIProvider, cache: LocalCache, regulation: str,
                  clauses: List[Dict[str, Any]], clause_ids: Optional[List[str]],
                  file_data: Dict[str, Any], budget: Optional["CostBudget"] = None,
                  max_file_chars: int = MAX_FILE_CHARS,
                  passes: int = 1, pass_workers: int = 1):
    """Analyze a single file, using the cache when possible.

    Returns (findings, prompt_tokens, completion_tokens, cost).
    """
    file_path = file_data["path"]
    content = scoped_content(file_data["content"], max_file_chars)

    cache_key = cache.generate_cache_key(
        content, regulation, clauses=clause_ids, provider=provider.name,
        model=provider.model, analysis_fingerprint=analysis_fingerprint(clauses),
        # A 3-pass consensus result is not interchangeable with a 1-pass one.
        passes=passes,
    )

    def _from_cache(entry):
        findings = entry["findings"]
        for f in findings:
            f["file_path"] = file_path
            f["cached"] = True
        # Identical content in another file reuses this cache entry.
        abstentions = _remap_not_assessed(entry.get("not_assessed"), file_path)
        return findings, dict(NO_USAGE), abstentions

    cached = cache.get(cache_key)
    if cached is not None:
        return _from_cache(cached)

    # Identical content scanned concurrently shares one cache key. Serialize on
    # it so only the first worker pays for the API call and the rest reuse the
    # result - which also keeps duplicate files from getting different findings
    # out of a non-deterministic model.
    with cache.key_lock(cache_key):
        cached = cache.peek(cache_key)
        if cached is not None:
            return _from_cache(cached)

        # A default scan already paid for one pass of this exact file. Count it
        # as the first of N instead of buying it again, so asking for more
        # passes after a first look costs only the extra ones.
        seed_pass = None
        if passes > 1:
            seed_pass = cache.peek_single_pass(cache.generate_cache_key(
                content, regulation, clauses=clause_ids, provider=provider.name,
                model=provider.model, analysis_fingerprint=analysis_fingerprint(clauses),
                passes=1,
            ))

        # The budget is checked inside, per call: a cache hit costs nothing and
        # must never be refused for budget reasons.
        return _analyze_uncached(
            provider, cache, regulation, clauses, file_path, content, cache_key,
            passes=passes, seed_pass=seed_pass, pass_workers=pass_workers, budget=budget,
        )


def _line_span(finding: Dict[str, Any]):
    """(start, end) lines a finding cites, or None when it names no lines."""
    match = re.search(r"(\d+)(?:\s*-\s*(\d+))?", str(finding.get("location") or ""))
    if not match:
        return None
    start = int(match.group(1))
    return start, max(start, int(match.group(2) or start))


# Two passes' findings on one clause are the same finding when their cited
# lines overlap or sit within this many lines of each other.
SAME_FINDING_LINES = 10


def _same_finding(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    span_a, span_b = _line_span(a), _line_span(b)
    if span_a is None or span_b is None:
        return True  # nothing to tell them apart by; one clause, one finding
    return span_a[0] <= span_b[1] + SAME_FINDING_LINES and span_b[0] <= span_a[1] + SAME_FINDING_LINES


def merge_passes(pass_findings: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Merge repeated analyses of one file into findings with a detection rate.

    Measured 2026-09-01 over 10 identical runs of one fixture file: the number
    of findings was stable (3 in 9 runs, 0 in one) but which clauses were
    flagged was not - Article-12 in 90% of runs, Article-13 70%, Article-14
    60%, Article-9 50%. A single pass is therefore a sample, not a
    measurement. Each finding records how many passes saw it, so a reader can
    tell a consistent finding from a coin flip.

    Findings are matched across passes by clause AND cited lines. Until
    2026-12-04 they were matched by clause alone - even within one pass - so a
    file with two separate gaps under one clause (no logging at line 5, logs
    deleted at line 80) reported only one of them.
    """
    total = len(pass_findings)
    clusters: List[Dict[str, Any]] = []  # {"best": finding, "members": [...], "passes": set()}

    for pass_index, findings in enumerate(pass_findings):
        for finding in findings:
            clause = finding.get("clause_id", "")
            home = None
            for cluster in clusters:
                if cluster["clause"] != clause or pass_index in cluster["passes"]:
                    continue
                if any(_same_finding(finding, member) for member in cluster["members"]):
                    home = cluster
                    break
            if home is None:
                home = {"clause": clause, "best": finding, "members": [], "passes": set()}
                clusters.append(home)
            home["members"].append(finding)
            home["passes"].add(pass_index)
            # Keep the most confident rendering; the others say the same thing less well.
            if _confidence(finding) > _confidence(home["best"]):
                home["best"] = finding

    merged = []
    for cluster in clusters:
        finding = cluster["best"]
        count = len(cluster["passes"])
        finding["detection_passes"] = total
        finding["detection_count"] = count
        finding["detection_rate"] = round(count / total, 2) if total else 0.0
        merged.append(finding)
    return merged


def _confidence(finding: Dict[str, Any]) -> float:
    try:
        return float(finding.get("confidence", 0.0))
    except (TypeError, ValueError):
        return 0.0


def _add_usage(provider, totals: Dict[str, Any], result: Dict[str, Any]) -> float:
    """Add one billed reply to `totals`. Returns what it cost."""
    counts = {key: result.get(key, 0) or 0 for key in (
        "prompt_tokens", "completion_tokens", "cache_read_tokens", "cache_write_tokens")}
    cost = provider.estimate_cost(*counts.values())
    for key, count in counts.items():
        totals[key] += count
    totals["cost"] += cost
    return cost


def _run_passes(provider, regulation, clauses, file_path, content, count: int, workers: int,
                totals: Dict[str, Any], budget: Optional["CostBudget"] = None):
    """Yield `count` analyses of one file.

    In parallel only for a local agent CLI, which has no per-token bill: for an
    API key, running passes one after another lets passes 2..N read the
    provider's prompt cache, and running them at once would pay full price for
    each. Serial is also the fallback when there is no spare worker capacity.
    """
    from clausi.core.ai_provider import LocalAgentProvider

    lock = threading.Lock()
    metered = budget is not None and budget.limit is not None
    worst_case = worst_case_cost(provider, regulation, clauses, file_path, content) if metered else 0.0

    def one():
        if metered:
            budget.reserve(worst_case)
        cost = 0.0
        try:
            result = provider.analyze_code(regulation, clauses, file_path, content)
            with lock:
                cost = _add_usage(provider, totals, result)
            return result
        except AIProviderError as e:
            # An unusable reply is billed like any other. A call that got no
            # reply has no usage and releases its whole reservation.
            if e.usage:
                with lock:
                    cost = _add_usage(provider, totals, e.usage)
            raise
        finally:
            if metered:
                budget.record(worst_case, cost)

    if count > 1 and workers > 1 and isinstance(provider, LocalAgentProvider):
        with ThreadPoolExecutor(max_workers=min(workers, count)) as pool:
            futures = [pool.submit(one) for _ in range(count)]
            for future in futures:
                yield future.result()
        return
    for _ in range(count):
        yield one()


def _analyze_uncached(provider, cache, regulation, clauses, file_path, content,
                       cache_key, passes: int = 1,
                       seed_pass: Optional[Dict[str, Any]] = None,
                       pass_workers: int = 1, budget: Optional["CostBudget"] = None):
    """Call the provider and cache the result. Caller holds the key lock.

    `seed_pass` is an earlier single-pass result for the same content; when
    given it stands in for the first pass, so only the remaining passes call
    the provider.
    """
    pass_findings = []
    abstentions = {}

    def record_abstentions(result):
        # A later pass cannot erase a coverage gap in an earlier one. Count
        # each file/clause pair once, even when multiple passes abstained.
        for entry in _remap_not_assessed(result.get("not_assessed"), file_path):
            clause_id = canonical_clause_id(entry["clause_id"], clauses)
            entry["clause_id"] = clause_id
            abstentions[clause_id] = entry

    totals = dict(NO_USAGE)
    remaining = max(1, passes)

    if seed_pass is not None:
        seeded = []
        for finding in seed_pass.get("findings") or []:
            finding = dict(finding)
            finding["file_path"] = file_path
            # Belongs to the 1-pass entry it came from; merge_passes restates it.
            for stale in ("cached", "detection_passes", "detection_count", "detection_rate"):
                finding.pop(stale, None)
            seeded.append(finding)
        pass_findings.append(seeded)
        record_abstentions(seed_pass)
        remaining -= 1

    results = _run_passes(provider, regulation, clauses, file_path, content,
                          remaining, pass_workers, totals, budget)
    try:
        results = list(results)
    except Exception as e:
        e.billed = totals  # earlier passes of this file were still paid for
        raise

    for result in results:
        remapped = [_remap_finding(raw, file_path) for raw in result["findings"]]
        for finding in remapped:
            canonical = canonical_clause_id(finding["clause_id"], clauses)
            if canonical != finding["clause_id"]:
                finding["clause_id_reported"] = finding["clause_id"]
                finding["clause_id"] = canonical
        pass_findings.append(remapped)
        record_abstentions(result)

    findings = merge_passes(pass_findings)
    not_assessed = list(abstentions.values())

    prompt_tokens = totals["prompt_tokens"]
    completion_tokens = totals["completion_tokens"]
    for f in findings:
        f["prompt_tokens"] = prompt_tokens
        f["completion_tokens"] = completion_tokens
        f["total_tokens"] = prompt_tokens + completion_tokens
        f["model"] = provider.model
        f["provider"] = provider.name

    cache.set(cache_key, {"findings": findings, "not_assessed": not_assessed})
    return findings, totals, not_assessed


def run_scan(files: List[Dict[str, Any]], regulation: str, clauses: List[Dict[str, Any]],
             provider: AIProvider, cache: LocalCache,
             clauses_include: Optional[List[str]] = None,
             clauses_exclude: Optional[List[str]] = None,
             min_severity: str = "info",
             budget: Optional["CostBudget"] = None,
             max_file_chars: int = MAX_FILE_CHARS,
             passes: int = 1,
             on_progress=None) -> Dict[str, Any]:
    """Return findings, usage and the scope actually analyzed for this regulation."""
    scoped_clauses = select_clauses(clauses, clauses_include, clauses_exclude)
    clause_ids = [c["id"] for c in scoped_clauses if c.get("id")]
    cache_scope = clause_ids if (clauses_include or clauses_exclude) else None

    all_findings: List[Dict[str, Any]] = []
    all_not_assessed: List[Dict[str, Any]] = []
    analyzed_paths = set()
    scan_usage = dict(NO_USAGE)
    errors: List[str] = []

    # Spare capacity goes to running a file's passes side by side, keeping the
    # total in flight at MAX_WORKERS.
    pass_workers = max(1, min(passes, MAX_WORKERS // max(1, len(files))))

    def _work(file_data):
        return analyze_file(
            provider, cache, regulation, scoped_clauses, cache_scope, file_data,
            budget=budget, max_file_chars=max_file_chars, passes=passes, pass_workers=pass_workers,
        )

    def add_usage(usage):
        for key, amount in (usage or {}).items():
            scan_usage[key] += amount

    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, max(1, len(files)))) as executor:
        future_to_file = {executor.submit(_work, fd): fd for fd in files}
        completed = 0
        for future in as_completed(future_to_file):
            file_data = future_to_file[future]
            completed += 1
            try:
                findings, usage, not_assessed = future.result()
                all_findings.extend(findings)
                all_not_assessed.extend(not_assessed)
                add_usage(usage)
                analyzed_paths.add(file_data["path"])
            except AIProviderError as e:
                add_usage(getattr(e, "billed", None))
                errors.append(f"{file_data['path']}: {e}")
            except Exception as e:  # noqa: BLE001 - see below
                # Every API call in this scan is already paid for by the time a
                # worker raises. An unanticipated error on one file must cost
                # that file, not the user's entire run and every other file's
                # findings with it.
                add_usage(getattr(e, "billed", None))
                errors.append(
                    f"{file_data['path']}: unexpected {type(e).__name__}: {e}"
                )
            if on_progress:
                on_progress(completed, len(files), file_data["path"])

    try:
        all_findings = apply_effort_bumping(all_findings, regulation)
    except Exception as e:  # noqa: BLE001
        # Effort bumping is an enhancement, not the result. Losing it is a
        # degraded report; raising here would lose the report entirely.
        errors.append(f"remediation-effort scoring skipped: {type(e).__name__}: {e}")

    filtered_locations = []
    filtered_severities = []
    if min_severity in SEVERITY_ORDER and min_severity != "info":
        min_idx = SEVERITY_ORDER.index(min_severity)
        visible = []
        for finding in all_findings:
            if SEVERITY_ORDER.index(normalize_severity(finding.get("severity"))) >= min_idx:
                visible.append(finding)
            else:
                filtered_severities.append(normalize_severity(finding.get("severity")))
                # Keep enough identity to avoid closing hidden findings. Do
                # not include their descriptions or snippets in the report.
                filtered_locations.append({
                    key: finding.get(key) for key in ("file_path", "clause_id", "location")
                })
        all_findings = visible

    token_usage = {
        **scan_usage,
        "total_tokens": scan_usage["prompt_tokens"] + scan_usage["completion_tokens"],
        "provider": provider.name,
        "model": provider.model,
    }

    truncated = [
        {
            "path": fd["path"],
            "original_chars": len(fd["content"]),
            "analyzed_chars": max_file_chars,
        }
        for fd in files
        if fd["path"] in analyzed_paths and len(fd["content"]) > max_file_chars
    ]

    return {
        "findings": all_findings,
        "analyzed_paths": [f["path"] for f in files if f["path"] in analyzed_paths],
        "clause_ids": clause_ids,
        "filtered_count": len(filtered_locations),
        "filtered_locations": filtered_locations,
        "filtered_severities": filtered_severities,
        "failed_count": len(files) - len(analyzed_paths),
        "token_usage": token_usage,
        "cache_stats": cache.stats(),
        "errors": errors,
        "truncated": truncated,
        "not_assessed": all_not_assessed,
    }
