# Clausi CLI

**What it is:** a free command-line tool that users install (`pip install clausi`)
and run on their own machines to scan a codebase against regulations. Everything
(file discovery, AI calls, caching, report generation) runs on the user's machine.
There is no hosted backend in the scan path.

**Whose AI runs a scan? Always the end user's own - never Eric's, never a Clausi
server.** Two routes:
1. **Their own coding agent** (`--claude-code`, `--codex`): Clausi shells out to
   the Claude Code or Codex CLI the user already has installed and signed in.
   No API key; it runs under whatever plan covers that CLI.
2. **Their own API key** (`--claude`, `--openai`): direct to `api.anthropic.com`
   or `api.openai.com`, billed to the user.

"Claude Code" here always means the *user's* install. Eric's Claude Code is only
involved when a scan is run on this machine as a test, because then Eric is the
user. Clausi has no AI account and no model spend of its own.

**Positioning (2026-08-20, Eric + CEO decision): "The compliance scanner that
never sees your code."** Be precise in any copy: code content is sent to the
user's own chosen AI provider under the user's own account - that is NOT the
same claim as "nothing leaves your machine." Never overclaim zero egress; the
accurate claim is "Clausi never sees your code; your code goes only to the AI
provider you choose, under your own account."

Business model (not yet built — do not add pricing/paywall copy or code):
CLI stays free forever; future monetization is a subscription to
maintained regulation packs (versioned, dated clause definitions). This is
why `clausi/data/regulations/*.yml` carry `version`/`effective_date`/
`last_updated` fields — the legal-content schema needs to support dated
updates now, even though nothing is sold yet.

## Related Projects

- **Backend:** `../../clausi/.claude/CLAUDE.md` (no longer used by this CLI's scan flow)
- **Frontend:** `../../clausi-frontend/.claude/CLAUDE.md`

## Detailed Documentation

Legacy deep-dive docs (from the hosted-backend era) are archived at `../archive/CLAUDE/`. Read on demand only — never @-import them; treat pricing/backend-flow content there as historical, not current.

Area-specific rules live in `.claude/rules/` (provider/local-scan patterns, testing + packaging) and load automatically when you touch matching files.

---

## Quick Reference

```bash
# Interactive mode (default)
clausi

# Direct scan commands - all use the user's own AI
clausi scan . -r EU-AIA                    # Auto-detect: API key in env, else a local agent CLI
clausi scan . -r EU-AIA --claude-code      # User's local Claude Code (no API key)
clausi scan . -r EU-AIA --codex            # User's local Codex CLI (no API key)
clausi scan . -r EU-AIA --claude           # User's Anthropic API key
clausi scan . -r EU-AIA --openai           # User's OpenAI API key

# Other commands
clausi config show                          # View configuration
clausi cache stats / clausi cache clear     # Local scan-result cache
```

## Tech Stack

- **Framework:** Click (CLI), Rich (UI), Questionary (Interactive)
- **Language:** Python 3.8+
- **Config:** YAML (~/.clausi/config.yml)
- **AI:** `anthropic` / `openai` SDKs (called directly with the user's key), or a subprocess to the user's `claude` / `codex` CLI

## Project Structure

```
clausi/
├── cli.py                      # Main CLI commands & orchestration
├── core/
│   ├── scanner.py               # File discovery & filtering
│   ├── clause_selector.py       # Preset/clause scoping
│   ├── ai_provider.py           # API-key providers + local agent CLI providers + prompt template
│   ├── cache.py                 # Local on-disk scan-result cache
│   ├── compliance_analyzer.py   # Concurrent scan orchestration + effort bumping
│   ├── markdown_report.py       # Local Markdown report generation
│   ├── pdf_report.py            # Customer PDF report (ReportLab)
│   └── docs_generator.py        # Local AI docs generation (index/architecture/components/security.md)
├── data/
│   └── regulations/             # Bundled built-in regulation YAML (EU-AIA, GDPR, ...) — each has version/effective_date/last_updated
├── utils/
│   ├── config.py                # Config + the user's API key storage
│   ├── emoji.py                 # Cross-platform emoji
│   └── regulations.py           # Built-in + custom regulation loading (local, no network)
└── tui/
    └── interactive.py           # Interactive mode (questionary)
```

## Key Files

| File | Purpose |
|------|---------|
| `cli.py: _resolve_provider_and_model` | Provider detection (local agent CLI or API key; no hosted mode) |
| `cli.py: scan` | Main scan command — local flow, no backend calls |
| `core/ai_provider.py` | Direct Anthropic/OpenAI SDK calls, `claude`/`codex` subprocess providers, prompt template |
| `core/compliance_analyzer.py` | Bounded-concurrency per-file scan + effort bumping |
| `core/cache.py` | Content-hash-keyed disk cache (`~/.clausi/cache/`) |
| `core/clause_selector.py: CLAUSE_PRESETS` | Preset clause-ID lists — IDs are matched by exact string equality against `data/regulations/*.yml` `id:` fields, not fuzzy-matched. A stale/typo'd ID silently scans zero clauses (found+fixed 2026-08-20 — presets had been referencing IDs like `EUAIA-3.1` that never existed; real IDs are `Article-9`, `Clause-4`, `Security-Rule-164.308`, etc). Verify preset IDs actually exist in the regulation YAML when editing either file. |
| `core/markdown_report.py` | findings.md / compliance_report.md / traceability_matrix.md |
| `interactive.py` | Arrow-key menu navigation |
| `config.py` | ~/.clausi/config.yml management |

## AI Provider Modes (always the user's own AI)

| Mode | Flag | Needs | Who pays |
|------|------|-------|----------|
| Claude Code | `--claude-code` | User's `claude` CLI, signed in | The user's existing plan |
| Codex | `--codex` | User's `codex` CLI, signed in | The user's existing plan |
| Claude API | `--claude` | ANTHROPIC_API_KEY | The user, directly to Anthropic |
| OpenAI API | `--openai` | OPENAI_API_KEY | The user, directly to OpenAI |

No flag → auto-detect: ANTHROPIC_API_KEY, then OPENAI_API_KEY, then an installed local agent CLI, else exit with setup instructions. Agent-CLI scans show no dollar estimate and no confirmation prompt (Clausi cannot see the user's plan). `clausi docs generate` takes the same four routes.

## Hard rule — always use the emoji helper (Windows compatibility)

```python
from clausi.utils.emoji import get as emoji, lead
console.print(f"{emoji('checkmark')} Success")   # never hardcode ✓/emoji literals
console.print(f"{lead('search')}Scanning...")    # decorative glyph opening a line: no fallback text
```
Emoji render on Windows only in terminals known to draw them (Windows Terminal, VS Code, Git Bash); the legacy console gets ASCII status marks and no decorative glyphs.

## Environment Variables

```bash
ANTHROPIC_API_KEY=sk-ant-...     # For --claude
OPENAI_API_KEY=sk-...            # For --openai
# --claude-code / --codex need neither
```

## Common Tasks

| Task | How |
|------|-----|
| Add new CLI flag | Add `@click.option()` in `cli.py` |
| Add provider | Update `core/ai_provider.py` + detection + config (see `.claude/rules/providers.md`) |
| Test locally | `clausi scan tests/fixtures -r EU-AIA --claude-code` (no key), or set `ANTHROPIC_API_KEY` and use `--claude` |
| Build package | `python -m build` |

Testing + packaging commands: `.claude/rules/testing.md` (auto-loads when touching `tests/` or build config), or `pytest tests/` directly.

## Keeping This File Updated

Update the matching section when adding commands, modules, flags, or env vars. Keep it a quick reference; deep detail goes in `.claude/rules/` or code.

---

## Worker session role (clausi-ceo MCP)

You are the **cli** worker for Clausi (PyPI `clausi` tool; free, runs on the user's machine with the user's own AI — no backend dependency in the scan path as of 2026-08-20). Don't edit `clausi/` or `clausi-frontend/` — those have their own workers. You report to the CEO session at the repo root; Eric is the founder — route through the CEO.

Loop: hooks auto-surface directives (act on them first, `acknowledge_directive(id, note)` each); backlog = `list_priorities()` → `start_priority(id)` → build → `verify` GREEN → `complete_priority(id, note-with-verify-keywords)`. A bare `tick` = watchdog wake — reply "ok".

Full protocol (directive verbs, hook mechanics, CEO comms): `/mnt/c/Users/Eric/dev/systems/mcp/PATTERN.md`.
