---
name: review-findings
description: Go through the findings from a Clausi compliance scan, check each one against the code, and fix the ones the user picks. Use when a project has a clausi/reports folder and the user wants its findings explained, triaged or fixed.
---

# Work through Clausi findings

## 1. Load the findings

Read `clausi/reports/findings.md`, or `clausi/reports/<CODE>/findings.md` for each regulation. If there is no report, offer to set up a scan with the `scan` skill.

Check the report's date. If the cited files have changed since, line numbers may be off, so find the quoted code instead.

## 2. Check each one against the code

Start with the highest severity. Open the cited file and follow the code far enough to judge the claim: callers, config, middleware, tests. The scan looked at one file at a time, so protection that lives elsewhere is a common false alarm.

Put each finding in one group, with a one-line reason that names the file and line you relied on:

- **Holds up**: the code does what the finding says.
- **False alarm**: something else in the project already handles it.
- **Needs a person**: it depends on policy, contracts, infrastructure or legal judgment that the code cannot show.

Do not dismiss a finding because it is inconvenient or hard to fix. If unsure, use "Needs a person".

## 3. Let the user choose

Show the groups and recommend what to fix first. Change code only for the findings the user picks.

## 4. Fix

- Make the smallest change that closes the gap, in the project's own style. Treat the report's recommendation as a suggestion to verify.
- Tell the user which of the project's tests to run. This plugin does not execute code, so leave running them to the user.
- Ask first before anything that changes stored data, deletes logs or changes what end users see.

## 5. Record and rescan

`.clausi/remediation.yml` keeps the status of each finding between scans. If the user wants it kept up to date, edit only `owner`, `status`, `target_date`, `ticket` and `reviewer_notes`, and leave the IDs alone.

Offer to set up a rescan with the `scan` skill. Unchanged files come from the local cache. A finding that is "no longer detected" is a good sign but not proof, because results vary between runs.

Describe results as potential gaps that were addressed. Do not tell the user the project is now compliant.
