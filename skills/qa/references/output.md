# Evidence and output contract

Use a private unique directory under `${XDG_DATA_HOME:-$HOME/.local/share}/DevFlow/qa` on Linux, `~/Library/Application Support/DevFlow/qa` on macOS or `%LOCALAPPDATA%\DevFlow\qa` on Windows. Use an exclusive directory creator such as mktemp with umask 077 on Unix. Keep evidence offline. Never attach automatic dumps.

For a static defect capture the affected area and describe its location. For interaction failures aim for video from before the trigger, ordered steps, the failure screen and the fresh attempt result. Trace only in known-safe synthetic environments. Even after login it can contain headers, request data and DOM. Skip unsafe capture. If video or trace is unavailable document why and use step screenshots with verifiable before/after observations. If proof remains insufficient keep the candidate UNVERIFIED.

## Files

Write UTF-8 JSON objects with `schema_version` "1.0" and the same unique `run_id`. Use empty arrays for absent lists and null for unavailable metadata. Sanitize every value including URLs (omit credentials, query, fragment and identifying path segments). For a blocked preflight keep the same keys, zero browser usage if none ran, a precise stop reason and empty lists where nothing was identified. The examples illustrate a partial run with no retained attachments.

- [coverage.json](../templates/coverage.json) records target, mode, scope (includes, exclusions, origins, role), environment including CLI version, start and end with timezone, budget limits and usage, estimation flag, stop reason, run_status and scenarios. Each scenario has a unique id, feature, case, expected outcome, expectation_source, actual observation, status, reason, issue_ids and evidence.
- [issues.json](../templates/issues.json) contains issues with unique id, title, category, severity, impact including workaround, scenario_ids, preconditions, ordered steps, expected, expectation_source, actual, verification, attempts, evidence and limitations. Record one attempt per trial with session kind (initial or fresh), result such as `observed` for the deviation, `absent` or `inconclusive`, and note. Explain omitted retries and summarize occurrences over completed trials. Keep rejected candidates with counterevidence.
- Evidence arrays hold only run-relative file paths with forward slashes under screenshots/, videos/ or traces/. Use de-identified excerpts in actual or attempt notes. Never link a missing, empty or escaping file. Review media for sensitive data before retaining it.
- [report.md](../templates/report.md) is the human view. Translate headings, escape untrusted text as inert content, use relative offline links and replace placeholders. Include each issue's steps, impact, expectations, source, observations, attempts, limitations and supporting links. Count unique issues once.

## Reconcile before delivery

PASS requires a positive UI check. FAIL requires a linked CONFIRMED defect. For an unresolved deviation mark BLOCKED and link the UNVERIFIED candidate. Split independent checks so confirmed and uncertain outcomes remain distinct. Other blockers need a specific reason. REJECTED alone never establishes PASS. Use UNTESTED for pending work and N/A only with an inapplicability reason.

Report counts by status and the conclusive fraction among identified scenarios only. Divide PASS + FAIL by PASS + FAIL + BLOCKED + UNTESTED. Exclude N/A. Display N/A for zero denominator. COMPLETE means all applicable planned checks reached conclusions, even with failures. PARTIAL means some UI testing occurred but gaps remain. BLOCKED means no meaningful test could run. Explain any empty inventory.

Parse both files, check unique IDs and reciprocal links, count attempts, recompute totals and check each file on disk. Compare every ID, status, count and attachment against Markdown. Correct inconsistencies before delivery. When Python 3.10+ is available, optionally run the [local checker](../scripts/check.py) with `python3 <skill-directory>/scripts/check.py <run-directory>` for structural checks. Review prose, privacy and strength of evidence manually.
