# Evidence and output contract

Use a private unique directory under `${XDG_DATA_HOME:-$HOME/.local/share}/DevFlow/qa` on Linux, `~/Library/Application Support/DevFlow/qa` on macOS or `%LOCALAPPDATA%\DevFlow\qa` on Windows. Use an exclusive directory creator such as mktemp with umask 077 on Unix. Keep evidence offline. Never attach automatic dumps.

For a static defect capture the affected area and describe its location. For interaction failures aim for video from before the trigger, ordered steps, the failure screen and the fresh attempt result. Video needs a screen free of sensitive data for the whole recording, so the fresh-session replay is its usual place. Trace only in known-safe synthetic environments. Even after login it can contain headers, request data and DOM. Skip unsafe capture. If video or trace is unavailable document why and use step screenshots with verifiable before/after observations. If proof remains insufficient keep the candidate UNVERIFIED.

## Files

Write UTF-8 JSON objects with `schema_version` "1.0" and the same unique `run_id`, never the sample's. Keep every key in the templates and use empty arrays for absent lists. Only these may be null: the values inside `environment` and `scope.role`, whose keys stay, a scenario's `actual` when nothing was observed and an issue's `counterevidence`. Sanitize every value including URLs (omit credentials, query, fragment and identifying path segments). For a blocked preflight keep the same keys with the real target, mode, times and budget limits, zero usage if no browser ran, a precise stop reason and empty lists where nothing was identified. The examples illustrate a partial run with no retained attachments.

These fixed values stay in English, spelled exactly, whatever the report language.

| Field | Values |
| --- | --- |
| mode | `Exploratory`, `Targeted` |
| scenario status | `PASS`, `FAIL`, `BLOCKED`, `UNTESTED`, `N/A` |
| run_status | `COMPLETE`, `PARTIAL`, `BLOCKED` |
| severity | `critical`, `high`, `medium`, `low` |
| verification | `CONFIRMED`, `UNVERIFIED`, `REJECTED` |
| attempt session | `initial` for the first attempt, `fresh` for every later one |
| attempt result | `observed` when the deviation appeared, `absent`, `inconclusive` |

IDs start with a letter or digit and use only letters, digits, hyphen and underscore. No scenario shares an ID with an issue.

- [coverage.json](../templates/coverage.json) records target, mode, scope (includes, exclusions, origins, role), environment including CLI version, start and end as ISO 8601 with timezone, budget limits and usage as numbers, the true or false estimation flag, stop reason, run_status and scenarios. Times look like `2026-01-01T10:00:00+08:00` or end in `Z`. Each scenario has a unique id, feature, case, expected outcome, expectation_source, actual observation, status, reason, issue_ids and evidence. Feature, case, expected and expectation_source are never blank. The reason says how the status was decided and is never blank, also for PASS.
- [issues.json](../templates/issues.json) contains issues with unique id, title, category, severity, impact including workaround, scenario_ids, preconditions, ordered steps, expected, expectation_source, actual, verification, attempts, counterevidence, evidence and limitations. Text fields are never blank, steps is never empty and every issue links at least one scenario. Record one attempt per trial with session, result and a note. Explain omitted retries and summarize occurrences over completed trials in actual. Keep rejected candidates and write what disproves each in counterevidence. A deviation observed in the initial and a fresh session is never REJECTED. When only the expectation is in doubt it stays UNVERIFIED.
- Evidence arrays hold only run-relative file paths with forward slashes under screenshots/, videos/ or traces/. Prefer ASCII names without spaces or colons, and list each path once. Use de-identified excerpts in actual or attempt notes. Never link a missing, empty or escaping file. Review media for sensitive data before retaining it.
- [report.md](../templates/report.md) is the human view. Translate headings and prose, escape untrusted text as inert content, use relative offline links and replace every placeholder. Include each issue's steps, impact, expectations, source, observations, attempts, limitations and supporting links. Count unique issues once.

Keep the template's shape where the checker reads it.

- The first line under the title starts with the run status, plain, bold or in code.
- The coverage line states `PASS n`, `FAIL n`, `BLOCKED n`, `UNTESTED n` and `N/A n` in that spelling, then the conclusive fraction. Any other line that repeats all five counts agrees, and so does a fraction after them.
- Each scenario has exactly one table row. It starts with the ID, its fifth cell begins with the status and its sixth cell holds exactly that scenario's issue IDs, separated by spaces or commas and best left plain. An ID may be emphasised, in code or the text of an inline link to a bare path, with no link title and nothing around the link. Leave the cell empty when there are none. No other table row starts with a scenario ID or begins its fifth cell with PASS, FAIL, BLOCKED or UNTESTED.
- Each issue has exactly one heading, starting with the ID and then the verification, as in `### I1 · UNVERIFIED · Title`. No other heading starts with an ID-like word and then a verification.
- Every attachment is an inline Markdown image or an inline link with text, not a path in prose or code, a reference definition or an HTML tag. Write an image only as `![text]` followed directly by a relative path in parentheses, on one line, with a plain label that no link definition uses. In the path write `&` and quotes percent-encoded and wrap parentheses in angle brackets. Any other use of `![` is refused, and so is an HTML tag with an attribute value other than a plain `<a href="...">`, and any `style` or `script` tag, because a viewer could fetch what they name. The checker names the lines. This holds inside quoted code too, so describe such markup from a page in words. Write a web address as plain text or an ordinary link. Percent-encode a target that has spaces or non-ASCII characters, or wrap it in angle brackets.
- Quote page text in a one-line code span, a fenced or indented code block, or backslash-escape its brackets. The checker reads none of these as links or placeholders, and no code block or HTML comment as structure. Under a list item use a fenced block. Inside a table cell write a pipe as `\|`, also in a code span, and give no row more cells than the header.

## Reconcile before delivery

PASS requires a positive UI check. FAIL requires a linked CONFIRMED defect, and every scenario linked to a CONFIRMED issue is FAIL. For an unresolved deviation mark BLOCKED and link the UNVERIFIED candidate. Split independent checks so confirmed and uncertain outcomes remain distinct. Other blockers need a specific reason. REJECTED alone never establishes PASS. Use UNTESTED for pending work and N/A only with an inapplicability reason.

Report counts by status and the conclusive fraction among identified scenarios only. Divide PASS + FAIL by PASS + FAIL + BLOCKED + UNTESTED. Exclude N/A. Display N/A for zero denominator. The counts decide run_status. COMPLETE means at least one scenario is conclusive and none is BLOCKED or UNTESTED, even with failures. PARTIAL means at least one is conclusive and gaps remain. BLOCKED means none is conclusive, which covers a failed preflight and an empty or wholly inapplicable inventory. Explain any empty inventory. Any PASS or FAIL needs the CLI version and a nonzero action count.

Parse both files, check unique IDs and reciprocal links, count attempts, recompute totals and check each file on disk. Compare every ID, status, count and attachment against Markdown. Correct inconsistencies before delivery.

After writing all three files run the [local checker](../scripts/check.py) with `python3 <skill-directory>/scripts/check.py <run-directory>` whenever Python 3.10+ is available. It reads only the run directory and the skill's templates, and refuses a report file that is a link or not a regular file. Exit 0 prints a summary. Exit 1 names the first inconsistency. Exit 2 or a traceback means the checker itself could not run. It finishes in seconds, so stop it after a minute and treat that the same way.

- On exit 1 correct the file that is wrong so that it states what was observed, then rerun. Never change a status, verification, attempt or count only to pass.
- On exit 2 (wrong arguments, a path that is not a directory, an old Python, missing templates), a traceback or missing Python leave the data alone.
- State under limitations whether the checker ran and its summary, or why it did not.
- `unreferenced_files` in the summary counts what the run directory holds beyond the three files and the evidence the JSON lists. A linked trace keeps its whole tree. An unreadable or linked directory counts as one entry. Remove private leftovers, or list what remains under limitations.

The checker verifies required fields, fixed values, reciprocal links, attempt rules, run status, attachments on disk and the report shape above, and that no template placeholder or broken relative link remains. It cannot judge prose, privacy, whether evidence shows what is claimed or whether other text in the report contradicts the table. Review those manually. It reads Markdown by its own rules, not a renderer's, so keep to the template's plain shape. Unusual Markdown can be misread in either direction.
