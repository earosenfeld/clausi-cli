import csv
import json
import os
from pathlib import Path

import yaml

from clausi.core.cache import LocalCache
from clausi.core.compliance_analyzer import run_scan
from clausi.core.finding_lifecycle import commit_lifecycle, prepare_findings
from clausi.core.remediation_register import read_customer_edits, save_remediation_register


def _finding(explanation="Missing review gate", severity="high"):
    return {
        "clause_id": "Article-14",
        "file_path": "src/model.py",
        "location": "lines 10-18",
        "severity": severity,
        "explanation": explanation,
        "statement": "Provide effective human oversight",
        "recommended_solution": "Add an approval gate",
        "confidence": 0.92,
    }


def _write_reports(project, findings, **kwargs):
    reports = project / "clausi" / "reports"
    result = prepare_findings(findings, "EU-AIA", project, reports, **kwargs)
    save_remediation_register(findings, reports)
    commit_lifecycle(result)
    return result


def _update_yaml(project, finding_id, **values):
    path = project / ".clausi" / "remediation.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["findings"][finding_id].update(values)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _write_register(project, rows):
    path = project / "clausi" / "reports" / "remediation_register.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_yaml_edits_survive_an_untouched_register(tmp_path):
    first = _write_reports(tmp_path, [_finding()])
    fid = first["findings"][0]["finding_id"]
    _update_yaml(tmp_path, fid, owner="Privacy", status="In progress",
                 ticket="GRC-42", reviewer_notes="A private note")

    for _ in range(2):
        result = _write_reports(tmp_path, [_finding()])
        finding = result["findings"][0]
        assert finding["owner"] == "Privacy"
        assert finding["status"] == "In progress"
        assert finding["ticket"] == "GRC-42"
        assert finding["reviewer_notes"] == "A private note"
        snapshot = result["snapshot_path"].read_text(encoding="utf-8")
        assert "A private note" not in snapshot
        assert "GRC-42" not in snapshot


def test_register_merges_per_field_and_preserves_missing_columns(tmp_path):
    initial = dict(_finding(), ticket="GRC-12", target_date="2027-01-01",
                   reviewer_notes="Review requested", owner="Engineering")
    fid = _write_reports(tmp_path, [initial])["findings"][0]["finding_id"]
    _update_yaml(tmp_path, fid, owner="Privacy", ticket="GRC-45", status="In progress")
    _write_register(tmp_path, [{
        "Finding ID": fid, "Owner": "Engineering", "Ticket": "GRC-67",
        "Status": "Open", "Reviewer Notes": "",
    }])
    finding = _write_reports(tmp_path, [_finding()])["findings"][0]
    assert finding["owner"] == "Privacy"
    assert finding["status"] == "In progress"
    assert finding["ticket"] == "GRC-67"
    assert finding["reviewer_notes"] == ""
    assert finding["target_date"] == "2027-01-01"
    assert finding["treatment"] == initial["recommended_solution"]


def test_short_register_row_does_not_clear_unwritten_cells(tmp_path):
    first = dict(_finding(), ticket="GRC-12", reviewer_notes="Keep this note")
    fid = _write_reports(tmp_path, [first])["findings"][0]["finding_id"]
    register = tmp_path / "clausi" / "reports" / "remediation_register.csv"
    register.write_text(
        f"Finding ID,Owner,Ticket,Reviewer Notes\n{fid},Privacy\n", encoding="utf-8"
    )
    finding = _write_reports(tmp_path, [_finding()])["findings"][0]
    assert finding["owner"] == "Privacy"
    assert finding["ticket"] == "GRC-12"
    assert finding["reviewer_notes"] == "Keep this note"


def test_cleared_cells_remain_blank_after_register_regeneration(tmp_path):
    initial = dict(_finding(), owner="Privacy", status="In progress", ticket="GRC-1",
                   target_date="2027-01-01", reviewer_notes="Review requested")
    fid = _write_reports(tmp_path, [initial])["findings"][0]["finding_id"]
    _write_register(tmp_path, [{
        "Finding ID": fid, "Owner": "", "Target Date": "", "Ticket": "",
        "Reviewer Notes": "", "Treatment": "", "Status": "",
    }])
    for _ in range(2):
        result = _write_reports(tmp_path, [dict(_finding(), responsible_party="Engineering")])
        edits = read_customer_edits(result["snapshot_path"].parent)[fid]
        assert len(edits) == 6
        assert set(edits.values()) == {""}
        assert result["findings"][0]["recommended_solution"]


def test_missing_and_carried_findings_retain_last_register_edits(tmp_path):
    other = dict(_finding(), file_path="src/other.py")
    first = _write_reports(tmp_path, [_finding(), other])
    missing, carried = [f["finding_id"] for f in first["findings"]]
    _write_register(tmp_path, [
        {"Finding ID": missing, "Owner": "Review", "Status": "Verified"},
        {"Finding ID": carried, "Owner": "Privacy", "Status": "In progress"},
        {"Finding ID": "unknown", "Owner": "Other", "Status": "Open"},
    ])
    partial = _write_reports(tmp_path, [], scanned_paths=["src/model.py"])
    assert partial["resolved_findings"][0]["owner"] == "Review"
    assert partial["resolved_findings"][0]["last_status"] == "Verified"
    assert partial["snapshot"]["findings"][carried]["status"] == "In progress"
    assert "unknown" not in partial["remediation_store"]["findings"]
    full = _write_reports(tmp_path, [_finding(), dict(_finding(), file_path="src/other.py")])
    assert full["findings"][0]["status"] == "Reopened"
    assert full["findings"][1]["owner"] == "Privacy"
    assert full["findings"][1]["status"] == "In progress"


def test_legacy_snapshot_preserves_yaml_and_detects_a_newer_register(tmp_path):
    for source in ("yaml", "csv"):
        project = tmp_path / source
        first = _write_reports(project, [_finding()])
        fid = first["findings"][0]["finding_id"]
        snapshot = first["snapshot"]
        snapshot["findings"][fid].pop("register_hashes", None)
        path = first["snapshot_path"]
        path.write_text(json.dumps(snapshot), encoding="utf-8")
        register = path.parent / "remediation_register.csv"
        os.utime(register, (100, 100))
        os.utime(path, (200, 200))
        if source == "csv":
            _write_register(project, [{"Finding ID": fid, "Owner": "Privacy"}])
        else:
            _update_yaml(project, fid, owner="Privacy")
        assert _write_reports(project, [_finding()])["findings"][0]["owner"] == "Privacy"


def test_stable_id_and_scan_comparison(tmp_path: Path):
    project = tmp_path / "project"
    output = project / "clausi" / "reports"
    project.mkdir()

    first_findings = [_finding()]
    first = prepare_findings(first_findings, "EU-AIA", project, output)
    first_id = first_findings[0]["finding_id"]
    assert first["is_baseline"] is True
    assert first_findings[0]["change_status"] == "new"
    assert first_findings[0]["risk_score"] is None
    commit_lifecycle(first)

    second_findings = [_finding()]
    second = prepare_findings(second_findings, "EU-AIA", project, output)
    assert second_findings[0]["finding_id"] == first_id
    assert second_findings[0]["change_status"] == "unchanged"
    commit_lifecycle(second)

    # Rewording alone is model variance, not a change in the assessment.
    reworded = [_finding(explanation="The review gate is missing")]
    prepare_findings(reworded, "EU-AIA", project, output)
    assert reworded[0]["change_status"] == "unchanged"

    changed_findings = [_finding(severity="critical")]
    changed = prepare_findings(changed_findings, "EU-AIA", project, output)
    assert changed_findings[0]["finding_id"] == first_id
    assert changed_findings[0]["change_status"] == "changed"


def test_customer_workflow_state_is_preserved_and_reopened(tmp_path: Path):
    project = tmp_path / "project"
    output = project / "clausi" / "reports"
    project.mkdir()
    first = prepare_findings([_finding()], "EU-AIA", project, output)
    finding_id = first["findings"][0]["finding_id"]
    commit_lifecycle(first)

    remediation_path = project / ".clausi" / "remediation.yml"
    remediation = yaml.safe_load(remediation_path.read_text(encoding="utf-8"))
    remediation["findings"][finding_id].update({
        "owner": "Privacy",
        "status": "Verified",
        "target_date": "2026-09-30",
        "ticket": "GRC-42",
    })
    remediation_path.write_text(yaml.safe_dump(remediation, sort_keys=False), encoding="utf-8")

    current_findings = [_finding()]
    current = prepare_findings(current_findings, "EU-AIA", project, output)
    finding = current_findings[0]
    assert finding["change_status"] == "reopened"
    assert finding["status"] == "Reopened"
    assert finding["owner"] == "Privacy"
    assert finding["target_date"] == "2026-09-30"
    assert finding["ticket"] == "GRC-42"


def test_resolved_count_tracks_missing_prior_finding(tmp_path: Path):
    project = tmp_path / "project"
    output = project / "clausi" / "reports"
    project.mkdir()
    first = prepare_findings([_finding()], "EU-AIA", project, output)
    commit_lifecycle(first)

    current = prepare_findings([], "EU-AIA", project, output)
    assert current["change_summary"]["resolved"] == 1
    assert len(current["resolved_ids"]) == 1


def test_moved_lines_keep_the_finding_and_its_workflow_state(tmp_path: Path):
    """The ID includes the line range; a shift used to orphan the customer's owner/ticket."""
    project = tmp_path / "project"
    output = project / "clausi" / "reports"
    project.mkdir()
    first = prepare_findings([_finding()], "EU-AIA", project, output)
    finding_id = first["findings"][0]["finding_id"]
    commit_lifecycle(first)

    remediation_path = project / ".clausi" / "remediation.yml"
    remediation = yaml.safe_load(remediation_path.read_text(encoding="utf-8"))
    remediation["findings"][finding_id].update({"owner": "Privacy", "ticket": "GRC-7"})
    remediation_path.write_text(yaml.safe_dump(remediation, sort_keys=False), encoding="utf-8")

    moved = _finding()
    moved["location"] = "lines 14-22"
    current = prepare_findings([moved], "EU-AIA", project, output)

    assert moved["finding_id"] == finding_id
    assert moved["owner"] == "Privacy" and moved["ticket"] == "GRC-7"
    assert current["change_summary"]["resolved"] == 0
    assert current["change_summary"]["new"] == 0


def test_two_findings_on_one_clause_each_keep_their_own_id(tmp_path: Path):
    project = tmp_path / "project"
    output = project / "clausi" / "reports"
    project.mkdir()
    a, b = _finding(), _finding(explanation="Second gap")
    b["location"] = "lines 80-90"
    first = prepare_findings([a, b], "EU-AIA", project, output)
    ids = {f["location"]: f["finding_id"] for f in first["findings"]}
    commit_lifecycle(first)

    a2, b2 = _finding(), _finding(explanation="Second gap")
    a2["location"], b2["location"] = "lines 12-20", "lines 83-93"
    prepare_findings([b2, a2], "EU-AIA", project, output)
    assert a2["finding_id"] == ids["lines 10-18"]
    assert b2["finding_id"] == ids["lines 80-90"]


def test_a_new_finding_on_another_file_stays_new(tmp_path: Path):
    project = tmp_path / "project"
    output = project / "clausi" / "reports"
    project.mkdir()
    commit_lifecycle(prepare_findings([_finding()], "EU-AIA", project, output))
    other = _finding()
    other["file_path"] = "src/other.py"
    current = prepare_findings([_finding(), other], "EU-AIA", project, output)
    assert other["change_status"] == "new"
    assert current["change_summary"]["unchanged"] == 1


def test_only_a_moved_risk_band_counts_as_changed(tmp_path: Path):
    project = tmp_path / "project"
    output = project / "clausi" / "reports"
    project.mkdir()
    scored = _finding()
    scored.update({"impact_score": 4, "likelihood_score": 3})
    commit_lifecycle(prepare_findings([scored], "EU-AIA", project, output))

    wobble = _finding()
    wobble.update({"impact_score": 4, "likelihood_score": 4})   # 12 -> 16: still High
    prepare_findings([wobble], "EU-AIA", project, output)
    assert wobble["change_status"] == "unchanged"

    rescored = _finding()
    rescored.update({"impact_score": 5, "likelihood_score": 5})  # 25: Critical
    prepare_findings([rescored], "EU-AIA", project, output)
    assert rescored["change_status"] == "changed"


def test_partial_scan_does_not_resolve_findings_it_did_not_look_at(tmp_path: Path):
    project = tmp_path / "project"
    output = project / "clausi" / "reports"
    project.mkdir()
    other = _finding()
    other["file_path"] = "src/other.py"
    commit_lifecycle(prepare_findings([_finding(), other], "EU-AIA", project, output))

    # Only src/model.py changed, and its finding is gone.
    partial = prepare_findings([], "EU-AIA", project, output, scanned_paths=["src/model.py"])
    assert partial["change_summary"]["resolved"] == 1
    assert [r["file_path"] for r in partial["resolved_findings"]] == ["src/model.py"]
    commit_lifecycle(partial)

    # The untouched file's finding survives for the next full scan.
    full = prepare_findings([other], "EU-AIA", project, output)
    assert other["change_status"] == "unchanged"
    assert full["change_summary"]["resolved"] == 0


class _PartialProvider:
    name = "synthetic"
    model = "synthetic"

    def estimate_cost(self, *args):
        return 0

    def analyze_code(self, regulation, clauses, file_path, code):
        if file_path == "failed.py":
            raise RuntimeError("fixture failure")
        if code == "abstain":
            return {"findings": [], "not_assessed": [{"clause_id": "Article-14"}]}
        if code == "hidden":
            return {"findings": [{
                "clause_id": "Article-14", "severity": "low",
                "line_start": 10, "line_end": 18,
            }]}
        return {"findings": []}


def test_only_missing_findings_in_the_assessed_scope_can_close(tmp_path):
    files = [
        {"path": "failed.py", "content": "error"},
        {"path": "truncated.py", "content": "too much source"},
        {"path": "abstain.py", "content": "abstain"},
        {"path": "hidden.py", "content": "hidden"},
        {"path": "clear.py", "content": "source"},
    ]
    previous = [dict(_finding(), file_path=f["path"]) for f in files]
    previous.extend([
        dict(_finding(), file_path="ignored.py"),
        dict(_finding(), file_path="clear.py", clause_id="Article-15"),
        dict(_finding(), file_path="abstain.py", clause_id="Article-9"),
        dict(_finding(), file_path="hidden.py", location="lines 99-102"),
    ])
    _write_reports(tmp_path, previous)
    result = run_scan(
        files, "EU AI Act", [{"id": "Article-14"}, {"id": "Article-15"}, {"id": "Article-9"}],
        _PartialProvider(), LocalCache(cache_dir=tmp_path),
        clauses_exclude=["Article-15"], max_file_chars=8, min_severity="high",
    )
    assert set(result["analyzed_paths"]) == {"truncated.py", "abstain.py", "hidden.py", "clear.py"}
    assert result["clause_ids"] == ["Article-14", "Article-9"]
    assert result["filtered_count"] == 1
    assert result["findings"] == []
    partial = _write_reports(tmp_path, result["findings"], scan_result=result)
    expected = {previous[4]["finding_id"], previous[7]["finding_id"], previous[8]["finding_id"]}
    assert set(partial["resolved_ids"]) == expected
    assert set(partial["snapshot"]["findings"]) == {f["finding_id"] for f in previous} - expected

    # A later full run can resolve the carried findings without counting old ones twice.
    full = _write_reports(tmp_path, [], scan_result={
        "analyzed_paths": [f["file_path"] for f in previous],
        "clause_ids": ["Article-14", "Article-15", "Article-9"],
    })
    assert set(full["resolved_ids"]) == set(partial["snapshot"]["findings"])


def test_empty_analysis_or_missing_filter_detail_never_closes_prior_ids(tmp_path):
    first = _write_reports(tmp_path, [_finding()])
    for extra in ({"analyzed_paths": []}, {"clause_ids": []}, {"filtered_count": 1}):
        partial = _write_reports(tmp_path, [], scan_result={
            "analyzed_paths": ["src/model.py"], "clause_ids": ["Article-14"], **extra,
        })
        assert partial["resolved_ids"] == []
        assert partial["snapshot"]["findings"] == first["snapshot"]["findings"]


def test_cached_abstention_stays_with_the_current_file(tmp_path):
    cache = LocalCache(cache_dir=tmp_path)
    for name in ("first.py", "second.py"):
        result = run_scan(
            [{"path": name, "content": "abstain"}], "EU AI Act",
            [{"id": "Article-14"}], _PartialProvider(), cache,
        )
        assert result["not_assessed"][0]["file_path"] == name
        assert result["clause_ids"] == ["Article-14"]
        assert result["analyzed_paths"] == [name]
        assert result["filtered_count"] == 0
    assert result["cache_stats"]["cache_hits"] == 1


def test_later_pass_cannot_hide_an_abstention_from_a_cached_first_pass(tmp_path):
    class _Followup(_PartialProvider):
        def analyze_code(self, *args):
            return {"findings": []}

    cache = LocalCache(cache_dir=tmp_path)
    clauses = [{"id": "Article-14"}]
    run_scan([{"path": "initial.py", "content": "abstain"}], "EU AI Act", clauses,
             _PartialProvider(), cache)
    result = run_scan([{"path": "new.py", "content": "abstain"}], "EU AI Act", clauses,
                      _Followup(), cache, passes=3)
    assert result["cache_stats"]["passes_reused"] == 1
    assert [entry["file_path"] for entry in result["not_assessed"]] == ["new.py"]


def test_similar_file_names_are_not_evidence_for_an_ignored_path(tmp_path):
    _write_reports(tmp_path, [_finding()])
    partial = _write_reports(tmp_path, [], scan_result={
        "analyzed_paths": ["src/MODEL.py"], "clause_ids": ["Article-14"],
    })
    assert not partial["resolved_ids"]


def test_switching_frameworks_does_not_resolve_or_reuse_other_framework_ids(tmp_path):
    first = _write_reports(tmp_path, [_finding(), dict(_finding(), file_path="other.py")])
    current = prepare_findings(
        [_finding()], "GDPR", tmp_path, first["snapshot_path"].parent,
        scan_result={"analyzed_paths": ["src/model.py", "other.py"], "clause_ids": ["Article-14"]},
    )
    assert current["resolved_ids"] == []
    assert current["findings"][0]["finding_id"].startswith("CL-GDPR-")
    assert current["is_baseline"]
