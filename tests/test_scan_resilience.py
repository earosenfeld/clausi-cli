"""A paid scan must survive bad provider output, transient errors, and stale caches.

Every test here corresponds to a way a completed, already-billed scan could
previously be lost or silently misreported.
"""

import contextlib
import os
import time
from pathlib import Path

import pytest

from clausi.core import compliance_analyzer
from clausi.core.ai_provider import (
    AIProviderError,
    analysis_fingerprint,
    call_with_retries,
    is_retryable,
)
from clausi.core import scanner
from clausi.core.cache import DEFAULT_TTL_SECONDS, LocalCache
from clausi.core.compliance_analyzer import normalize_severity, run_scan
from clausi.core.markdown_report import MarkdownGenerator
from clausi.core.pdf_report import PDFReportGenerator


class _NullCache:
    """A cache that never stores anything, so tests exercise the live path."""

    enabled = False

    def generate_cache_key(self, *args, **kwargs):
        return "test-key"

    def get(self, key):
        return None

    def peek(self, key):
        return None

    def peek_single_pass(self, key):
        return None

    def key_lock(self, key):
        return contextlib.nullcontext()

    def set(self, key, result):
        pass

    def stats(self):
        return {}


class _StubProvider:
    name = "stub"
    model = "stub-model"

    def __init__(self, findings=None, raises=None):
        self._findings = findings or []
        self._raises = raises

    def analyze_code(self, regulation, clauses, file_path, code):
        if self._raises:
            raise self._raises
        return {"findings": self._findings, "prompt_tokens": 10, "completion_tokens": 5}

    def estimate_cost(self, input_tokens, output_tokens, *args, **kwargs):
        return 0.0


FILES = [{"path": "a.py", "content": "print('x')"}]


# --- severity normalization ------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("Medium", "medium"),
    ("HIGH", "high"),
    ("  Critical  ", "critical"),
    ("warning", "medium"),
    ("moderate", "medium"),
    ("blocker", "critical"),
    ("minor", "low"),
    ("informational", "info"),
    ("nonsense", "medium"),
    (None, "medium"),
    (3, "medium"),
])
def test_normalize_severity_maps_every_input_onto_the_ladder(raw, expected):
    assert normalize_severity(raw) == expected


def test_capitalized_severity_does_not_destroy_the_scan():
    """Regression: severity_order.index("Medium") raised ValueError during
    post-processing, discarding every finding in an already-billed scan."""
    provider = _StubProvider([{"clause_id": "Article-9", "severity": "Medium", "confidence": 0.9}])
    result = run_scan(FILES, "EU AI Act", [], provider, _NullCache(), min_severity="low")

    assert len(result["findings"]) == 1
    assert result["findings"][0]["severity"] == "medium"
    assert result["findings"][0]["severity_reported"] == "Medium"


def test_min_severity_filter_uses_normalized_values():
    provider = _StubProvider([
        {"clause_id": "Article-9", "severity": "LOW"},
        {"clause_id": "Article-12", "severity": "Critical"},
    ])
    result = run_scan(FILES, "EU AI Act", [], provider, _NullCache(), min_severity="high")

    assert [f["severity"] for f in result["findings"]] == ["critical"]


def test_unparseable_confidence_does_not_raise():
    provider = _StubProvider([{"clause_id": "Article-9", "confidence": "very sure"}])
    result = run_scan(FILES, "EU AI Act", [], provider, _NullCache())

    assert result["findings"][0]["confidence"] == 0.5


# --- worker isolation ------------------------------------------------------

def test_unexpected_worker_error_costs_one_file_not_the_run():
    files = [{"path": "a.py", "content": "a"}, {"path": "b.py", "content": "b"}]

    class _Flaky(_StubProvider):
        def analyze_code(self, regulation, clauses, file_path, code):
            if file_path == "a.py":
                raise KeyError("some unanticipated shape")
            return {"findings": [{"clause_id": "Article-9", "severity": "high"}],
                    "prompt_tokens": 1, "completion_tokens": 1}

    result = run_scan(files, "EU AI Act", [], _Flaky(), _NullCache())

    assert len(result["findings"]) == 1
    assert any("a.py" in e and "KeyError" in e for e in result["errors"])


def test_provider_error_is_reported_per_file():
    result = run_scan(
        FILES, "EU AI Act", [], _StubProvider(raises=AIProviderError("429 rate limited")),
        _NullCache(),
    )

    assert result["findings"] == []
    assert result["errors"] and "a.py" in result["errors"][0]


# --- retries ---------------------------------------------------------------

class _RateLimited(Exception):
    status_code = 429


class _Fatal(Exception):
    status_code = 400


def test_retries_transient_failures_then_succeeds():
    attempts = []

    def operation():
        attempts.append(1)
        if len(attempts) < 3:
            raise _RateLimited("slow down")
        return "ok"

    assert call_with_retries(operation, "test", sleep=lambda _: None) == "ok"
    assert len(attempts) == 3


def test_does_not_retry_a_client_error():
    attempts = []

    def operation():
        attempts.append(1)
        raise _Fatal("bad request")

    with pytest.raises(AIProviderError):
        call_with_retries(operation, "test", sleep=lambda _: None)
    assert len(attempts) == 1


def test_gives_up_after_max_attempts():
    attempts = []

    def operation():
        attempts.append(1)
        raise _RateLimited("still limited")

    with pytest.raises(AIProviderError):
        call_with_retries(operation, "test", sleep=lambda _: None)
    assert len(attempts) == compliance_analyzer_max_attempts()


def compliance_analyzer_max_attempts():
    from clausi.core.ai_provider import MAX_ATTEMPTS
    return MAX_ATTEMPTS


def test_recognizes_retryable_errors_by_class_name():
    class RateLimitError(Exception):
        pass

    class APIConnectionError(Exception):
        pass

    assert is_retryable(RateLimitError("x"))
    assert is_retryable(APIConnectionError("x"))
    assert not is_retryable(ValueError("x"))


# --- cache invalidation ----------------------------------------------------

def test_cache_key_changes_when_clause_text_changes(tmp_path):
    """A regulation pack that revises a clause must not serve the old finding."""
    cache = LocalCache(cache_dir=tmp_path)
    old = [{"id": "Article-9", "title": "Risk management", "description": "Original wording."}]
    new = [{"id": "Article-9", "title": "Risk management", "description": "Revised wording."}]

    key_old = cache.generate_cache_key(
        "code", "EU AI Act", provider="claude", model="m",
        analysis_fingerprint=analysis_fingerprint(old))
    key_new = cache.generate_cache_key(
        "code", "EU AI Act", provider="claude", model="m",
        analysis_fingerprint=analysis_fingerprint(new))

    assert key_old != key_new


def test_cache_key_is_stable_for_identical_clauses(tmp_path):
    cache = LocalCache(cache_dir=tmp_path)
    clauses = [{"id": "Article-9", "title": "Risk management"}]
    args = dict(provider="claude", model="m", analysis_fingerprint=analysis_fingerprint(clauses))

    assert (cache.generate_cache_key("code", "EU AI Act", **args)
            == cache.generate_cache_key("code", "EU AI Act", **args))


def test_fingerprint_ignores_clause_ordering():
    a = [{"id": "Article-9"}, {"id": "Article-12"}]
    assert analysis_fingerprint(a) == analysis_fingerprint(list(reversed(a)))


# --- coverage disclosure ---------------------------------------------------

AUDIT_META_WITH_GAPS = {
    "timestamp": "2026-08-31T12:00:00",
    "provider": "claude",
    "model": "claude-opus-5",
    "failed_files": ["src/router.py: 429 rate limited"],
    "truncated_files": [{"path": "src/big.py", "original_chars": 18251, "analyzed_chars": 8000}],
    "coverage": {
        "skipped_unsupported_extension": {".md": 4},
        "skipped_excluded_directories": {"node_modules": 1},
        "unreadable": [{"path": "src/bad.py", "reason": "decode error"}],
    },
    "ignored_files": [{"path": "src/gen.py", "rule": ".clausiignore"}],
}


def test_markdown_coverage_reports_files_that_failed_analysis():
    md = MarkdownGenerator().generate_findings_md(
        findings=[], project_name="p", regulation="EU AI Act",
        audit_meta=AUDIT_META_WITH_GAPS, files_scanned=3,
    )

    assert "Coverage and Limits" in md
    assert "Failed during analysis" in md
    assert "src/router.py" in md


def test_pdf_discloses_scan_coverage(tmp_path):
    """The PDF is the deliverable an assessor reads; exclusions must appear in it."""
    block = PDFReportGenerator()._scan_coverage_block(AUDIT_META_WITH_GAPS)
    assert block, "expected a coverage section when files were skipped or failed"

    output = PDFReportGenerator().save_report(
        findings=[], project_name="p", regulation="EU AI Act",
        audit_meta=AUDIT_META_WITH_GAPS, output_dir=tmp_path, files_scanned=3,
        all_clauses=[{"id": "Article-9", "title": "Risk management"}],
    )
    assert open(output, "rb").read().startswith(b"%PDF")


def test_pdf_coverage_section_omitted_when_nothing_was_skipped():
    assert PDFReportGenerator()._scan_coverage_block({"coverage": {}}) == []


# --- local agent CLI -------------------------------------------------------

def test_local_agent_retries_a_garbled_response_once():
    """Observed live: both files of a two-file scan came back as prose, then
    succeeded unchanged on re-run. Retrying is free on a subscription plan."""
    from clausi.core.ai_provider import ClaudeCodeProvider

    provider = ClaudeCodeProvider()
    responses = iter(["I'll analyze that for you.", '{"findings": []}'])
    provider._run = lambda prompt: next(responses)

    assert provider.analyze_code("EU AI Act", [], "a.py", "code")["findings"] == []


def test_local_agent_gives_up_after_repeated_garbled_responses():
    from clausi.core.ai_provider import ClaudeCodeProvider

    provider = ClaudeCodeProvider()
    provider._run = lambda prompt: "still not JSON"

    with pytest.raises(AIProviderError, match="attempt"):
        provider.analyze_code("EU AI Act", [], "a.py", "code")


# --- cost estimate and the --max-cost ceiling ------------------------------
#
# The estimate used to count file bytes only, ignoring that every request also
# carries the full clause text - understating a real scan by more than 2x. And
# --max-cost only ever gated the estimate, so a wrong estimate meant no ceiling
# at all on what a scan could actually charge.

class _PricedProvider(_StubProvider):
    """Charges a flat amount per call, so budget arithmetic is exact."""

    def __init__(self, cost_per_call=0.10, **kwargs):
        super().__init__(**kwargs)
        self._cost_per_call = cost_per_call
        self.calls = []

    def analyze_code(self, regulation, clauses, file_path, code):
        self.calls.append(file_path)
        return super().analyze_code(regulation, clauses, file_path, code)

    def estimate_cost(self, input_tokens, output_tokens, *args, **kwargs):
        return self._cost_per_call


CLAUSES = [
    {"id": "X-1", "title": "A clause", "description": "d" * 400,
     "requirements": ["r" * 200]},
]


def test_estimate_includes_prompt_overhead():
    overhead = compliance_analyzer.prompt_overhead_tokens("Reg", CLAUSES)
    assert overhead > 100

    files = [{"path": "a.py", "content": "print('x')"}]
    est = compliance_analyzer.estimate_scan(files, "Reg", CLAUSES, _StubProvider())

    assert est["prompt_overhead_tokens"] == overhead
    # The file itself is a rounding error next to the clause text.
    assert est["input_tokens"] >= overhead


def test_estimate_counts_truncated_content_only():
    """A quote must never be based on more text than the scan will send."""
    huge = "x" * (compliance_analyzer.MAX_FILE_CHARS * 10)
    est = compliance_analyzer.estimate_scan(
        [{"path": "big.py", "content": huge}], "Reg", CLAUSES, _StubProvider()
    )
    ceiling = (
        compliance_analyzer.prompt_overhead_tokens("Reg", CLAUSES)
        + compliance_analyzer.MAX_FILE_CHARS // 4
        + 100
    )
    assert est["input_tokens"] < ceiling


def test_max_cost_stops_a_running_scan():
    files = [{"path": f"f{i}.py", "content": "print('x')"} for i in range(6)]
    provider = _PricedProvider(cost_per_call=0.10)
    budget = compliance_analyzer.CostBudget(limit=0.25)

    result = run_scan(
        files=files, regulation="Reg", clauses=CLAUSES,
        provider=provider, cache=_NullCache(), budget=budget,
    )

    assert budget.stopped
    assert len(provider.calls) < len(files)
    assert budget.spent <= 0.25
    assert result["errors"]
    assert any("--max-cost" in e for e in result["errors"])


def test_no_max_cost_never_stops():
    files = [{"path": f"f{i}.py", "content": "print('x')"} for i in range(4)]
    provider = _PricedProvider(cost_per_call=100.0)
    budget = compliance_analyzer.CostBudget(limit=None)

    run_scan(files=files, regulation="Reg", clauses=CLAUSES,
             provider=provider, cache=_NullCache(), budget=budget)

    assert not budget.stopped
    assert len(provider.calls) == len(files)


def test_budget_never_refuses_a_cache_hit():
    """Cache hits cost nothing, so an exhausted budget must not block them."""

    class _HitCache(_NullCache):
        def get(self, key):
            return {"findings": []}

    provider = _PricedProvider(cost_per_call=0.10)
    budget = compliance_analyzer.CostBudget(limit=0.0)

    result = run_scan(
        files=[{"path": "a.py", "content": "print('x')"}], regulation="Reg",
        clauses=CLAUSES, provider=provider, cache=_HitCache(), budget=budget,
    )

    assert not budget.stopped
    assert provider.calls == []
    assert not result["errors"]


# --- cache eviction --------------------------------------------------------
#
# The cache only ever grew. Content hash, prompt text and pack contents are all
# in the key, so every file edit and every pack update orphans an entry that is
# unreachable but never removed.

def test_prune_removes_expired_and_over_cap_entries(tmp_path):
    cache = LocalCache(ttl=60, cache_dir=tmp_path)
    for i in range(5):
        cache.set(f"scan_{i}", {"findings": [{"pad": "x" * 500}]})

    stale = tmp_path / "scan_0.json"
    os.utime(stale, (time.time() - 3600, time.time() - 3600))

    result = cache.prune(max_bytes=2 * max(
        p.stat().st_size for p in tmp_path.glob("scan_*.json")
    ))

    assert result["expired"] == 1
    assert not stale.exists()
    assert result["evicted"] >= 1
    assert cache.size_bytes() > 0


def test_prune_is_a_no_op_when_under_the_cap(tmp_path):
    cache = LocalCache(ttl=DEFAULT_TTL_SECONDS, cache_dir=tmp_path)
    cache.set("scan_keep", {"findings": []})

    result = cache.prune(max_bytes=10 * 1024 * 1024)

    assert result == {"expired": 0, "evicted": 0, "bytes_freed": 0}
    assert (tmp_path / "scan_keep.json").exists()


# --- coverage: our own output, and clauses the model declined to judge ------

def test_scan_skips_clausi_own_output(tmp_path):
    """A repeat scan used to discover the previous run's reports and list our
    own PDF and CSV as unsupported files in every manifest after the first."""
    (tmp_path / "app.py").write_text("print('x')", encoding="utf-8")
    reports = tmp_path / "clausi" / "reports"
    reports.mkdir(parents=True)
    (reports / "report.pdf").write_text("pdf", encoding="utf-8")
    (reports / "findings.md").write_text("md", encoding="utf-8")

    files, coverage = scanner.scan_directory_with_coverage(
        str(tmp_path), exclude_paths=[reports]
    )

    assert [f["path"] for f in files] == ["app.py"]
    assert not coverage.get("skipped_unsupported_extension")


def test_abstentions_are_normalized_and_returned():
    provider = _StubProvider()
    provider._not_assessed = [
        {"clause_id": "X-1", "reason": "NOT_APPLICABLE", "explanation": "n/a here"},
        {"clause_id": "X-2", "reason": "made up", "explanation": ""},
        "garbage",
    ]

    def analyze(regulation, clauses, file_path, code):
        return {"findings": [], "not_assessed": provider._not_assessed,
                "prompt_tokens": 1, "completion_tokens": 1}

    provider.analyze_code = analyze

    result = run_scan(files=FILES, regulation="Reg", clauses=CLAUSES,
                      provider=provider, cache=_NullCache())

    entries = result["not_assessed"]
    assert len(entries) == 2  # the non-dict is dropped
    assert entries[0]["reason"] == "not_applicable"
    # An unrecognised reason must not become a silent pass.
    assert entries[1]["reason"] == "insufficient_context"
    assert all(e["file_path"] == "a.py" for e in entries)


def test_coverage_section_reports_abstentions():
    md = MarkdownGenerator()._coverage_section({
        "not_assessed": [
            {"file_path": "a.py", "clause_id": "X-1",
             "reason": "not_applicable", "explanation": "no data handling"},
        ],
    })
    text = "\n".join(md)
    assert "Clauses not assessed" in text
    assert "abstention leaves the result unknown" in text
    assert "X-1" in text


# --- run-to-run variance ---------------------------------------------------
#
# Measured 2026-09-01, 10 identical analyses of one fixture file: the finding
# count was stable (3 in nine runs, 0 in one) but composition was not -
# Article-12 appeared in 90% of runs, Article-13 70%, Article-14 60%,
# Article-9 50%. One pass is a sample; --passes reports it as one.

def test_merge_passes_records_detection_rate():
    merged = compliance_analyzer.merge_passes([
        [{"clause_id": "A", "confidence": 0.5}, {"clause_id": "B", "confidence": 0.9}],
        [{"clause_id": "A", "confidence": 0.8}],
        [{"clause_id": "A", "confidence": 0.6}],
    ])
    by_clause = {f["clause_id"]: f for f in merged}

    # Every clause any pass flagged survives: a finding seen once is a weak
    # signal, not a discarded one.
    assert set(by_clause) == {"A", "B"}
    assert by_clause["A"]["detection_count"] == 3
    assert by_clause["A"]["detection_rate"] == 1.0
    assert by_clause["B"]["detection_count"] == 1
    assert round(by_clause["B"]["detection_rate"], 2) == 0.33
    # The most confident rendering of a repeated clause is the one kept.
    assert by_clause["A"]["confidence"] == 0.8


def test_merge_passes_survives_unusable_confidence():
    merged = compliance_analyzer.merge_passes([[{"clause_id": "A", "confidence": "high"}]])
    assert merged[0]["detection_count"] == 1


def test_multi_pass_costs_and_keys_scale():
    provider = _PricedProvider(cost_per_call=0.10)
    single = compliance_analyzer.estimate_scan(FILES, "Reg", CLAUSES, _StubProvider(), passes=1)
    triple = compliance_analyzer.estimate_scan(FILES, "Reg", CLAUSES, _StubProvider(), passes=3)
    assert triple["input_tokens"] == single["input_tokens"] * 3
    assert triple["output_tokens"] == single["output_tokens"] * 3

    cache = LocalCache(enabled=True, cache_dir=None)
    # A 3-pass consensus result must not be served to a 1-pass scan.
    assert cache.generate_cache_key("x", "Reg", passes=1) != \
        cache.generate_cache_key("x", "Reg", passes=3)
    assert provider.calls == []


def test_scan_runs_each_file_the_requested_number_of_times():
    provider = _PricedProvider(cost_per_call=0.01,
                               findings=[{"clause_id": "X-1", "severity": "high"}])
    result = run_scan(files=FILES, regulation="Reg", clauses=CLAUSES,
                      provider=provider, cache=_NullCache(), passes=4)

    assert len(provider.calls) == 4
    assert result["findings"][0]["detection_passes"] == 4
    assert result["findings"][0]["detection_count"] == 4


# --- prompt caching --------------------------------------------------------
#
# The scaffold (instructions, schema, rules, clause text) is identical for every
# file in a scan and was re-billed at full price on every request. It is now a
# cached prefix. Measured 2026-09-08 over a 25-file scan: 17% cheaper on EU-AIA,
# 22% on SOC2, and more on smaller files where the scaffold dominates.

def test_static_prompt_is_identical_across_files():
    """The whole optimization rests on this: a byte change anywhere in the
    prefix invalidates the cache for every file after it."""
    from clausi.core.ai_provider import build_file_prompt, build_static_prompt

    first = build_static_prompt("Reg", CLAUSES)
    second = build_static_prompt("Reg", CLAUSES)
    assert first == second
    # Nothing file-specific may leak into the cached half.
    assert "a.py" not in first
    assert "a.py" in build_file_prompt("a.py", "print('x')")


def test_prompt_keeps_schema_and_rules_ahead_of_the_code():
    """Regression: the code used to sit in the middle, with ~1,300 tokens of
    schema and rules after it, so the stable prefix was unusable."""
    from clausi.core.ai_provider import build_prompt

    prompt = build_prompt("Reg", CLAUSES, "a.py", "SENTINEL_CODE")
    assert prompt.index("Rules:") < prompt.index("SENTINEL_CODE")
    assert prompt.index("not_assessed") < prompt.index("SENTINEL_CODE")


def test_cached_tokens_are_priced_at_their_own_rate():
    from clausi.core.ai_provider import ClaudeProvider

    provider = ClaudeProvider.__new__(ClaudeProvider)
    provider.model = "claude-opus-5"
    full = provider.estimate_cost(1_000_000, 0)
    read = provider.estimate_cost(0, 0, 1_000_000, 0)
    write = provider.estimate_cost(0, 0, 0, 1_000_000)

    assert round(read, 6) == round(full * 0.1, 6)
    assert round(write, 6) == round(full * 1.25, 6)


def test_estimate_charges_the_scaffold_once_when_caching():
    from clausi.core.ai_provider import ClaudeProvider

    provider = ClaudeProvider.__new__(ClaudeProvider)
    provider.model = "claude-opus-5"
    files = [{"path": f"f{i}.py", "content": "print('x')"} for i in range(10)]
    # Enough clause text to clear the ~1024-token minimum cacheable prefix.
    big_clauses = [{"id": f"C-{i}", "title": "t", "description": "d" * 900}
                   for i in range(4)]

    est = compliance_analyzer.estimate_scan(files, "Reg", big_clauses, provider)

    assert est["prompt_caching"]
    assert est["cache_write_tokens"] == est["prompt_overhead_tokens"]
    assert est["cache_read_tokens"] == est["prompt_overhead_tokens"] * 9


def test_ignored_files_are_never_read():
    """Reading a file and then discarding it by ignore rule is pure waste."""
    from clausi.core import scanner as sc

    def matcher(rel_path):
        return "--ignore pattern" if rel_path.endswith("skip.py") else None

    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "keep.py").write_text("print('keep')", encoding="utf-8")
        (root / "skip.py").write_text("print('skip')", encoding="utf-8")

        files, coverage = sc.scan_directory_with_coverage(str(root), ignore_matcher=matcher)

    assert [f["path"] for f in files] == ["keep.py"]
    assert coverage["ignored"] == [{"path": "skip.py", "rule": "--ignore pattern"}]
    # The ignored file's content was never loaded.
    assert all("skip" not in f["content"] for f in files)


# --- CLI surface -----------------------------------------------------------
#
# Polish defects that a user sees before anything else.

def test_cli_module_does_not_shadow_builtins():
    """A module-level `def set(...)` rebound the builtin for all of cli.py.

    Every set() call after it raised a Click usage error instead of building a
    set - which is how `clausi scan -r BOGUS` ended up printing
    "Got unexpected extra arguments" and exiting 0. Click commands are named
    for the function, so the decorator must carry the CLI name instead.
    """
    import ast
    import builtins

    source = Path("clausi/cli.py").read_text(encoding="utf-8")
    shadowed = [
        node.name
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and hasattr(builtins, node.name)
    ]
    assert shadowed == [], f"cli.py shadows builtins: {shadowed}"


def test_unknown_regulation_exits_nonzero_and_lists_valid_ones():
    from click.testing import CliRunner

    from clausi.cli import cli

    result = CliRunner().invoke(
        cli, ["scan", "tests/fixtures", "-r", "DEFINITELY-NOT-REAL", "--claude-code", "-y"]
    )

    # Exiting 0 on a bad regulation would let CI read a scan that never ran as
    # a pass.
    assert result.exit_code == 2
    assert "DEFINITELY-NOT-REAL" in result.output
    assert "EU-AIA" in result.output, "should name the valid regulations"


@pytest.mark.parametrize("text,limit,expected", [
    ("short text", 80, "short text"),
    ("a" * 100, 10, "aaaaaaaaaa..."),
    ("the quick brown fox jumps", 12, "the quick..."),
    ("", 80, ""),
])
def test_summarize_never_cuts_mid_word(text, limit, expected):
    """Fixed-width slicing left words sliced in half ("assess_risk onl")."""
    from clausi.cli import _summarize

    assert _summarize(text, limit) == expected


@pytest.mark.parametrize("count,expected", [
    (0, "0 files"), (1, "1 file"), (2, "2 files"),
])
def test_plural_agrees_with_count(count, expected):
    """"Found 1 files to analyze" reads as a broken counter."""
    from clausi.cli import _plural

    assert _plural(count) == expected


def test_scope_boundary_reads_as_english_when_nothing_is_excluded():
    from clausi.core.pdf_report import _scope_boundary

    text = _scope_boundary({"clausiignore": "Not present", "ignore_patterns": []})
    assert "[]" not in text
    assert "No .clausiignore file" in text
    assert "no CLI excludes" in text

    text = _scope_boundary({"clausiignore": "/repo/.clausiignore", "ignore_patterns": ["build/*"]})
    assert "/repo/.clausiignore" in text
    assert "build/*" in text


def test_long_ids_wrap_only_at_hyphens():
    from clausi.core.pdf_report import _wrap_token

    assert _wrap_token("Article-9", 60) == "Article-9"
    wrapped = _wrap_token("Breach-Notification-164.404", 50)
    assert "<br/>" in wrapped
    assert all(part.endswith("-") for part in wrapped.split("<br/>")[:-1])
    assert wrapped.replace("<br/>", "") == "Breach-Notification-164.404"


def test_finding_id_breaks_at_a_hyphen_not_mid_token():
    from clausi.core.pdf_report import _break_finding_id

    out = _break_finding_id("CL-EUAIA-ARTICLE10-EC29FE5A")
    assert out == "CL-EUAIA-ARTICLE10-<br/>EC29FE5A"
    assert _break_finding_id("F-001") == "F-001"


def test_unpriced_model_warns_but_does_not_abort(capsys):
    from clausi.cli import _warn_if_model_unpriced

    _warn_if_model_unpriced("claude", "claude-opus-5")
    assert capsys.readouterr().out.strip() == ""

    _warn_if_model_unpriced("claude", "claude-made-up-9")
    assert "No published rate" in capsys.readouterr().out

    # Agent CLIs pick their own model and are not billed per token.
    _warn_if_model_unpriced("claude-code", "")
    assert capsys.readouterr().out.strip() == ""


# --- pass reuse ------------------------------------------------------------
#
# The default scan is one pass, and the advice printed after it is "re-run
# with --passes 3". That advice is only fair if the pass already paid for
# counts toward the three.


def test_more_passes_reuse_the_cached_single_pass(tmp_path):
    provider = _PricedProvider(cost_per_call=0.10,
                               findings=[{"clause_id": "X-1", "severity": "high"}])
    cache = LocalCache(enabled=True, cache_dir=tmp_path)

    first = run_scan(files=FILES, regulation="Reg", clauses=CLAUSES,
                     provider=provider, cache=cache, passes=1)
    assert len(provider.calls) == 1
    assert first["findings"][0]["detection_passes"] == 1

    second = run_scan(files=FILES, regulation="Reg", clauses=CLAUSES,
                      provider=provider, cache=cache, passes=3)

    assert len(provider.calls) == 3, "pass 1 came from the cache; only 2 were new"
    assert second["token_usage"]["cost"] == pytest.approx(0.20)
    finding = second["findings"][0]
    assert finding["detection_passes"] == 3
    assert finding["detection_count"] == 3
    assert not finding.get("cached"), "two of its three passes were live calls"
    assert second["cache_stats"]["passes_reused"] == 1


def test_pass_reuse_is_off_when_the_cache_is_off():
    provider = _PricedProvider(cost_per_call=0.10,
                               findings=[{"clause_id": "X-1", "severity": "high"}])
    cache = LocalCache(enabled=False)

    run_scan(files=FILES, regulation="Reg", clauses=CLAUSES,
             provider=provider, cache=cache, passes=1)
    run_scan(files=FILES, regulation="Reg", clauses=CLAUSES,
             provider=provider, cache=cache, passes=3)

    assert len(provider.calls) == 4


def test_pdf_scope_states_what_the_pass_count_means():
    from clausi.core.pdf_report import _analysis_passes

    single = _analysis_passes({"passes": 1})
    assert "sample" in single and "--passes 3" in single
    assert "3 passes" in _analysis_passes({"passes": 3})
    # Reports rebuilt from metadata written before passes existed say nothing
    # rather than inventing a count.
    assert _analysis_passes({}) == ""


# --- local agent scans -----------------------------------------------------
#
# --claude-code / --codex run on the user's own sign-in. Clausi cannot see
# what that costs, so it must not quote a price or ask to approve one.


def test_local_agent_scan_neither_prompts_nor_quotes_a_price(tmp_path, monkeypatch):
    from click.testing import CliRunner

    import clausi.cli as cli_module
    from clausi.core.ai_provider import ClaudeCodeProvider

    class _FakeClaudeCode(ClaudeCodeProvider):
        def analyze_code(self, regulation, clauses, file_path, code):
            return {"findings": [], "prompt_tokens": 10, "completion_tokens": 5}

    monkeypatch.setattr(ClaudeCodeProvider, "is_available", classmethod(lambda cls: True))
    monkeypatch.setattr(cli_module, "get_ai_provider",
                        lambda provider, api_key, model: _FakeClaudeCode(model=model))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("print('hello')\n", encoding="utf-8")

    # No -y and no stdin: a confirmation prompt would abort this run.
    result = CliRunner().invoke(
        cli_module.cli, ["scan", str(project), "-r", "EU-AIA", "--claude-code"]
    )

    assert result.exit_code == 0, result.output
    assert "Proceed with analysis" not in result.output
    assert "Est. cost" not in result.output
    assert "Actual Cost" not in result.output
    assert "$0.00" not in result.output
    assert "Claude Code" in result.output
    assert "Single pass" in result.output

    report = (project / "clausi" / "reports" / "findings.md").read_text(encoding="utf-8")
    assert "$0.0000" not in report
    assert "Claude Code billing settings" in report


def test_markdown_cost_is_a_dollar_figure_for_metered_providers():
    from clausi.core.markdown_report import _cost_label

    assert _cost_label({"cost": 0.1234}) == "$0.1234"
    assert _cost_label({"cost": 0.0, "cost_unmetered_by": "Codex"}) == \
        "Check your Codex billing settings. Clausi cannot measure this cost."


# --- console glyphs --------------------------------------------------------


def test_terminals_without_emoji_get_no_placeholder_words(monkeypatch):
    from clausi.utils import emoji as emoji_module

    monkeypatch.setattr(emoji_module, "supports_emoji", lambda: False)
    # "[Chart] Cache Statistics" and "[Search] Scanning..." read as a missing
    # asset. A decorative glyph that cannot be drawn is simply left out.
    for name in ("chart", "search", "folder", "file", "clipboard", "info"):
        assert emoji_module.lead(name) == "", name
    # Status marks carry meaning, so they keep a fallback - and it is plain
    # ASCII that Rich prints literally (a lowercase "[i]" would be parsed as
    # an italic tag and vanish).
    for name in ("check", "cross", "checkmark", "crossmark", "warning"):
        fallback = emoji_module.get(name)
        assert fallback and fallback.isascii() and not fallback[1:-1].islower(), name
    assert emoji_module.lead("check") == "[OK] "

    monkeypatch.setattr(emoji_module, "supports_emoji", lambda: True)
    assert emoji_module.lead("chart").endswith(" ") and len(emoji_module.lead("chart")) > 1


def test_windows_emoji_follow_the_terminal_not_the_platform(monkeypatch):
    import io

    from clausi.utils import emoji as emoji_module

    monkeypatch.setattr(emoji_module.sys, "stdout",
                        io.TextIOWrapper(io.BytesIO(), encoding="utf-8"))
    monkeypatch.setattr(emoji_module.platform, "system", lambda: "Windows")
    for name in ("WT_SESSION", "TERM_PROGRAM", "TERM"):
        monkeypatch.delenv(name, raising=False)
    assert emoji_module.supports_emoji() is False, "legacy console host draws boxes"

    monkeypatch.setenv("WT_SESSION", "abc")
    assert emoji_module.supports_emoji() is True

    monkeypatch.setattr(emoji_module.sys, "stdout",
                        io.TextIOWrapper(io.BytesIO(), encoding="cp1252"))
    assert emoji_module.supports_emoji() is False, "a non-UTF stream cannot encode them"


# --- effort bumping ---------------------------------------------------------


def test_governance_clauses_exist_in_the_bundled_packs():
    """The list once named IDs like "EUAIA-9" that no pack defines, so it never fired."""
    import yaml

    packs_dir = Path(compliance_analyzer.__file__).parent.parent / "data" / "regulations"
    packs = {}
    for path in packs_dir.glob("*.yml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        packs[data["name"]] = {c["id"] for c in data["clauses"]}
    for name, clause_ids in compliance_analyzer.ARCHITECTURE_GOVERNANCE_CLAUSES.items():
        real = packs[name]
        assert set(clause_ids) <= real, (name, set(clause_ids) - real)


def test_governance_clause_bumps_effort_only_in_its_own_regulation():
    def finding():
        return {"clause_id": "Article-14", "remediation_complexity": "Low"}

    bumped = compliance_analyzer.apply_effort_bumping([finding()], "EU AI Act")[0]
    assert bumped["remediation_complexity"] == "Medium" and bumped["effort_bumped"]
    # GDPR has no governance-level Article-14 in the list.
    assert compliance_analyzer.apply_effort_bumping([finding()], "GDPR")[0]["remediation_complexity"] == "Low"


def test_risk_themes_use_clause_titles_and_keep_dotted_ids_apart():
    from clausi.core.markdown_report import _calculate_top_risk_themes

    findings = [
        {"clause_id": "Security-Rule-164.308", "severity": "high"},
        {"clause_id": "Security-Rule-164.308", "severity": "medium"},
        {"clause_id": "Security-Rule-164.316", "severity": "high"},
    ]
    titles = {"Security-Rule-164.308": "Administrative Safeguards"}
    themes = _calculate_top_risk_themes(findings, clause_titles=titles)

    assert [t["name"] for t in themes] == ["Administrative Safeguards", "Security-Rule-164.316"]
    assert themes[0]["count"] == 2


# --- CI gate ----------------------------------------------------------------


def _fake_local_scan(tmp_path, monkeypatch, findings):
    import clausi.cli as cli_module
    from clausi.core.ai_provider import ClaudeCodeProvider

    class _Fake(ClaudeCodeProvider):
        def analyze_code(self, regulation, clauses, file_path, code):
            return {"findings": [dict(f) for f in findings], "prompt_tokens": 10, "completion_tokens": 5}

    monkeypatch.setattr(ClaudeCodeProvider, "is_available", classmethod(lambda cls: True))
    monkeypatch.setattr(cli_module, "get_ai_provider",
                        lambda provider, api_key, model: _Fake(model=model))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("print('hello')\n", encoding="utf-8")
    return cli_module, project


@pytest.mark.parametrize("threshold,exit_code", [("critical", 0), ("high", 1), ("low", 1)])
def test_fail_on_exits_1_only_at_or_above_the_threshold(tmp_path, monkeypatch, threshold, exit_code):
    from click.testing import CliRunner

    cli_module, project = _fake_local_scan(
        tmp_path, monkeypatch, [{"clause_id": "Article-14", "severity": "high"}])
    result = CliRunner().invoke(cli_module.cli, [
        "scan", str(project), "-r", "EU-AIA", "--claude-code", "--no-cache", "--fail-on", threshold])

    assert result.exit_code == exit_code, result.output
    assert (project / "clausi" / "reports" / "findings.md").exists(), "reports are written either way"
    if exit_code:
        assert "--fail-on" in result.output


def test_hidden_finding_is_not_reported_as_a_clear_clause(tmp_path, monkeypatch):
    from click.testing import CliRunner

    cli_module, project = _fake_local_scan(
        tmp_path, monkeypatch, [{"clause_id": "Article-14", "severity": "medium"}])
    result = CliRunner().invoke(cli_module.cli, [
        "scan", str(project), "-r", "EU-AIA", "--claude-code", "--no-cache", "--min-severity", "high"])

    assert result.exit_code == 0, result.output
    reports = project / "clausi" / "reports"
    assert "below `high` are hidden" in (reports / "findings.md").read_text(encoding="utf-8")
    matrix = (reports / "traceability_matrix.md").read_text(encoding="utf-8")
    assert "Severity filtered" in matrix
    assert "No gap detected" not in matrix


def test_github_action_only_passes_flags_the_cli_has():
    """The old action passed --mode/--format/--template, which no longer exist."""
    import re

    import yaml
    from click.testing import CliRunner

    from clausi.cli import cli

    action = yaml.safe_load((Path(__file__).parent.parent / "action.yml").read_text(encoding="utf-8"))
    script = next(step["run"] for step in action["runs"]["steps"] if step.get("id") == "scan")
    flags = set(re.findall(r"(?<![\w-])(--[a-z][a-z-]+)", script)) - {"--$PROVIDER"}
    help_text = CliRunner().invoke(cli, ["scan", "--help"]).output
    missing = {f for f in flags if f not in help_text}
    assert not missing, missing
    assert "pip install clausi" in yaml.safe_dump(action)


# --- interactive mode -------------------------------------------------------


def test_interactive_provider_menu_offers_the_users_own_ai_without_prices(monkeypatch):
    """`clausi` with no arguments once offered "Clausi AI hosted ... $3.00 minimum"."""
    import questionary

    from clausi.core.ai_provider import ClaudeCodeProvider, CodexProvider
    from clausi.tui import interactive

    seen = {}

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    def fake_select(message, choices, **kwargs):
        seen["titles"] = [c.title for c in choices]
        seen["values"] = [c.value for c in choices]
        return _Answer(choices[0].value)

    monkeypatch.setattr(questionary, "select", fake_select)
    monkeypatch.setattr(ClaudeCodeProvider, "is_available", classmethod(lambda cls: True))
    monkeypatch.setattr(CodexProvider, "is_available", classmethod(lambda cls: False))

    mode = interactive.ClausInteractiveTUI.__new__(interactive.ClausInteractiveTUI)
    assert mode._choose_provider() == "claude-code"
    assert seen["values"] == ["claude-code", "claude", "openai"]
    text = " ".join(seen["titles"])
    for stale in ("$", "LOC", "hosted", "Clausi AI", "BYOK"):
        assert stale not in text, stale
    assert mode._ensure_api_key("claude-code") is True


def test_agent_saved_by_setup_beats_a_stray_api_key(monkeypatch):
    """Picking Claude Code in setup must not be overridden by an env key that bills per token."""
    from clausi import cli as cli_module
    from clausi.core.ai_provider import ClaudeCodeProvider

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setattr(ClaudeCodeProvider, "is_available", classmethod(lambda cls: True))
    monkeypatch.setattr(cli_module.config_module, "load_config",
                        lambda: {"ai": {"provider": "claude-code"}})
    assert cli_module._resolve_provider_and_model(None, None) == ("claude-code", "")

    # The old default config wrote provider "claude": that keeps meaning the key.
    monkeypatch.setattr(cli_module.config_module, "load_config", lambda: {"ai": {"provider": "claude"}})
    assert cli_module._resolve_provider_and_model(None, None)[0] == "claude"

    # A saved agent that is no longer installed falls through to the key.
    monkeypatch.setattr(ClaudeCodeProvider, "is_available", classmethod(lambda cls: False))
    monkeypatch.setattr(cli_module.config_module, "load_config",
                        lambda: {"ai": {"provider": "claude-code"}})
    assert cli_module._resolve_provider_and_model(None, None)[0] == "claude"


def test_setup_with_a_local_agent_asks_for_no_key(tmp_path, monkeypatch):
    import yaml
    from click.testing import CliRunner

    from clausi import cli as cli_module
    from clausi.core.ai_provider import ClaudeCodeProvider, CodexProvider

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(ClaudeCodeProvider, "is_available", classmethod(lambda cls: True))
    monkeypatch.setattr(CodexProvider, "is_available", classmethod(lambda cls: False))

    result = CliRunner().invoke(cli_module.cli, ["setup"], input="\n\n\n")

    assert result.exit_code == 0, result.output
    assert "API key" not in result.output.split("Which AI")[1]
    assert "Found Claude Code" in result.output
    assert "--claude-code" in result.output
    config = yaml.safe_load((tmp_path / ".clausi" / "config.yml").read_text())
    assert config["ai"]["provider"] == "claude-code"
    assert not (config.get("api_keys") or {}).get("anthropic")


def test_config_set_accepts_the_local_agent_routes(tmp_path, monkeypatch):
    import yaml
    from click.testing import CliRunner

    from clausi import cli as cli_module

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    result = CliRunner().invoke(cli_module.cli, ["config", "set", "--ai-provider", "codex"])
    assert result.exit_code == 0, result.output
    config = yaml.safe_load((tmp_path / ".clausi" / "config.yml").read_text())
    assert config["ai"]["provider"] == "codex"


@pytest.mark.parametrize("saved", ["codex", "claude-code", "something-old"])
def test_config_screen_mounts_with_any_saved_provider(monkeypatch, saved):
    import asyncio

    from textual.app import App

    from clausi.tui.screens import config as screen_module

    monkeypatch.setattr(screen_module, "load_config", lambda: {"ai": {"provider": saved}})

    class _Host(App):
        def on_mount(self):
            self.push_screen(screen_module.ConfigScreen())

    async def run():
        async with _Host().run_test() as pilot:
            await pilot.pause()
            select = pilot.app.screen.query_one("#ai-provider")
            return select.value

    value = asyncio.run(run())
    assert value == (saved if saved in ("codex", "claude-code") else "claude")


@pytest.mark.parametrize("raw,expected", [
    ("Article-14", "Article-14"),
    ("Article 14", "Article-14"),
    ("article_14", "Article-14"),
    ("Art. 14", "Article-14"),
    ("EU AI Act Article-14", "Article-14"),
    ("Article 99", "Article 99"),   # unknown stays as the model wrote it
    ("", ""),
])
def test_clause_ids_map_back_to_the_pack(raw, expected):
    clauses = [{"id": "Article-9"}, {"id": "Article-14"}, {"id": "Article-15-22"}]
    assert compliance_analyzer.canonical_clause_id(raw, clauses) == expected


def test_scan_records_the_id_the_model_actually_wrote():
    provider = _PricedProvider(findings=[{"clause_id": "X 1", "severity": "high"}])
    result = run_scan(files=FILES, regulation="Reg", clauses=CLAUSES,
                      provider=provider, cache=_NullCache())
    finding = result["findings"][0]
    assert finding["clause_id"] == "X-1"
    assert finding["clause_id_reported"] == "X 1"


def test_a_legacy_claude_model_gets_a_warning(capsys):
    from clausi.cli import _warn_if_model_unpriced

    _warn_if_model_unpriced("claude", "claude-3-5-sonnet-20241022")
    out = capsys.readouterr().out
    assert "older model" in out and "claude-opus-5" in out


def test_report_time_is_local_with_its_offset(monkeypatch):
    import time

    from clausi.core.pdf_report import _display_timestamp

    monkeypatch.setenv("TZ", "America/Los_Angeles")
    if hasattr(time, "tzset"):
        time.tzset()
        shown = _display_timestamp("2026-12-05T01:12:00")   # naive = recorded in UTC
        assert shown == "December 4, 2026 at 17:12 (UTC-08:00)"
    shown = _display_timestamp("2026-12-05T01:12:00+00:00")
    assert "(UTC" in shown and " 0" not in shown.split(",")[0]


def test_large_local_agent_run_asks_first(tmp_path, monkeypatch):
    from click.testing import CliRunner

    cli_module, project = _fake_local_scan(tmp_path, monkeypatch, [])
    monkeypatch.setattr(cli_module, "LARGE_AGENT_RUN", 1)
    (project / "b.py").write_text("print('b')\n", encoding="utf-8")

    declined = CliRunner().invoke(cli_module.cli, [
        "scan", str(project), "-r", "EU-AIA", "--claude-code", "--no-cache"], input="n\n")
    assert declined.exit_code == 0
    assert "2 Claude Code analyses" in declined.output
    assert not (project / "clausi" / "reports" / "findings.md").exists()

    skipped = CliRunner().invoke(cli_module.cli, [
        "scan", str(project), "-r", "EU-AIA", "--claude-code", "--no-cache", "-y"])
    assert skipped.exit_code == 0, skipped.output
    assert "Continue?" not in skipped.output


def test_dry_run_sends_and_writes_nothing(tmp_path, monkeypatch):
    from click.testing import CliRunner

    cli_module, project = _fake_local_scan(tmp_path, monkeypatch, [])

    def no_scan(**kwargs):
        raise AssertionError("a dry run must not call the AI")

    monkeypatch.setattr(cli_module.compliance_analyzer, "run_scan", no_scan)
    before = sorted(project.rglob("*"))
    for extra in ([], ["-y"], ["-o", str(project / "out")]):
        result = CliRunner().invoke(cli_module.cli, [
            "scan", str(project), "-r", "EU-AIA", "--claude-code", "--dry-run", *extra])
        assert result.exit_code == 0, result.output
        assert "app.py" in result.output
        assert "nothing was sent" in result.output
        assert sorted(project.rglob("*")) == before


def test_open_report_finds_what_a_scan_actually_writes(tmp_path, monkeypatch):
    """It searched clausi/<reg>/latest/REMEDIATION.md, which no scan writes any more."""
    from clausi.tui import interactive

    monkeypatch.setattr("clausi.utils.config.load_config", lambda: {})
    mode = interactive.ClausInteractiveTUI()
    assert mode.find_remediation_files(str(tmp_path)) == []

    single = tmp_path / "clausi" / "reports"
    single.mkdir(parents=True)
    (single / "findings.md").write_text("x")
    (single / "report.pdf").write_bytes(b"%PDF")
    assert mode.find_remediation_files(str(tmp_path)) == [single / "report.pdf"]

    (single / "report.pdf").unlink()
    (single / "findings.md").unlink()
    for reg in ("EU-AIA", "GDPR"):
        (single / reg).mkdir()
        (single / reg / "report.pdf").write_bytes(b"%PDF")
    assert [p.parent.name for p in mode.find_remediation_files(str(tmp_path))] == ["EU-AIA", "GDPR"]


def test_interactive_runs_commands_with_this_python(monkeypatch):
    import subprocess
    import sys

    from clausi.tui import interactive

    calls = []
    monkeypatch.setattr(subprocess, "run", lambda argv: calls.append(argv) or subprocess.CompletedProcess(argv, 2))
    assert interactive.run_clausi(["scan", "C:/my dir/a&b", "-r", "EU-AIA"]) == 2
    assert calls == [[sys.executable, "-m", "clausi", "scan", "C:/my dir/a&b", "-r", "EU-AIA"]]
    assert interactive.show_command(["scan", "my dir"]) == "clausi scan 'my dir'"


# --- clause scoping across regulations -------------------------------------


def _scoped_run(tmp_path, monkeypatch, args, input=None):
    from click.testing import CliRunner

    cli_module, project = _fake_local_scan(tmp_path, monkeypatch, [])
    seen = {}
    real = cli_module.compliance_analyzer.run_scan

    def spy(**kwargs):
        seen[kwargs["regulation"]] = kwargs.get("clauses_include")
        return real(**kwargs)

    monkeypatch.setattr(cli_module.compliance_analyzer, "run_scan", spy)
    result = CliRunner().invoke(cli_module.cli, ["scan", str(project), "--claude-code", "--no-cache", *args],
                                input=input)
    return result, seen


def test_preset_uses_each_regulations_own_clauses(tmp_path, monkeypatch):
    """The first regulation's preset IDs were applied to every regulation, so
    GDPR was scanned against EU AI Act article numbers - zero clauses."""
    from clausi.core import clause_selector

    result, seen = _scoped_run(tmp_path, monkeypatch,
                               ["-r", "EU-AIA", "-r", "GDPR", "--preset", "critical-only"])
    assert result.exit_code == 0, result.output
    assert seen["EU AI Act"] == clause_selector.get_preset_clauses("EU-AIA", "critical-only")
    assert seen["GDPR"] == clause_selector.get_preset_clauses("GDPR", "critical-only")


def test_unknown_preset_stops_instead_of_scanning_everything(tmp_path, monkeypatch):
    result, seen = _scoped_run(tmp_path, monkeypatch, ["-r", "EU-AIA", "--preset", "critcal-only"])
    assert result.exit_code == 2
    assert "critical-only" in result.output  # lists the real ones
    assert seen == {}


def test_include_ids_missing_from_a_regulation_stop_the_scan(tmp_path, monkeypatch):
    result, seen = _scoped_run(tmp_path, monkeypatch,
                               ["-r", "EU-AIA", "-r", "GDPR", "--include", "Article-14"])
    assert result.exit_code == 2
    assert "GDPR" in result.output
    assert seen == {}


def test_summary_lines_end_at_a_word():
    from clausi.core.markdown_report import _clip

    assert _clip("short") == "short"
    clipped = _clip("word " * 60)
    assert clipped.endswith("...") and not clipped[:-3].endswith(" ")
    assert len(clipped) <= 143
    assert _clip("a\nb") == "a b"


# --- SARIF ------------------------------------------------------------------


def test_sarif_puts_each_finding_on_its_lines():
    from clausi.core.sarif_report import build_sarif

    findings = [
        {"clause_id": "Article-14", "severity": "critical", "file_path": "src\\ui app.py",
         "location": "lines 40-45", "explanation": "No human review.", "finding_id": "CL-X-1",
         "recommended_solution": "Add a review queue."},
        {"clause_id": "Article-14", "severity": "medium", "file_path": ".github/x.py", "location": "N/A",
         "explanation": "Minor."},
        {"clause_id": "TOKEN-USAGE"},
    ]
    sarif = build_sarif(findings, "EU AI Act", "EU-AIA", [{"id": "Article-14", "title": "Human Oversight"}])
    run = sarif["runs"][0]

    assert sarif["version"] == "2.1.0"
    assert [r["id"] for r in run["tool"]["driver"]["rules"]] == ["EU-AIA/Article-14"]
    assert run["tool"]["driver"]["rules"][0]["properties"]["security-severity"] == "9.5"
    first, second = run["results"]
    assert first["level"] == "error"
    assert first["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "src/ui%20app.py"
    assert first["locations"][0]["physicalLocation"]["region"] == {"startLine": 40, "endLine": 45}
    assert first["partialFingerprints"] == {"clausiFindingId/v1": "CL-X-1"}
    assert "Suggested fix: Add a review queue." in first["message"]["text"]
    assert second["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == ".github/x.py"
    assert "region" not in second["locations"][0]["physicalLocation"]
    assert second["level"] == "warning"


def test_scan_writes_a_sarif_file(tmp_path, monkeypatch):
    import json

    from click.testing import CliRunner

    cli_module, project = _fake_local_scan(
        tmp_path, monkeypatch, [{"clause_id": "Article-14", "severity": "high", "line_start": 1, "line_end": 1}])
    result = CliRunner().invoke(cli_module.cli, ["scan", str(project), "-r", "EU-AIA", "--claude-code", "--no-cache"])
    assert result.exit_code == 0, result.output
    sarif = json.loads((project / "clausi" / "reports" / "findings.sarif").read_text(encoding="utf-8"))
    assert sarif["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["region"]["startLine"] == 1


def test_signed_out_agent_says_how_to_fix_it_once(tmp_path, monkeypatch):
    import subprocess

    from click.testing import CliRunner

    import clausi.cli as cli_module
    from clausi.core.ai_provider import ClaudeCodeProvider

    monkeypatch.setattr(ClaudeCodeProvider, "resolve_binary", classmethod(lambda cls: "claude"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a[0], 1, stdout="", stderr="Invalid API key - Please run /login"))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    project = tmp_path / "project"
    project.mkdir()
    for name in ("a.py", "b.py", "c.py"):
        (project / name).write_text("x = 1\n", encoding="utf-8")

    result = CliRunner().invoke(cli_module.cli, ["scan", str(project), "-r", "EU-AIA", "--claude-code", "--no-cache"])

    assert result.exit_code == 2
    assert "does not look signed in" in result.output
    assert result.output.count("Invalid API key") == 1, result.output
    assert "3 files" in result.output
    reports = project / "clausi" / "reports"
    assert "0 of 3 selected" in (reports / "findings.md").read_text(encoding="utf-8")
    assert "## Not assessed" in (reports / "compliance_report.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("status,message,expected", [
    (401, "invalid x-api-key", "rejected your API key"),
    (404, "model: claude-3-5-sonnet-20241022", "not available to your key"),
    (429, "insufficient_quota", "out of credit"),
    (500, "server error", ""),
])
def test_api_failures_name_the_fix(status, message, expected):
    from clausi.core.ai_provider import _api_hint

    class _Err(Exception):
        status_code = status

    hint = _api_hint(_Err(message))
    assert (expected in hint) if expected else hint == ""


def test_over_budget_is_did_not_run_not_findings(tmp_path, monkeypatch):
    """CI must tell "found problems" (1) from "could not check" (2)."""
    from click.testing import CliRunner

    import clausi.cli as cli_module

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "app.py").write_text("print(1)\n", encoding="utf-8")
    result = CliRunner().invoke(cli_module.cli, [
        "scan", str(tmp_path), "-r", "EU-AIA", "--claude", "--max-cost", "0.0001", "-y"])
    assert result.exit_code == cli_module.EXIT_DID_NOT_RUN == 2, result.output
    assert "$0.0001" in result.output



def test_local_agent_passes_run_side_by_side_but_api_passes_do_not(monkeypatch):
    import threading
    import time as _time

    from clausi.core.ai_provider import LocalAgentProvider

    class _Agent(LocalAgentProvider):
        name = "fake-agent"
        friendly_name = "Fake"

        def __init__(self):
            super().__init__()
            self.live = 0
            self.peak = 0
            self.lock = threading.Lock()

        def analyze_code(self, regulation, clauses, file_path, code):
            with self.lock:
                self.live += 1
                self.peak = max(self.peak, self.live)
            _time.sleep(0.05)
            with self.lock:
                self.live -= 1
            return {"findings": [{"clause_id": "X-1", "severity": "high"}],
                    "prompt_tokens": 1, "completion_tokens": 1}

    agent = _Agent()
    result = run_scan(files=FILES, regulation="Reg", clauses=CLAUSES, provider=agent,
                      cache=_NullCache(), passes=3)
    assert agent.peak == 3
    assert result["findings"][0]["detection_count"] == 3

    api = _PricedProvider(findings=[{"clause_id": "X-1", "severity": "high"}])
    run_scan(files=FILES, regulation="Reg", clauses=CLAUSES, provider=api, cache=_NullCache(), passes=3)
    assert len(api.calls) == 3  # serial path still makes every pass


def test_two_gaps_under_one_clause_in_one_file_are_both_kept():
    """Merging by clause alone kept one of them, even on a single pass."""
    one_pass = [[{"clause_id": "Article-12", "location": "lines 5-9"},
                 {"clause_id": "Article-12", "location": "lines 80-90"}]]
    assert len(compliance_analyzer.merge_passes(one_pass)) == 2


def test_passes_match_a_finding_by_clause_and_nearby_lines():
    passes = [
        [{"clause_id": "A", "location": "lines 10-15", "confidence": 0.5},
         {"clause_id": "A", "location": "lines 80-90"}],
        [{"clause_id": "A", "location": "lines 12-16", "confidence": 0.9}],
        [{"clause_id": "A", "location": "lines 11-15"}, {"clause_id": "B", "location": "N/A"}],
    ]
    merged = compliance_analyzer.merge_passes(passes)
    by_line = {f["location"]: f for f in merged}
    assert set(by_line) == {"lines 12-16", "lines 80-90", "N/A"}
    assert by_line["lines 12-16"]["detection_count"] == 3    # most confident rendering kept
    assert by_line["lines 80-90"]["detection_count"] == 1
    assert by_line["N/A"]["detection_count"] == 1


def test_terminal_lists_worst_findings_first_with_their_file(tmp_path, monkeypatch):
    from click.testing import CliRunner

    findings = [{"clause_id": "Article-12", "severity": "low", "line_start": 1, "line_end": 2,
                 "violation": f"minor gap {i}"} for i in range(20)]
    findings.append({"clause_id": "Article-14", "severity": "critical", "line_start": 7, "line_end": 9,
                     "violation": "no human override"})
    cli_module, project = _fake_local_scan(tmp_path, monkeypatch, findings)
    result = CliRunner().invoke(cli_module.cli, ["scan", str(project), "-r", "EU-AIA", "--claude-code", "--no-cache"])

    assert result.exit_code == 0, result.output
    out = result.output
    assert "1 critical" in out
    assert out.index("no human override") < out.index("minor gap")
    assert "app.py" in out and "lines 7-9" in out
    assert "more in findings.md" in out


def test_changed_since_scans_only_what_changed(tmp_path, monkeypatch):
    import subprocess

    from click.testing import CliRunner

    cli_module, project = _fake_local_scan(tmp_path, monkeypatch, [])
    (project / "old.py").write_text("x = 1\n", encoding="utf-8")
    git = lambda *a: subprocess.run(["git", "-C", str(project), *a], check=True, capture_output=True)
    git("init", "-q")
    git("-c", "user.email=t@t", "-c", "user.name=t", "add", ".")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    git("branch", "base")
    (project / "app.py").write_text("print('changed')\n", encoding="utf-8")
    (project / "new.py").write_text("y = 2\n", encoding="utf-8")

    result = CliRunner().invoke(cli_module.cli, [
        "scan", str(project), "-r", "EU-AIA", "--claude-code", "--no-cache", "--changed-since", "base"])
    assert result.exit_code == 0, result.output
    assert "2 files to analyze (of 3 in scope)" in result.output
    report = (project / "clausi" / "reports" / "findings.md").read_text(encoding="utf-8")
    assert "Partial scan" in report

    bad = CliRunner().invoke(cli_module.cli, [
        "scan", str(project), "-r", "EU-AIA", "--claude-code", "--changed-since", "no-such-ref"])
    assert bad.exit_code == 2
    assert "fetch-depth: 0" in bad.output


@pytest.mark.parametrize("findings,urgent", [
    ([{"clause_id": "A", "severity": "critical"}], True),
    ([{"clause_id": c, "severity": "high"} for c in ("A", "B", "C")], True),
    ([{"clause_id": "A", "severity": "high"}] * 5, False),   # one clause, many lines
    ([{"clause_id": "A", "severity": "medium"}], False),
])
def test_priority_does_not_hinge_on_one_critical(findings, urgent):
    from clausi.core.markdown_report import _review_summary

    summary = _review_summary(findings, {}, 1)
    assert summary["urgent"] is urgent
    assert summary["label"] == "Findings to review"
