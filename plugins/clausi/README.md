# Clausi plugin

Check potential gaps under the EU AI Act, GDPR, HIPAA, ISO/IEC 42001 or SOC 2. You run the free Clausi CLI. Claude Code or Codex helps you check the evidence, identify false alarms and fix the findings you choose.

## Try it

- “Give me the preview and scan commands for GDPR in this project.”
- “Set up an EU AI Act scan of src, excluding src/fixtures.”
- “Review my Clausi findings against the code. Which ones need a person?”

## Install

Use Python 3.10 or newer. Scans need Clausi 1.0.6 or newer. Choose one installer in your terminal.

```bash
uv tool install "clausi>=1.0.6"
```

```bash
pipx install "clausi>=1.0.6"
```

Then add the plugin to Claude Code or Codex.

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

## What runs

The plugin contains two written skills. It bundles no executable code, installers, hooks, MCP servers or telemetry. It instructs the assistant to leave commands and tests to you. Your host enforces tool permissions. For example, start Codex with `codex --disable shell_tool` and disable any other tools that can execute code. Without native file access, share only redacted excerpts.

**Why upgrade.** Before 1.0.6, local agents can run project hooks and open excluded files. Subfolder rules can miss files, links can point outside the project and `--openai --dry-run` checks your key with the configured OpenAI endpoint.

**Preview first.** Run the suggested `--dry-run` command yourself. It sends no source and writes no reports. Check for secrets, personal data, unintended files and unmatched rules. Clausi uses `.clausiignore` and `--ignore`. It does not use `.gitignore`. When scanning `src`, exclude `src/fixtures/` with `--ignore "fixtures/"`. Repeat the preview after changes. Run the separate scan command only when the list looks right.

During the scan, Clausi starts each agent in a fresh temporary directory with restricted tools. Read-only mode alone still allows reads by absolute path. Ignore rules filter the scan input. They cannot restrict the host, its integrations or a later review. For untrusted projects use a separate environment containing only the files you want reviewed.

## Data and billing

- **Scan.** For uncached analysis the CLI sends the relative path, regulation clauses and the first 60,000 source characters per file by default to your configured AI. You can change `scan.max_file_chars` in `~/.clausi/config.yml`. Each regulation and pass adds work. Cache hits and retries affect call counts.
- **Provider.** Direct API mode uses Anthropic or OpenAI. Claude Code and Codex use their configured provider and credentials. Claude Code can bill an existing `ANTHROPIC_API_KEY` automatically. Check your settings before you scan.
- **Review.** Your current assistant processes the report and relevant code, which may contain source snippets and personal information. Its provider can differ from the scan provider. Provider use and retention depend on your agreement and settings. See [Anthropic](https://www.anthropic.com/legal/privacy) and [OpenAI](https://openai.com/policies/privacy-policy/).
- **Local files.** By default, the CLI saves reports in `<scan-root>/clausi/reports/`, workflow status in `<scan-root>/.clausi/remediation.yml`, and settings and cached results under `~/.clausi/`. Reports and status persist until you remove or replace them. Cache entries expire after 30 days by default. Review files before sharing or committing them.
- **Edits.** The assistant changes only selected findings and can update the local remediation register on request. Clausi receives no scan or review data. No Clausi account is required. See the [privacy policy](https://clausi.ai/privacy) and [terms](https://clausi.ai/terms). Intended for adults 18 and older.

## Troubleshooting

If the command is missing, reopen your terminal and check `clausi --version`. If a report is missing, check the scan output for errors and the actual output folder. Multiple regulations have separate subfolders. Share only redacted errors. [Contact support](https://clausi.ai/contact) privately for security concerns.

Results vary. A person should review the evidence and any gaps in coverage. Findings are not legal advice, an audit, a certification or proof of compliance.
