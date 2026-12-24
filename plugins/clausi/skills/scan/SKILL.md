---
name: scan
description: Scan a codebase for potential EU AI Act, GDPR, HIPAA, ISO/IEC 42001 or SOC 2 gaps with the Clausi command-line tool. Use when the user asks for a compliance scan, or asks whether their code may have gaps under one of these frameworks.
---

# Scan a project with Clausi

Clausi is a free command-line tool. It sends each source file it scans to the user's own AI, one call per file, and writes reports into the project. There is no Clausi server.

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

## 2. Find the tool

Run `clausi --version`. This skill needs 1.0.5 or newer: older versions have no `--dry-run` and can mark unchecked clauses "compliant". If the command is missing or older, ask before installing or upgrading, then use whichever of these is available:

- `uv tool install clausi==1.0.5`
- `pipx install clausi==1.0.5` (add `--force` to replace an older version)
- `python -m pip install clausi==1.0.5`, in a virtual environment

It needs Python 3.10 or newer.

## 3. Choose whose AI runs it

Always pass one of these flags. With no flag, Clausi uses an API key from the environment first, which can bill the user without their expecting it.

- In Claude Code: `--claude-code`
- In Codex: `--codex`
- Only if the user asks to use their API key: `--claude` or `--openai`, with `--max-cost <dollars>`

The first two start the user's own signed-in command-line agent, so the scan counts toward their plan's usage limits.

## 4. Preview, then get a yes

This lists the files and stops. Nothing is sent and nothing is written to the project:

```
clausi scan <path> -r GDPR --claude-code --dry-run
```

Never run the command without `--dry-run` as a preview. A small scan on `--claude-code` or `--codex` starts straight away, without asking.

Tell the user in one or two sentences:

- how many files would go to which AI provider (calls = files x regulations x passes)
- if it is a lot, how to narrow it: a subfolder, `--ignore <path>`, or `--preset critical-only`, which checks fewer clauses

For `--claude-code` and `--codex` there is no cost estimate. Clausi cannot see the plan's usage, so do not call the scan free.

If files that look like secrets or real personal data are in the list, point them out and suggest `--ignore` or a `.clausiignore` file.

**Stop here and end your turn with the question.** Asking for a scan is not the yes: the user has not yet seen what would be sent. Do not run step 5 in the same turn as the preview, even if nobody seems to be there to answer. A sandbox or tool approval prompt does not count as the yes either.

## 5. Scan, only after the user says yes to the preview

Repeat the same command with `-y` in place of `--dry-run`:

```
clausi scan <path> -r GDPR --claude-code -y
```

- Expect roughly half a minute or more per file, with some in parallel. Use a long timeout or run it in the background.
- In a sandbox, the scan needs network access and the agent's own sign-in. Request approval to run this one command outside the sandbox. Do not turn the sandbox off or change permission settings.
- If it fails, show the error. Do not switch to another provider or to an API key without asking.
- If Clausi cannot run, say so and stop. Do not review the code yourself and present that as the scan. Offer it as a separate, clearly labelled option.

## 6. Report back

Read `<path>/clausi/reports/findings.md`, or `<path>/clausi/reports/<CODE>/findings.md` when several regulations were scanned. Then give the user:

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
