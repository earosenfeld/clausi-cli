"""A clause nobody checked must never read as met."""

import pytest

from clausi.core.markdown_report import MarkdownGenerator, clause_state_without_findings
from clausi.core.pdf_report import PDFReportGenerator

CLAUSES = [{"id": "Article-5", "title": "Principles"},
           {"id": "Article-6", "title": "Lawfulness"},
           {"id": "Article-33-34", "title": "Breach notification"}]


def _abstain(*paths):
    return [{"clause_id": "Article-33-34", "file_path": p} for p in paths]


@pytest.mark.parametrize("clause,meta,files,expected", [
    ("Article-5", {}, 0, "Not assessed"),
    ("Article-5", {"failed_files": ["a.py: timeout"]}, 2, "Partial coverage"),
    ("Article-5", {"changed_since": "base"}, 2, "Partial coverage"),
    ("Article-5", {"truncated_files": [{"path": "large.py"}]}, 2, "Partial coverage"),
    ("Article-5", {"min_severity": "high"}, 2, "Severity filtered"),
    ("Article-5", {}, 2, "No gap detected"),
    ("Article-6", {"clauses_include": ["Article-5"]}, 2, "Not assessed"),
    ("Article-5", {"clauses_include": ["Article-5"]}, 2, "No gap detected"),
    ("Article-6", {"clauses_exclude": ["Article-6"]}, 2, "Not assessed"),
    ("Article-33-34", {"not_assessed": _abstain("a.py", "b.py")}, 2, "Insufficient evidence"),
    ("Article-33-34", {"not_assessed": _abstain("a.py")}, 2, "Partial coverage"),
    ("Article-33-34", {"not_assessed": _abstain("a.py"), "failed_files": ["b.py: timeout"]}, 2,
     "Insufficient evidence"),
    ("Article-5", {"failed_files": ["a.py: timeout", "b.py: timeout"]}, 2, "Not assessed"),
    ("Article-5", {"failed_files": ["remediation-effort scoring skipped: X: y"]}, 1,
     "No gap detected"),
])
def test_state_without_findings(clause, meta, files, expected):
    assert clause_state_without_findings(clause, meta, files) == expected


META = {"clauses_include": ["Article-5", "Article-33-34"], "not_assessed": _abstain("a.py")}


def test_saved_matrix_uses_scan_scope(tmp_path):
    MarkdownGenerator().save_all_reports(
        findings=[], project_name="p", regulation="GDPR", audit_meta=META,
        all_clauses=CLAUSES, output_dir=tmp_path, files_scanned=1)
    text = (tmp_path / "traceability_matrix.md").read_text(encoding="utf-8")
    assert "compliant" not in text
    assert "| Article-5 | Principles | 0 | No gap detected |" in text
    assert "| Article-6 | Lawfulness | 0 | Not assessed |" in text
    assert "| Article-33-34 | Breach notification | 0 | Insufficient evidence |" in text


def test_pdf_clause_index_uses_scan_scope():
    table = PDFReportGenerator()._coverage_table([], CLAUSES, META, 1)
    states = [row[3].text for row in table._cellvalues[1:]]
    assert states == ["No gap detected - human validation required",
                      "Not assessed", "Insufficient evidence"]


@pytest.mark.parametrize("meta,files,analyzed,label", [
    ({}, 0, 0, "Not assessed"),
    ({"clauses_exclude": ["Article-33-34"]}, 1, 0, "Not assessed"),
    ({"failed_files": ["a.py: timeout"]}, 1, 0, "Not assessed"),
    ({"failed_files": ["a.py: timeout"]}, 2, 1, "Partial coverage"),
    ({"not_assessed": _abstain("a.py")}, 1, 1, "Insufficient evidence"),
    ({"min_severity": "high"}, 1, 1, "Severity filtered"),
    ({"coverage": {"skipped_symlinks": ["external.py"]}}, 1, 1, "Partial coverage"),
])
def test_empty_reports_disclose_limited_coverage(tmp_path, meta, files, analyzed, label):
    clauses = [CLAUSES[-1]]
    MarkdownGenerator().save_all_reports([], "p", "GDPR", meta, clauses, tmp_path, files)
    for name in ("findings", "compliance_report", "traceability_matrix"):
        text = (tmp_path / f"{name}.md").read_text(encoding="utf-8")
        assert f"## {label}" in text
        assert "READY" not in text and "No gap detected" not in text
        if name != "traceability_matrix":
            assert f"{analyzed} of {files} selected" in text
            if "coverage" in meta:
                assert "Skipped symbolic links" in text
            if "min_severity" in meta:
                assert "below `high` are hidden" in text

    pdf = PDFReportGenerator()
    state = pdf._coverage_table([], clauses, meta, files)._cellvalues[1][3]
    assert state.text == label
    if "coverage" in meta:
        rows = pdf._scan_coverage_block(meta)[-1]._cellvalues
        assert rows[0][0].text == "Skipped symbolic links"


def test_repeat_pass_count_in_findings():
    md = MarkdownGenerator().generate_findings_md(
        [{"clause_id": "Article-5", "severity": "medium", "detection_count": 2, "detection_passes": 3}],
        "p", "GDPR", {"passes": 3}, 1, CLAUSES)
    assert "**Detected:** 2 of 3 passes" in md
    assert "READY" not in md


def test_matrix_uses_the_same_ids_as_findings_and_remediation_register():
    finding = {"clause_id": "Article-5", "severity": "medium", "finding_id": "CL-GDPR-5"}
    md = MarkdownGenerator().generate_traceability_matrix_md([finding], CLAUSES, "GDPR", "p", {}, 1)
    assert "| Article-5 | Principles | 1 | Potential gap - medium | CL-GDPR-5 |" in md
    assert "_finding_ref" not in finding
