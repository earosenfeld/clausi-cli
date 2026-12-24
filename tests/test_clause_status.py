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
    ("Article-5", {}, 2, "No gap detected"),
    ("Article-6", {"clauses_include": ["Article-5"]}, 2, "Not assessed"),
    ("Article-5", {"clauses_include": ["Article-5"]}, 2, "No gap detected"),
    ("Article-6", {"clauses_exclude": ["Article-6"]}, 2, "Not assessed"),
    ("Article-33-34", {"not_assessed": _abstain("a.py", "b.py")}, 2, "Insufficient evidence"),
    ("Article-33-34", {"not_assessed": _abstain("a.py")}, 2, "No gap detected"),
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
