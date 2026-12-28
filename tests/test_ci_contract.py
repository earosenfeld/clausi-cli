"""What CI relies on: the spending limit, the severity gate, the exit code and the changed-file list."""

import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from clausi.core import compliance_analyzer
from clausi.core.ai_provider import MAX_ANALYSIS_TOKENS, AIProviderError, ClaudeProvider, OpenAIProvider
from clausi.core.compliance_analyzer import CostBudget, run_scan
from test_scan_resilience import CLAUSES, _fake_local_scan, _NullCache


class _KeyedCache(_NullCache):
    def generate_cache_key(self, content, *args, **kwargs):
        return content


def _files(count):
    return [{"path": f"f{i}.py", "content": f"x = {i}"} for i in range(count)]


def _claude(monkeypatch, reply):
    """A Claude provider whose network call is `reply()`."""
    provider = ClaudeProvider(api_key="")
    provider._client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kwargs: reply()))
    return provider


def _reply(text='{"findings": []}', output_tokens=MAX_ANALYSIS_TOKENS, stop="end_turn"):
    return SimpleNamespace(
        stop_reason=stop, content=[SimpleNamespace(text=text)],
        usage=SimpleNamespace(input_tokens=1000, output_tokens=output_tokens,
                              cache_read_input_tokens=0, cache_creation_input_tokens=0))


@pytest.mark.parametrize("passes", [1, 3])
@pytest.mark.parametrize("reply", [
    _reply(),                                    # long answers, far above the estimate
    _reply(text="not json"),                     # billed, unusable
    _reply(text='{"find', stop="max_tokens"),    # billed, cut off
])
def test_real_charges_never_pass_max_cost(monkeypatch, reply, passes):
    billed = []
    lock = threading.Lock()

    def call():
        with lock:
            billed.append(1000 * 5 / 1e6 + MAX_ANALYSIS_TOKENS * 25 / 1e6)
        time.sleep(0.01)
        return reply

    budget = CostBudget(0.50)
    result = run_scan(files=_files(12), regulation="Reg", clauses=CLAUSES, passes=passes,
                      provider=_claude(monkeypatch, call), cache=_KeyedCache(), budget=budget)

    assert billed, "the limit leaves room for at least one call"
    assert sum(billed) <= 0.50
    assert budget.spent == pytest.approx(sum(billed))
    assert result["token_usage"]["cost"] == pytest.approx(sum(billed))
    assert budget.stopped
    assert result["failed_count"] > 0


def test_a_roomy_limit_still_scans_everything_at_once(monkeypatch):
    running, peak, lock = [0], [0], threading.Lock()

    def call():
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return _reply(output_tokens=100)

    budget = CostBudget(50)
    result = run_scan(files=_files(8), regulation="Reg", clauses=CLAUSES,
                      provider=_claude(monkeypatch, call), cache=_KeyedCache(), budget=budget)
    assert result["failed_count"] == 0 and not budget.stopped
    assert peak[0] > 1


def test_a_call_that_got_no_reply_costs_nothing(monkeypatch):
    def call():
        raise ValueError("refused")

    budget = CostBudget(0.50)
    result = run_scan(files=_files(4), regulation="Reg", clauses=CLAUSES,
                      provider=_claude(monkeypatch, call), cache=_KeyedCache(), budget=budget)
    assert budget.spent == pytest.approx(0)
    assert not budget.stopped
    assert result["failed_count"] == 4


@pytest.mark.parametrize("choices", [
    [], [SimpleNamespace(finish_reason="length", message=SimpleNamespace(content="{"))],
    [SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=None))],
])
def test_unusable_openai_reply_reports_what_was_billed(choices):
    provider = OpenAIProvider(api_key="")
    response = SimpleNamespace(choices=choices, usage=SimpleNamespace(prompt_tokens=900, completion_tokens=70))
    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **k: response)))
    with pytest.raises(AIProviderError) as caught:
        provider.analyze_code("Reg", CLAUSES, "a.py", "x")
    assert caught.value.usage == {"prompt_tokens": 900, "completion_tokens": 70}


def test_spending_past_the_limit_is_flagged():
    budget = CostBudget(1.0)
    budget.reserve(0.5)
    budget.record(0.5, 1.2)
    assert budget.exceeded


def _scan(cli_module, project, *options):
    return CliRunner().invoke(cli_module.cli, [
        "scan", str(project), "-r", "EU-AIA", "--claude-code", "--no-cache", *options])


@pytest.mark.parametrize("fail_on,exit_code", [("high", 1), ("critical", 0)])
def test_min_severity_does_not_hide_findings_from_fail_on(tmp_path, monkeypatch, fail_on, exit_code):
    cli_module, project = _fake_local_scan(
        tmp_path, monkeypatch, [{"clause_id": "Article-14", "severity": "high"}])
    result = _scan(cli_module, project, "--min-severity", "critical", "--fail-on", fail_on)
    assert result.exit_code == exit_code, result.output


def test_one_failed_file_makes_the_scan_exit_2(tmp_path, monkeypatch):
    cli_module, project = _fake_local_scan(tmp_path, monkeypatch, [])
    (project / "broken.py").write_text("y = 1\n", encoding="utf-8")
    provider_for = cli_module.get_ai_provider

    def flaky(*args):
        provider = provider_for(*args)
        analyze = provider.analyze_code

        def analyze_code(regulation, clauses, file_path, code):
            if "broken" in str(file_path):
                raise AIProviderError("simulated outage")
            return analyze(regulation, clauses, file_path, code)

        provider.analyze_code = analyze_code
        return provider

    monkeypatch.setattr(cli_module, "get_ai_provider", flaky)
    result = _scan(cli_module, project)
    assert result.exit_code == 2, result.output
    assert "The scan is incomplete" in result.output
    assert "Scan completed" not in result.output
    assert (project / "clausi" / "reports" / "findings.md").exists()


def test_changed_since_keeps_names_git_would_quote(tmp_path, monkeypatch):
    cli_module, project = _fake_local_scan(tmp_path, monkeypatch, [])

    def git(*args):
        subprocess.run(["git", "-C", str(project), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                       check=True, capture_output=True)

    (project / "café.py").write_text("x = 1\n", encoding="utf-8")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "base")
    git("branch", "base")
    (project / "café.py").write_text("x = 2\n", encoding="utf-8")   # changed
    (project / "日本 語.py").write_text("y = 1\n", encoding="utf-8")  # untracked
    result = _scan(cli_module, project, "--changed-since", "base")
    assert result.exit_code == 0, result.output
    assert "2 files to analyze (of 3 in scope)" in result.output
