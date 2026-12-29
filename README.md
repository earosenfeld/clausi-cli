# Clausi CLI

Clausi flags potential gaps in source code under the EU AI Act, GDPR, ISO/IEC 42001, HIPAA and SOC 2. Each finding gives a reviewer a location and a suggested fix. Results can vary and miss context. They cannot establish compliance, replace legal advice or certify a system.

Free CLI · Python 3.10+ · MIT · [Claude Code and Codex plugin](#plugin)

## Where your code goes

Discovery, caching and report generation run locally. For uncached analysis your AI provider receives each selected path, the regulation clauses and the first 60,000 source characters per file by default. Change the limit with `scan.max_file_chars` in `~/.clausi/config.yml`. Clausi servers receive no scan data. Your provider's terms, billing and retention settings apply.

The optional plugin gives you commands to run yourself. During review your assistant can process reports and relevant code using a different provider. Reports, source and notes can include personal data. Check the [privacy policy](https://clausi.ai/privacy) before sharing.

**Use 1.0.6 or newer.** Earlier versions can miss exclusions, follow links, load project hooks when using local agents and spend past `--max-cost`. Their OpenAI preview also contacts the API to check the key. Update with `pip install -U clausi`.

---

## Table of Contents

1. [Installation](#installation)
2. [Quick Start](#quick-start)
3. [Interactive Mode](#interactive-mode)
4. [Direct Commands](#direct-commands)
5. [AI Providers](#ai-providers)
6. [Regulation Packs](#regulation-packs)
7. [Local Caching](#local-caching)
8. [Configuration](#configuration)
9. [Custom Regulations](#custom-regulations)
10. [CLI Reference](#cli-reference)
11. [GitHub Actions](#github-actions)
12. [Plugin](#plugin)
13. [License](#license)

---

## Installation

```bash
pip install clausi
```

Verify installation:
```bash
clausi --version
```

---

## Quick Start

Choose a provider explicitly. For example, preview the EU AI Act scan with Claude Code or substitute `--codex`.

```bash
clausi scan . -r EU-AIA --claude-code --dry-run
```

Check the exact file list, [exclusions](#file-ignoring) and billing settings before sending code. Claude Code can charge an inherited `ANTHROPIC_API_KEY`. When the scope looks right, run the scan in your terminal.

```bash
clausi scan . -r EU-AIA --claude-code
```

For direct API billing, choose `--claude` or `--openai` with your own credentials. Add a second `-r` to check another regulation.

Or run `clausi` with no arguments for a guided interactive wizard.

---

## Interactive Mode

Run `clausi` with no arguments to launch the interactive TUI:

```
$ clausi

Clausi - Check code for potential compliance gaps

What would you like to do?
→ 1. Scan a project for compliance
  2. Generate documentation
  3. Open the latest report
  4. View configuration
  5. List available AI models
  6. Run setup wizard
  7. Show help
  8. Exit Clausi
```

**Scan Wizard Steps:**

1. **Select project location** - current directory, file explorer, or manual path
2. **Choose which AI runs it** - Claude Code or Codex with configured credentials, or Claude / OpenAI with your API key
3. **Select model** (API-key routes only) - e.g. claude-opus-5, gpt-6.1-sol
4. **Choose regulations** - one, several, or a custom regulation
5. **Select preset** (optional) - all clauses, critical-only, or high-priority

After configuration, the wizard shows the equivalent CLI command and runs the scan.

`clausi docs generate` (AI-powered docs generation) runs the same way, on your
own AI - see [Direct Commands](#direct-commands).

---

## Direct Commands

### Basic Scan

```bash
# Scan current directory
clausi scan .

# Scan specific path
clausi scan /path/to/project

# Scan with specific regulation
clausi scan . -r EU-AIA

# Multiple regulations
clausi scan . -r EU-AIA -r GDPR -r HIPAA
```

### Clause Scoping

Reduce scan time and cost by focusing on specific clauses. A narrowed scan is a
triage pass, not an audit: clauses outside the scope are never assessed, and a
violation of one of them is reported against whichever in-scope clause fits best,
or not at all. Every report states its own clause scope.

```bash
# Only critical clauses (roughly 60-85% fewer clauses scanned, regulation-dependent)
clausi scan . --preset critical-only

# Only high-priority clauses
clausi scan . --preset high-priority

# Include specific clauses
clausi scan . -r EU-AIA --include Article-9 --include Article-13

# Exclude specific clauses
clausi scan . -r EU-AIA --exclude Article-10
```

Clause IDs are matched exactly against the `id:` fields in the regulation
pack, so use the real article/clause identifiers - `Article-9` for the EU AI
Act, `Clause-4` for ISO 42001, `Security-Rule-164.308` for HIPAA. To browse
the IDs in a pack, use the interactive picker:

```bash
clausi scan . -r EU-AIA --select-clauses
```

### Output Options

```bash
# Open findings.md in your editor when the scan finishes (off by default)
clausi scan . --open-findings

# Force it off, overriding ui.auto_open_findings in your config
clausi scan . --no-open-findings

# Show summary in terminal
clausi scan . --show-markdown

# Show cache hit/miss statistics
clausi scan . --show-cache-stats

# Skip the local cache for this run
clausi scan . --no-cache
```

Reports default to `<scan-root>/clausi/reports/`, with one subfolder per regulation when scanning several. Review reports before sharing or committing them. Reports and workflow files stay on disk until replaced or deleted.

- `scan_manifest.json` - analyzed paths, exclusions, failures, truncation and unassessed clauses

- `report.pdf` - a stakeholder-ready decision brief, action plan, detailed
  evidence cards, and clause traceability matrix
- `findings.md` - findings at the selected severity levels
- `compliance_report.md` - a summary of findings and coverage limits
- `traceability_matrix.md` - clause-to-finding coverage
- `remediation_register.csv` - an operational owner, due-date, status, ticket,
  risk, and closure-evidence register for Excel, Sheets, or a GRC import
- `findings.sarif` - the findings in SARIF 2.1.0, for GitHub code scanning or
  any SARIF viewer, so each one shows on the lines it cites

Edit workflow fields in `remediation_register.csv`, keeping the Finding ID intact. Clausi also keeps `scan_snapshot.json` beside the reports and `.clausi/remediation.yml` under the scan root. On rescan it imports changed register fields. If both files change the same field, the CSV wins. Older snapshots use modification times for fields without a baseline. Back up concurrent edits before upgrading.

A missing finding may reflect a change in scope, coverage or model output. Check the evidence before closing it. Use `--passes 3` to measure recurrence.

### Documentation Generation

```bash
# Generate index.md, architecture.md, components.md, security.md locally
clausi docs generate

# Use the credentials configured in a local agent CLI
clausi docs generate --claude-code
clausi docs generate --codex

# Or force an API-key provider
clausi docs generate --claude
clausi docs generate --openai gpt-6.1-sol

# Output elsewhere / scope files
clausi docs generate -o ./docs --exclude "tests/*"
```

Documentation generation uses the same provider selection and respects `.clausiignore`. It can include project structure, README content and source excerpts in prompts.

### Other Commands

```bash
# View/edit configuration
clausi config show
clausi config edit

# Setup wizard (saves your API key locally)
clausi setup

# List available AI models
clausi models list

# Local cache management
clausi cache stats
clausi cache clear
```

---

## AI Providers

| Route | Flag | Billing |
|-------|------|---------|
| Installed agent | `--claude-code`, `--codex` | Your agent's configured credentials and provider |
| Direct API | `--claude`, `--openai` | Your Anthropic or OpenAI account |

### Local agent CLIs

Install and sign in to a recent `claude` or `codex` on your PATH. Clausi passes the prompt on stdin in a fresh temporary directory for each call. It disables Claude's built-in tools and limits MCP configuration. It requests read-only Codex with the shell, hooks, subagents and web search disabled. These controls do not provide complete isolation. Configured integrations may have additional access, and read-only permissions alone allow reads by absolute path. For untrusted projects, use an isolated environment with only approved files.

Clausi cannot measure agent charges. Claude Code may bill an inherited `ANTHROPIC_API_KEY`. Scans request confirmation for this key or more than 40 planned agent analyses. Each file, regulation and pass adds work. Cache hits can reduce calls and retries can add calls.

### Claude (Anthropic)

```bash
export ANTHROPIC_API_KEY=sk-ant-your-key-here
clausi scan . --claude

# Or specify a model
clausi scan . --claude claude-sonnet-5
```

### OpenAI

```bash
export OPENAI_API_KEY=sk-your-key-here
clausi scan . --openai

# Or specify a model
clausi scan . --openai gpt-6.1-sol
```

### Auto-detection

Without a flag, Clausi tries an available agent saved by `clausi setup`, then an Anthropic key, an OpenAI key, Claude Code and finally Codex. For each key, the environment takes precedence over the local configuration. Specify a provider to avoid surprises.

---

## Regulation Packs

Clausi ships five built-in regulation packs, bundled as local YAML - no
network fetch, no version drift between what you scan against and what's
on disk:

| Regulation | Code | Effective date |
|------------|------|-----------------|
| EU AI Act | `EU-AIA` | 2024-08-01 |
| GDPR | `GDPR` | 2018-05-25 |
| ISO/IEC 42001:2023 | `ISO-42001` | 2023-12-18 |
| HIPAA | `HIPAA` | 2013-03-26 |
| SOC 2 | `SOC2` | 2022-01-01 |

Each pack is versioned (`version:` + `effective_date:` in the YAML) so a
scan report can always say exactly which revision of a regulation it was
checked against. `clausi scan` prints the pack version alongside each
regulation name. As frameworks are amended, packs get dated updates rather
than silent edits.

---

## Local Caching

Clausi caches scan results on disk at `~/.clausi/cache/`, keyed by file
content hash + regulation + clause scope + provider + model. Re-running a
scan can reuse results. Entries expire after 30 days by default and can remain on disk until cleanup.

```bash
clausi cache stats     # show cache directory + entry count
clausi cache clear     # wipe the cache (forces a full re-scan)
clausi scan . --no-cache   # bypass the cache for one run
```

---

## Configuration

Configuration file location:
```
Windows:     %USERPROFILE%\.clausi\config.yml
macOS/Linux: ~/.clausi/config.yml
```

Example configuration:
```yaml
ai:
  provider: claude
  model: claude-opus-5

api_keys:
  anthropic: "sk-ant-..."         # For --claude mode
  openai: "sk-..."                # For --openai mode

report:
  output_dir: clausi/reports
  company_name: ""

cache:
  enabled: true
  ttl_days: 30

ui:
  show_markdown: true             # Show summary after scan
  auto_open_findings: true        # Auto-open findings.md
```

### Config Commands

```bash
clausi config show    # Display current config
clausi config edit    # Open in editor
clausi config path    # Print config file location
```

---

## Custom Regulations

Create your own compliance regulations with custom clauses.

### Locations

- **Global:** `~/.clausi/custom_regulations/*.yml`
- **Project-specific:** `.clausi/regulations/*.yml`

### Example

Create `~/.clausi/custom_regulations/company-security.yml`:

```yaml
name: "Company Security Policy"
description: "Internal security requirements"

clauses:
  - id: "SEC-001"
    title: "Authentication Requirements"
    description: "All systems must implement proper authentication"
    requirements:
      - "Implement multi-factor authentication"
      - "Support TOTP or hardware security keys"

  - id: "SEC-002"
    title: "Data Encryption"
    description: "Sensitive data must be encrypted"
    requirements:
      - "Encrypt data at rest using AES-256"
      - "Use TLS 1.3 for data in transit"
```

### Usage

```bash
# Use custom regulation
clausi scan . -r COMPANY-SECURITY

# Combine with built-in regulations
clausi scan . -r EU-AIA -r COMPANY-SECURITY
```

---

## CLI Reference

### Global Options

```
clausi --version    Show version
clausi --help       Show help
```

### Commands

| Command | Description |
|---------|-------------|
| `clausi` | Launch interactive mode |
| `clausi scan PATH` | Run a compliance scan on your own AI |
| `clausi docs generate PATH` | Generate documentation on your own AI |
| `clausi setup` | Choose which of your AIs runs scans; save defaults |
| `clausi config show` | Display configuration |
| `clausi config edit` | Edit configuration |
| `clausi models list` | List available AI models |
| `clausi cache stats` | Show local cache info |
| `clausi cache clear` | Clear local cache |

### Exit Codes

| Code | Meaning |
|------|---------|
| `0` | The scan completed |
| `1` | It completed and `--fail-on` found a finding at or above the threshold |
| `2` | It did not run or did not complete: bad arguments, no usable AI, over `--max-cost`, or any file failed. Any reports written are partial |

### Scan Options

| Option | Description |
|--------|-------------|
| `-r, --regulation TEXT` | Regulation to scan against (can repeat) |
| `--claude [MODEL]` | Use Claude with your Anthropic API key |
| `--openai [MODEL]` | Use OpenAI with your API key |
| `--claude-code` | Use your local Claude Code CLI with its configured credentials |
| `--codex` | Use your local Codex CLI with its configured credentials |
| `--preset TEXT` | Use preset: `critical-only`, `high-priority` |
| `--include TEXT` | Include specific clauses (can repeat) |
| `--exclude TEXT` | Exclude specific clauses (can repeat) |
| `--open-findings` / `--no-open-findings` | Open findings.md in your editor after the scan (default: off) |
| `--show-markdown` | Display summary in terminal |
| `--show-cache-stats` | Show cache hit/miss statistics |
| `--no-cache` | Disable the local cache for this run |
| `--skip-confirmation, -y` | Skip API charge and agent confirmations |
| `--max-cost FLOAT` | Direct API only. Spending limit in dollars. An analysis starts only if the most it could cost still fits (up to about $0.70 with the default Claude model), so set the limit above the estimate. Uses Clausi's price list; your provider's bill can differ |
| `--passes N` | Analyze each file N times (1-5) and report how often each finding recurs. One pass is a sample: model output varies run to run. A single pass already in the local cache counts as the first of N, so `--passes 3` after a default scan pays for two more |
| `--min-severity LEVEL` | Only report findings at or above this severity. `--fail-on` still counts hidden ones |
| `--changed-since GIT_REF` | Scan only files changed since this ref's merge base (plus uncommitted and untracked files). For pull requests; findings in other files carry forward and are not counted as fixed |
| `--fail-on LEVEL` | Exit 1 when any finding is at or above this severity (`low`, `medium`, `high`, `critical`). Reports are still written. For CI gates |
| `--show-details` | Show per-file token and cost estimates |
| `--dry-run` | List the files and scope, then stop. Nothing is sent to the AI and no reports are written |
| `--select-clauses` | Pick clauses interactively before scanning |
| `--ignore PATTERN` | Ignore files/dirs (can repeat) |
| `-o, --output PATH` | Output directory |
| `-v, --verbose` | Verbose output |

---

## GitHub Actions

Run Clausi in CI with the bundled action. It installs `clausi` from PyPI, scans
with your own API key (from a repository secret), and uploads the reports as a
workflow artifact. Your code goes to the AI provider you choose; Clausi has no
server in the path.

```yaml
name: Compliance scan

on:
  pull_request:

jobs:
  clausi:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0                        # so changed-since can see the base branch

      - uses: earosenfeld/clausi-cli@master
        id: clausi
        with:
          regulations: EU-AIA,GDPR
          provider: claude                      # or openai, with openai-api-key
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          max-cost: '2.00'                      # API budget per run
          fail-on: high                         # fail the job on high or critical findings
          changed-since: origin/${{ github.base_ref }}   # scan only the files this PR changed

      # Optional: show findings on the PR's code (needs `permissions: security-events: write`)
      - uses: github/codeql-action/upload-sarif@v3
        if: always()
        with:
          sarif_file: ${{ steps.clausi.outputs.report-dir }}
```

Inputs: `path`, `regulations`, `provider`, `model`, `anthropic-api-key`,
`openai-api-key`, `max-cost`, `min-severity`, `fail-on`, `passes`, `ignore`,
`changed-since`, `version` (pin a clausi release) and `artifact-name`. The step fails with exit 2
if the scan could not run, hit `max-cost` or could not analyze every file, and with exit 1 when `fail-on`
trips. Findings are an automated first pass for a person to review, so start
without `fail-on` and add it once the results suit your codebase.

Or call the CLI directly in any CI:

```bash
pip install clausi
clausi scan . -r EU-AIA --claude --skip-confirmation --max-cost 2.00 --fail-on high
```

---

## Environment Variables

| Variable | Description |
|----------|-------------|
| `ANTHROPIC_API_KEY` | Anthropic API key for `--claude` mode |
| `OPENAI_API_KEY` | OpenAI API key for `--openai` mode |

See [provider selection](#auto-detection).

---

## File Ignoring

**What a scan reads:** source in Python, JavaScript/TypeScript (including
`.jsx`/`.tsx`, Vue and Svelte), Java, Kotlin, Scala, C#, C/C++, Go, Rust,
Swift, Objective-C, Dart, Ruby and PHP, plus Terraform (`.tf`) and SQL.
Other files are listed in the report as not examined. Dependency, build and
cache folders (`node_modules`, `venv`, `dist`, ...) are skipped.

Clausi **does not read `.gitignore`**. Use UTF-8 `.clausiignore` files. Patterns follow gitignore syntax and are relative to the directory containing each file. Parent and nested exclusions both apply. A child cannot reopen a parent exclusion. Inherited exclusions also match scan-relative paths for compatibility. Links and junctions are skipped.

```text
/src/secret.py
tests/
*_test.py
```

Use one `--ignore` per additional exclusion. When scanning `src`, both `secret.py` and `src/secret.py` work. Windows separators and UTF-8 byte order marks are supported. Check warnings for rules that match no candidate files.

```bash
clausi scan src -r GDPR --codex --ignore "secret.py" --ignore "fixtures/" --dry-run
```

---

## Plugin

The optional plugin for Claude Code and Codex gives you the preview and scan commands to run yourself, then helps you check the findings against your code. It is two written skills with no executable code. See [what it does and what it shares](plugins/clausi/README.md).

Install the CLI first, then add the plugin from this repository.

**Claude Code**

```bash
claude plugin marketplace add earosenfeld/clausi-cli
claude plugin install clausi@clausi
```

**Codex**

```bash
codex plugin marketplace add earosenfeld/clausi-cli
codex plugin add clausi@clausi
```

Claude Code applies the skills' rule against running commands. Codex does not, so start it with `codex --disable shell_tool` and turn off any other tool that can execute code if you want the same limit.

---

## Support

- **GitHub:** https://github.com/earosenfeld/clausi-cli

---

## License

MIT License - © Clausi 2026
