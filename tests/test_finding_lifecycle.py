from pathlib import Path

import yaml

from clausi.core.finding_lifecycle import commit_lifecycle, prepare_findings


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
