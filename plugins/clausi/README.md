# Clausi plugin

Ask Claude Code or Codex to check your code for potential gaps under the EU AI Act, GDPR, HIPAA, ISO/IEC 42001 or SOC 2, then work through what it finds.

Try:

- "Scan this project for potential GDPR gaps"
- "Check the src folder against the EU AI Act"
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

The plugin works on your own machine, in a command-line or desktop coding session. It does not work in a web chat, which cannot reach your files or your signed-in agent.

## What it runs, sends and writes

- **Runs** the free, open-source [Clausi command-line tool](https://pypi.org/project/clausi/). You install it yourself; the plugin never installs or upgrades anything. The plugin has no MCP servers: its scan skill asks your coding agent to run the `clausi` command on your computer.
- **Sends** the contents of each scanned file, up to 60,000 characters per file, to your own AI provider. By default that is Anthropic through your signed-in Claude Code, or OpenAI through your signed-in Codex, and it counts toward your plan's usage. An API key is used only if you ask for it. You see the file count and agree before a scan starts. Files listed in `.clausiignore` are left out.
- **Writes** reports to `clausi/reports/` and finding status to `.clausi/` in your project, and keeps a result cache and settings in `~/.clausi/`. The reports quote your source code.

You do not need a Clausi account, and your code, results and reports are never sent to Clausi. The plugin has no hooks, background processes or telemetry. See the [privacy policy](https://clausi.ai/privacy).

## Limits

A scan is an automated first pass. Findings can be wrong, results vary between runs, and a scan with no findings does not prove compliance. A person should review every finding. This is not legal advice, an audit or a certification.

Questions: [clausi.ai/contact](https://clausi.ai/contact)
