# Clausi plugin

Scan your code for potential gaps under the EU AI Act, GDPR, HIPAA, ISO/IEC 42001 or SOC 2. Claude Code or Codex gives you the exact Clausi command, you run it, and then it helps you work through the report.

Try:

- "Help me scan this project for potential GDPR gaps"
- "Set up an EU AI Act scan of the src folder"
- "Go through the Clausi findings and help me fix them"

## Install

First install the Clausi command-line tool, version 1.0.5 or newer. It needs Python 3.10 or newer. Use one of these:

```bash
uv tool install clausi==1.0.5
pipx install clausi==1.0.5
```

Then add the plugin. Claude Code:

```bash
claude plugin marketplace add earosenfeld/clausi-cli
claude plugin install clausi@clausi
```

Codex:

```bash
codex plugin marketplace add earosenfeld/clausi-cli
codex plugin add clausi@clausi
```

The plugin works on your own machine, in a command-line or desktop coding session. It does not work in a web chat, which cannot reach your files.

## What the plugin does, and what Clausi does

**The plugin runs no code.** It is two sets of written instructions. It has no MCP servers, hooks, background processes or telemetry, and it never installs or upgrades anything. It gives you a command, then reads the report files in your project. It edits your code only for the findings you pick.

**Clausi** is the free, open-source [command-line tool](https://pypi.org/project/clausi/) that you install and run yourself. When you run a scan, it:

- **Sends** the contents of each scanned file, up to 60,000 characters per file, to your own AI provider. That is Anthropic through your signed-in Claude Code, or OpenAI through your signed-in Codex, and it counts toward your plan's usage. An API key is used only if you choose that option. Add `--dry-run` to see the file list first. Files listed in `.clausiignore` are left out.
- **Writes** reports to `clausi/reports/` and finding status to `.clausi/` in your project, and keeps a result cache and settings in `~/.clausi/`. The reports quote your source code.

You do not need a Clausi account, and your code, results and reports are never sent to Clausi. See the [privacy policy](https://clausi.ai/privacy).

## Limits

A scan is an automated first pass. Findings can be wrong, results vary between runs, and a scan with no findings does not prove compliance. A person should review every finding. This is not legal advice, an audit or a certification.

Questions: [clausi.ai/contact](https://clausi.ai/contact)
