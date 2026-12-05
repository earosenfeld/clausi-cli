"""SARIF 2.1.0 output, so code-scanning tools can show findings on the code.

GitHub code scanning (github/codeql-action/upload-sarif) and most IDE SARIF
viewers read this file and put each finding on the lines it cites. Written
locally beside the other reports; nothing is uploaded unless the user's own
CI uploads it.
"""

import json
import re
from urllib.parse import quote
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, Iterable, List, Optional

from clausi import __version__

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"

# SARIF has three result levels; GitHub ranks alerts by the rule's numeric
# "security-severity" (0-10), so both are set.
LEVELS = {"critical": "error", "high": "error", "medium": "warning", "low": "note", "info": "note"}
SECURITY_SEVERITY = {"critical": "9.5", "high": "8.0", "medium": "5.5", "low": "3.0", "info": "1.0"}
SEVERITY_ORDER = ["info", "low", "medium", "high", "critical"]

_LINES = re.compile(r"lines?\s+(\d+)(?:\s*-\s*(\d+))?", re.IGNORECASE)


def _region(finding: Dict[str, Any]) -> Optional[Dict[str, int]]:
    match = _LINES.search(str(finding.get("location") or ""))
    if not match:
        return None
    start = int(match.group(1))
    end = int(match.group(2) or start)
    if start < 1:
        return None
    return {"startLine": start, "endLine": max(start, end)}


def _uri(file_path: str) -> str:
    """Repository-relative, forward slashes: SARIF URIs are URI references."""
    path = PureWindowsPath(str(file_path)).as_posix() if "\\" in str(file_path) else str(file_path)
    while path.startswith("./"):
        path = path[2:]
    return quote(path)


def _rule_id(regulation_code: str, clause_id: str) -> str:
    return f"{regulation_code}/{clause_id}"


def build_sarif(findings: Iterable[Dict[str, Any]], regulation_name: str, regulation_code: str,
                clauses: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    real = [f for f in findings if f.get("clause_id") != "TOKEN-USAGE"]
    titles = {c.get("id"): c.get("title", "") for c in (clauses or [])}

    worst: Dict[str, str] = {}
    for f in real:
        clause = f.get("clause_id") or "Unspecified"
        sev = f.get("severity") if f.get("severity") in SEVERITY_ORDER else "medium"
        if clause not in worst or SEVERITY_ORDER.index(sev) > SEVERITY_ORDER.index(worst[clause]):
            worst[clause] = sev

    rules = []
    for clause, sev in sorted(worst.items()):
        title = titles.get(clause) or clause
        rules.append({
            "id": _rule_id(regulation_code, clause),
            "name": re.sub(r"[^A-Za-z0-9]+", "", title.title()) or clause,
            "shortDescription": {"text": f"{regulation_name} {clause}: {title}"},
            "fullDescription": {"text": f"Potential gap against {regulation_name} {clause} ({title}), "
                                        "flagged by an automated first pass. A person must review it."},
            "properties": {"security-severity": SECURITY_SEVERITY[sev],
                           "tags": ["compliance", regulation_code]},
        })
    index = {rule["id"]: i for i, rule in enumerate(rules)}

    results = []
    for f in real:
        clause = f.get("clause_id") or "Unspecified"
        rule_id = _rule_id(regulation_code, clause)
        sev = f.get("severity") if f.get("severity") in SEVERITY_ORDER else "medium"
        text = " ".join(str(f.get("explanation") or f.get("statement") or "Potential gap").split())
        fix = " ".join(str(f.get("recommended_solution") or "").split())
        location: Dict[str, Any] = {"artifactLocation": {"uri": _uri(f.get("file_path", ""))}}
        region = _region(f)
        if region:
            location["region"] = region
        result = {
            "ruleId": rule_id,
            "ruleIndex": index[rule_id],
            "level": LEVELS[sev],
            "message": {"text": text + (f" Suggested fix: {fix}" if fix else "")},
            "locations": [{"physicalLocation": location}],
            "properties": {"severity": sev, "regulation": regulation_name, "clause": clause},
        }
        if f.get("finding_id"):
            # Stable across scans, so code scanning tracks one alert per finding.
            result["partialFingerprints"] = {"clausiFindingId/v1": str(f["finding_id"])}
        results.append(result)

    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {
                "name": "Clausi",
                "version": __version__,
                "informationUri": "https://github.com/earosenfeld/clausi-cli",
                "rules": rules,
            }},
            "automationDetails": {"id": f"clausi/{regulation_code}/"},
            "results": results,
        }],
    }


def save_sarif(findings: Iterable[Dict[str, Any]], output_dir: Path, regulation_name: str,
               regulation_code: str, clauses: Optional[List[Dict[str, Any]]] = None) -> str:
    path = Path(output_dir) / "findings.sarif"
    path.write_text(json.dumps(build_sarif(findings, regulation_name, regulation_code, clauses),
                               indent=2), encoding="utf-8")
    return str(path)
