# Changelog

Behavior changes to the skills and the plugin package, newest first. These skills commit, push and post on your behalf, so read the entries between your installed version and the new one before updating. Docs-only and CI-only changes are left out.

## Unreleased

- Added explicit `qa` for black-box testing of an authorized running web UI. Only this skill requires Microsoft playwright-cli. It reports coverage, fresh-session verification and evidence locally, with a default limit of 15 minutes or 60 actions. It stops with BLOCKED when `PLAYWRIGHT_MCP_*` or `PWTEST_*` variables or a playwright-cli `cli.config.json` could attach an existing browser or profile.

## 0.13.1 (2026-12-31)

- In Codex, `cross-review` now sends large diffs to Claude in batches of up to six parts for review and cross-examination. Missing parts still fail the run. **The timeout applies per batch**, so large reviews can take longer and use more of your Claude allowance.

## 0.13.0 (2026-12-30)

- Run `cross-review` on a local commit or range from Claude Code or Codex without pushing or opening a PR. Pass a SHA, `HEAD` or a range such as `HEAD~3..HEAD`. A single commit is compared with its first parent, including for merges. Use `--commit` for an all-digit SHA because bare numbers still select PRs.
- Local reviews exclude uncommitted changes and skip GitHub checks and posting. **Code still goes to both configured model providers and uses both accounts.**

## 0.12.0 (2026-12-27)

- Run the new `cross-review` skill from Claude Code or Codex to get independent PR reviews from both. Each reviewer challenges findings raised only by the other, and the host checks the evidence before reporting a defect. Review alone does not edit code or post comments.
- Both CLIs must be installed and signed in. **The PR code goes to both configured providers and uses both accounts.** Claude Code also needs the `pr-review-toolkit` and `codex` plugins. The Codex host uses Python 3.10+ and runs `claude -p` with read-only tools.
- **Cross Review defaults to automatic depth and a summary.** Higher-risk changes can trigger extra specialist reviews and increase usage. Use `--mode standard` for just the two broad reviews, `--deep` or `--mode exhaustive` for more checks. Use `--output full`, `blocking` or `github` for reviewer details, blockers or a GitHub draft.
- Missing required checks prevent a ready verdict. Placeholder evidence and explanations for skipped checks count as gaps. The report distinguishes confirmed defects from unresolved risks and shows reviewer models and effort when available.
- Cross Review tracks findings in a per-run ledger, checks blind claims for reviewer attribution and retries missing verdicts once. Claude Code can check the ledger manually without Python. Project rules come from the base revision, and GitHub drafts omit secrets, mentions, links and images.
- The local `watch-pr-feedback` receiver reads bounded POST bodies before returning 404 on the wrong route, so Windows clients can receive the response. It also rejects truncated deliveries.

## 0.11.0 (2026-11-17)

- **Default changed:** `watch-pr-feedback` now marks review threads as resolved after a round, when the pushed commit demonstrably fixes the concern (or the concern was already fixed) and the reply saying so was published. Rejected, needs-info, partially addressed and blocked threads stay open. Say "do not resolve threads" to keep the old behavior. `address-review-feedback` on its own still resolves threads only on request; it gains a `resolve_thread.py` helper for that.
- **Default changed:** `watch-pr-feedback` now reacts to merge conflicts. The helper emits a new `conflict` event (once per head and base SHA pair, before `ci_failed`), and the round merges the base branch into the PR head branch with an ordinary merge commit and pushes it. It resolves only hunks where both sides' intent is clear and the build and tests pass; otherwise it aborts the merge, leaves the branch untouched and stops to ask. It still never rebases, force-pushes or merges the PR. Say "do not merge the base" to keep the old behavior.
- `watch-pr-feedback` no longer reports `quiet` while GitHub is still computing mergeability; `baseline`, `waiting` and `quiet` events now carry `mergeable`.
- `watch-pr-feedback` reads CI failure logs: failing GitHub Actions checks in an event carry `run_id` and `job_id`, and a new `ci_logs.py` helper prints the end of the failed-step logs per job.
- The hybrid receiver accepts `--base <branch>` and then also wakes for pushes to the PR's base branch.

## 0.10.1 (2026-11-12)

- `watch-pr-feedback` now tells you, once at the start of the watch, when it is polling because the `cli/gh-webhook` extension is not installed, and that running `gh extension install cli/gh-webhook` and starting the watch again enables hybrid webhook wakeups. It still does not install the extension without explicit authorization.

## 0.10.0 (2026-11-12)

- **Default changed:** `watch-pr-feedback` now selects hybrid mode, using local webhook wakeups with 5-minute reconciliation and 60-second polling fallback when forwarding is unavailable. This starts a temporary repository webhook forwarding session and stops the owned receiver/forwarder on exit; it requires webhook access and an installed `cli/gh-webhook` extension. A missing extension uses polling fallback and is installed only with explicit authorization. Ask for `poll` mode or no webhook setup to keep the old behavior and skip receiver setup. The standalone Python helper keeps its legacy polling default; the skill passes the mode explicitly.

## 0.9.0 (2026-11-11)

- **Default changed:** `watch-pr-feedback` now treats comments from your own `gh` account as feedback, so reviewing your own PR with that account starts a round. It skips only replies carrying the hidden `<!-- devflow:agent-reply -->` marker. Ask it to ignore your account (`--ignore-self`) to get the old behavior.
- `address-review-feedback` publishes replies through a new `post_reply.py` helper that appends the marker (or appends it by hand through a connector), keeps it when the AI note is left out, and never replies to or acts on its own earlier marked replies.

## 0.8.0 (2026-11-11)

- `watch-pr-feedback` poll mode re-reads the PR head after each query and retries when someone pushed mid-query, so a push no longer lets it report `quiet` or `ci_failed` for the previous head and stop watching the new commits.
- `watch-pr-feedback` counts a CI failure reported in a poll-mode `baseline` as that head's one report, so an unchanged head (for example after a local-only fix) no longer triggers a second `ci_failed` round.
- **Default changed:** `audit-repository` writes its report in the language of the request instead of always using Traditional Chinese.
- `resolve-github-issue` confirms the working-tree diff is not empty before handing it to the fresh-context reviewer.
- `resolve-github-issue` and `address-review-feedback` give a recommended answer when a NEEDS_INFO gap is a decision for the user.
- The build warns when a `SKILL.md` exceeds 500 lines.
- `watch-pr-feedback` restarts the poll-mode settle window when its saved timer is unreadable or lies in the future, so a damaged state file or a clock that stepped backwards no longer blocks delivery.
- `audit-repository` preserves whitespace in Git paths, so ignored targets with leading spaces and repository roots with trailing spaces are inventoried correctly.
- `watch-pr-feedback` preserves poll-mode settling across helper restarts, so a settle window longer than one `--max-wait` can complete.
- `watch-pr-feedback` adds opt-in hybrid mode: local `gh webhook forward` wakeups, 5-minute reconciliation, polling fallback, durable acknowledged batches and restart recovery. Poll remains the default.

## 0.7.0 (2026-11-10)

- **Default changed:** replies that `address-review-feedback` (and `watch-pr-feedback` through it) publishes now end with a one-line note that an AI agent wrote them on your behalf. Ask for it to be left out to get the old behavior.
- Added `audit-repository`: audits a whole repository for verified, behavior-affecting bugs and reports them with a coverage ledger; read-only, with findings discussed before any fix.
- `resolve-github-issue` has a subagent review the fix in a fresh context when the client supports one, given only the uncommitted working-tree changes, the issue and the repo guidelines; its findings are verified before being acted on, for at most three rounds. Without a subagent it reviews in the same context as before, and the PR body says which kind of review was done.
- `audit-repository` starts its subagents in a fresh context, and has one try to disprove each candidate before it is reported as confirmed.
- `resolve-github-issue` reads the per-client auto-fix steps from a reference file only after a PR was opened.
- `resolve-github-issue` tries a list of reproduction strategies before falling back to code inspection when the issue's steps do not reproduce directly.
- `resolve-github-issue` PR bodies show the regression check failing before and passing after the fix, and state whether a revert fully undoes the change.
- `resolve-github-issue` uses a repo's existing work-in-progress label (such as `wip` or `status: in progress`) as the progress label instead of creating a new `in progress` label.
- `resolve-github-issue` and `address-review-feedback` redact secrets, tokens and credentials from command output and CI logs quoted in PR bodies and review replies.
- The build now rejects a skill that points to a missing sibling skill file or to a numbered section that does not exist, and no longer lints text inside fenced code blocks.

## 0.6.0 (2026-11-10)

- Added `watch-pr-feedback`: polls a PR with `gh` and runs `address-review-feedback` for each new batch of review comments or failing CI until the PR goes quiet, closes or reaches a round or time limit.
- `address-review-feedback` treats each failing CI check on the PR head as a concern of its own, even when there are no review comments.
- Python bytecode caches are no longer packaged.

## 0.5.1 (2026-11-06)

- **Default changed:** invoking `address-review-feedback` now runs the complete workflow (verify, fix, commit, push to the existing PR and publish replies to review comments). It previously defaulted to assessment only. Limits such as assessment-only, local-only, no push or no replies still override the default.
- `address-review-feedback` checks merge conflicts and build/CI status for the current head even when no comment mentions them, and reports both in the final reply.

## 0.5.0 (2026-11-06)

- **Plugin renamed** to `devflow` ("DevFlow"). `plugin update` does not follow the rename; see "Migrating from `dev-workflow-kit`" in the README. Invocations change from `/dev-workflow-kit:…` to `/devflow:…`.

## 0.3.0 and 0.4.0 (2026-11-06)

- Plugin ID changed to `dev-workflow-kit`, first on Claude Code (0.3.0), then on Codex (0.4.0).

## 0.2.1 (2026-11-05)

- Added `address-review-feedback` (first added as `receiving-code-review`, renamed in this release).

## 0.1.6 (2026-10-27)

- `resolve-github-issue` records an impact analysis (who is affected, what changes, how it is checked) before editing and compares the final diff against it during review.

## 0.1.1 to 0.1.5 (2026-10-26)

- `resolve-github-issue` was translated to English, tells you how to enable PR auto-fix after opening a PR, and uses one plugin-qualified invocation name on Codex.
- Added plugin icons, brand color and the Codex display name.

## 0.1.0 (2026-10-26)

- First release: `resolve-github-issue` packaged for Claude Code and Codex from one source.
