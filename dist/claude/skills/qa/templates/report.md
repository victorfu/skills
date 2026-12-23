# QA · {run_id}

{run_status} — {summary, issue counts by verification and stop reason}

## Scope and environment

{sanitized target, origins, mode, journeys, exclusions, role, environment, CLI version, time range, actual vs allowed seconds and actions, estimates}

## Coverage

PASS {n} · FAIL {n} · BLOCKED {n} · UNTESTED {n} · N/A {n} · conclusive {fraction} · [Ledger](coverage.json) · [Issues](issues.json)

| ID | Feature and case | Expected and source | Observed | Status and reason | Issue IDs | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| {id} | {feature}: {case} | {expected} ({expectation_source}) | {actual} | {status} — {reason} | {issue_ids} | {links} |

## CONFIRMED

### {id} · CONFIRMED · {title}

{scenarios, category, severity and impact, prerequisites, steps, expected and source, actual, attempts and frequency, evidence links, limitations}

## UNVERIFIED

### {id} · UNVERIFIED · {title}

{same details and missing proof}

## REJECTED

### {id} · REJECTED · {title}

{associated scenarios, attempts, counterevidence and links}

## Blocked, untested and excluded

{a list, not a table, of IDs, reasons and prerequisites to resume}

## Limitations and next steps

{checker result or why it did not run, files left in the run directory, capture gaps, cleanup failures, remaining risks and safe follow-up}

## Observations and UX suggestions

{tool failures, warnings and suggestions, separate from defect counts}
