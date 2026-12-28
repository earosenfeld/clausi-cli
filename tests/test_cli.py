"""Tests for the Clausi CLI (local, BYOK)."""

import json
from unittest.mock import patch, MagicMock

import pytest
from click.testing import CliRunner

from clausi.cli import cli
from clausi.core.scanner import scan_directory


@pytest.fixture
def runner():
    """Create a CLI runner."""
    return CliRunner()


@pytest.mark.parametrize("provider", ["--openai", "--claude", "--claude-code", "--codex"])
@pytest.mark.parametrize("key", [None, "never-send-this-key"])
def test_preview_never_authenticates_or_starts_an_agent(runner, tmp_path, provider, key):
    (tmp_path / "app.py").write_text("pass")
    with patch("clausi.cli._validate_and_get_api_key") as validate, \
         patch("openai.OpenAI") as openai, patch("anthropic.Anthropic") as claude, \
         patch("clausi.core.ai_provider.subprocess.run") as agent:
        result = runner.invoke(cli, ["scan", str(tmp_path), "-r", "GDPR", provider, "--dry-run"],
                               env={"ANTHROPIC_API_KEY": key, "OPENAI_API_KEY": key})
    assert result.exit_code == 0, result.output
    assert "app.py" in result.output
    assert "never-send-this-key" not in result.output
    for call in (validate, openai, claude, agent):
        call.assert_not_called()
    assert list(tmp_path.iterdir()) == [tmp_path / "app.py"]


def test_inherited_key_prompts_even_for_small_agent_scan(runner, tmp_path):
    (tmp_path / "app.py").write_text("pass")
    with patch("clausi.core.ai_provider.ClaudeCodeProvider.is_available", return_value=True), \
         patch("clausi.core.ai_provider.subprocess.run") as agent:
        result = runner.invoke(cli, ["scan", str(tmp_path), "-r", "GDPR", "--claude-code"],
                               input="n\n", env={"ANTHROPIC_API_KEY": "never-print-this-key"})
    assert "ANTHROPIC_API_KEY" in result.output and "Continue?" in result.output
    assert "never-print-this-key" not in result.output
    assert "cancelled" in result.output
    agent.assert_not_called()


def test_agent_scan_rejects_unenforceable_api_budget(runner, tmp_path):
    result = runner.invoke(cli, ["scan", str(tmp_path), "-r", "GDPR", "--codex", "--max-cost", "1"])
    assert result.exit_code == 2 and "cannot limit Codex billing" in result.output


def test_rejected_key_is_not_echoed(runner, tmp_path):
    key = "never-print-this-key"
    with patch("openai.OpenAI", side_effect=ValueError(f"Rejected {key}")):
        result = runner.invoke(cli, ["scan", str(tmp_path), "-r", "GDPR", "--openai"],
                               env={"OPENAI_API_KEY": key})
    assert result.exit_code == 2 and key not in result.output


@pytest.mark.parametrize("command", [["scan"], ["docs", "generate"]])
def test_linked_project_root_does_not_create_reports(command, runner, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    link = tmp_path / "alias"
    try:
        link.symlink_to(project, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks unavailable")
    result = runner.invoke(cli, [*command, str(link), "--claude-code"])
    assert result.exit_code == 2 and "link or junction" in result.output
    assert not list(project.iterdir())


def test_scan_directory(tmp_path):
    """Test directory scanning functionality."""
    test_dir = tmp_path / "test_project"
    test_dir.mkdir()

    py_file = test_dir / "test.py"
    py_file.write_text("print('Hello, World!')")

    txt_file = test_dir / "test.txt"
    txt_file.write_text("This is a text file")

    files = scan_directory(str(test_dir))

    assert len(files) == 1  # Only the Python file should be included
    assert files[0]["path"] == "test.py"
    assert files[0]["type"] == "py"
    assert files[0]["content"] == "print('Hello, World!')"


def _fake_provider(findings):
    provider = MagicMock()
    provider.name = "claude"
    provider.model = "claude-opus-5"
    provider.analyze_code.return_value = {
        "findings": findings,
        "prompt_tokens": 100,
        "completion_tokens": 50,
    }
    provider.estimate_cost.return_value = 0.01
    return provider


def test_scan_command_local_flow(runner, tmp_path):
    """A scan runs entirely locally: no HTTP calls, findings come from the mocked AI provider."""
    test_dir = tmp_path / "test_project"
    test_dir.mkdir()
    (test_dir / "test.py").write_text("print('Hello, World!')")
    (test_dir / "private.py").write_text("private")
    (test_dir / ".clausiignore").write_text("private.py")

    findings = [{
        "clause_id": "Article-9",
        "clause_text": "Risk management",
        "violation": "No risk assessment found",
        "severity": "low",
        "confidence": 0.6,
        "line_start": 1,
        "line_end": 1,
        "code_snippet": "print('Hello, World!')",
        "recommendation": "Add a risk assessment",
        "auto_fixable": False,
        "evidence": "Missing risk management code",
    }]

    reports_dir = tmp_path / "reports"
    with patch("clausi.cli.get_ai_provider", return_value=_fake_provider(findings)), \
         patch("clausi.utils.config.get_anthropic_key", return_value="sk-ant-test-key"):
        result = runner.invoke(cli, [
            "scan", str(test_dir), "-r", "EU-AIA", "--claude", "--skip-confirmation",
            "-o", str(reports_dir),
        ])

    assert result.exit_code == 0, result.output
    assert "Article-9" in result.output
    assert (reports_dir / "findings.md").exists()
    assert (reports_dir / "report.pdf").exists()
    assert (reports_dir / "report.pdf").stat().st_size > 5_000
    assert (reports_dir / "remediation_register.csv").exists()
    assert (reports_dir / "scan_snapshot.json").exists()
    manifest = json.loads((reports_dir / "scan_manifest.json").read_text())
    assert manifest["analyzed"]["file_count"] == 1
    assert manifest["not_analyzed"]["ignored_by_rule"][0]["path"] == "private.py"
    assert (test_dir / ".clausi" / "remediation.yml").exists()


def test_scan_needs_a_key_or_a_local_agent(runner, tmp_path):
    """With no key AND no agent CLI installed, scan exits with guidance.

    It must never fall through to a hosted backend - there isn't one.
    """
    test_dir = tmp_path / "test_project"
    test_dir.mkdir()
    (test_dir / "test.py").write_text("print('hi')")

    with patch("clausi.utils.config.get_anthropic_key", return_value=None), \
         patch("clausi.utils.config.get_openai_key", return_value=None), \
         patch("clausi.core.ai_provider.shutil.which", return_value=None):
        result = runner.invoke(cli, ["scan", str(test_dir), "-r", "EU-AIA"])

    assert result.exit_code != 0
    assert "No AI backend found" in result.output
    # Both routes out of the error should be offered.
    assert "Claude Code" in result.output
    assert "ANTHROPIC_API_KEY" in result.output


def test_scan_falls_back_to_local_agent_when_no_key(runner, tmp_path):
    """An installed, signed-in agent CLI means no API key is needed at all."""
    test_dir = tmp_path / "test_project"
    test_dir.mkdir()
    (test_dir / "test.py").write_text("print('hi')")

    with patch("clausi.utils.config.get_anthropic_key", return_value=None), \
         patch("clausi.utils.config.get_openai_key", return_value=None), \
         patch("clausi.core.ai_provider.shutil.which", return_value="/usr/bin/claude"), \
         patch("clausi.core.ai_provider.subprocess.run",
               return_value=MagicMock(returncode=0, stdout='{"findings": []}', stderr="")):
        result = runner.invoke(cli, [
            "scan", str(test_dir), "-r", "EU-AIA", "--skip-confirmation",
        ])

    assert result.exit_code == 0, result.output
    assert "no API key needed" in result.output


def _fake_docs_provider():
    provider = MagicMock()
    provider.name = "claude"
    provider.model = "claude-opus-5"
    provider.generate_text.return_value = {
        "text": "# Doc\n\nGenerated content.",
        "prompt_tokens": 500,
        "completion_tokens": 200,
    }
    provider.estimate_cost.return_value = 0.05
    return provider


def test_docs_generate_local_flow(runner, tmp_path):
    """docs generate runs entirely locally and writes all four doc files."""
    test_dir = tmp_path / "test_project"
    test_dir.mkdir()
    (test_dir / "app.py").write_text("def main():\n    pass\n")

    out_dir = tmp_path / "docs_out"
    provider = _fake_docs_provider()
    with patch("clausi.cli.get_ai_provider", return_value=provider), \
         patch("clausi.utils.config.get_anthropic_key", return_value="sk-ant-test-key"):
        result = runner.invoke(cli, [
            "docs", "generate", str(test_dir), "--claude", "--skip-confirmation",
            "-o", str(out_dir),
        ])

    assert result.exit_code == 0, result.output
    assert provider.generate_text.call_count == 4
    for filename in ("index.md", "architecture.md", "components.md", "security.md"):
        assert (out_dir / filename).exists()
