---
name: scan
description: Set up a Clausi scan of a codebase for potential EU AI Act, GDPR, HIPAA, ISO/IEC 42001 or SOC 2 gaps, by giving the user the exact command to run, then explain the results. Use when the user asks for a compliance scan, or asks whether their code may have gaps under one of these frameworks.
---

# Set up a Clausi scan

Clausi is a free command-line tool. It sends each source file it scans to the user's own AI, one call per file, and writes reports into the project. Nothing is sent to Clausi.

**The user runs every command. You do not.** This plugin does not execute code. Do not run `clausi`, its installer or a version check with any tool, and do not start it from a script or a subagent. Work out the right commands, show them, and read the reports afterwards.

## 1. Settle the scope

Work out which regulation and which folder. If the user did not name a regulation, ask, and suggest the ones that fit what the code does.

| Regulation | Code |
|---|---|
| EU AI Act | `EU-AIA` |
| GDPR | `GDPR` |
| HIPAA | `HIPAA` |
| ISO/IEC 42001 | `ISO-42001` |
| SOC 2 | `SOC2` |

A project can define its own in `.clausi/regulations/*.yml`. Nothing else is built in, so say so if they ask for PCI, ISO 27001 or another framework.

## 2. Choose whose AI runs it

Always include one of these flags. With no flag, Clausi uses an API key from the environment first, which can bill the user without their expecting it.

- In Claude Code: `--claude-code`
- In Codex: `--codex`
- Only if the user asks to use their API key: `--claude` or `--openai`, with `--max-cost <dollars>`

The first two start the user's own signed-in command-line agent, so the scan counts toward their plan's usage limits.

## 3. Give the user the commands

Show both commands with the real path, regulation and flag filled in, ready to paste into a terminal in the project folder. Quote a path that contains spaces. Put them in two separate code blocks, never one, so that pasting the preview cannot also start the scan.

Preview. This lists the files, sends nothing and writes nothing to the project:

```
clausi scan <path> -r GDPR --claude-code --dry-run
```

Scan:

```
clausi scan <path> -r GDPR --claude-code -y
```

Tell the user, briefly:

- The scan sends the contents of each listed file to their AI provider, so look at the preview first.
- To leave files out, add `--ignore <path>` or a `.clausiignore` file. If you can see files that look like secrets or real personal data in that folder, name them and add them to the command.
- For a big project, scan a subfolder or add `--preset critical-only`, which checks fewer clauses.
- Expect roughly half a minute or more per file, with some in parallel. There is no cost estimate for `--claude-code` and `--codex`, so do not call the scan free.
- They need Clausi 1.0.5 or newer (`clausi --version`). The install step is in this plugin's README: https://github.com/earosenfeld/clausi-cli/tree/master/plugins/clausi#install

Then end your turn and ask them to say when the scan is done, or to paste any error. Do not review the code yourself and present that as the scan. Offer it as a separate, clearly labelled option.

## 4. Report back

When the user says it is done, read `<path>/clausi/reports/findings.md`, or `<path>/clausi/reports/<CODE>/findings.md` when several regulations were scanned. If there is no report, or its date is older than this request, say so and ask what the command printed. Then give the user:

1. The number of findings by severity, and the few that matter most, each with its file and lines.
2. What was not covered, from "Coverage and Limits": skipped file types, failed files and clauses not assessed. Clausi 1.0.5 reads the common programming languages, React, Vue and Svelte components, Terraform and SQL. It skips other config files and documents.
3. Where the reports are. `report.pdf` is the one to share.

Then offer to go through the findings with the `review-findings` skill.

The reports quote source code. If the project uses git, mention that `clausi/reports/` can be ignored, and let the user decide.

## Wording

- Say a finding "flags a potential gap under Article 32". Do not say the code violates the law.
- In `traceability_matrix.md` and the clause table in `report.pdf`, "Not assessed" means the clause was not checked and "Insufficient evidence" means the code could not settle it. Neither is a pass. After a scan with `--min-severity`, "No gap detected" can hide findings below that level, so say so.
- No findings does not mean compliant. Say that nothing was flagged in the files and clauses that were checked.
- Results vary between runs. `--passes 3` shows how often each finding recurs and uses three times as many calls.
- This is a first pass for a person to review, not legal advice, an audit or a certification.
