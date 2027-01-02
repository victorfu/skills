# Running in Codex

Codex reviews with a fresh subagent; Claude reviews through [../scripts/claude_review.py](../scripts/claude_review.py), which calls `claude -p`. A signed-in Claude Code CLI and Python 3.10 or later are required; no Claude plugin is. You are the arbiter.

On Windows use `py -3` instead of `python3`, which is often only a Microsoft Store shortcut. Pass paths and text through files as shown, not through shell quoting.

## Sandbox

Claude needs network access and its own login, which the Codex sandbox blocks: inside it, the login check can pass while the review hangs. Run every `claude_review.py` command except `--print-prompt` outside the sandbox, asking for approval the normal way.

After a ready Check, report the repository, pinned target, and Claude's exact `destination` in a progress update. Review and refutation share code and findings with both providers and use both accounts. Check reports Claude's provider and gateway hosts from the environment. It cannot see addresses set only by administrator-managed settings.

- For an explicitly requested cross-review with a user-supplied PR number or URL (e.g. `$cross-review 123`), when `destination` is exactly `Anthropic`, proceed directly to planning and both reviews without a separate chat confirmation. Respect any user restrictions on sharing.
- For local changes, inferred targets, other providers or gateways, ask once before either review unless the user already authorized that target and destination. Stop if the destination is missing or unknown.
- Use normal platform approvals throughout. Describe the target and destination accurately, without claiming separate consent. On denial, stop and clean up. Do not retry a denied action or switch routes.

Pin the Check's exact `destination` as `--destination` for every review and refute command, including retries. The script checks it again before starting Claude. On mismatch, suspend retries, repeat Check and ask about the new destination before continuing, even if it is Anthropic.

The script gives Claude only file reading and search, inside the worktree and, for a large diff, the temporary directory that holds it: no shell, web, MCP servers, project settings, or user or project hooks and plugins.

## Check

```bash
python3 "<skill-dir>/scripts/claude_review.py" setup   # "ready" must be true
```

If `error` says Claude is not signed in, ask the user to run `claude auth login`; if it names options this Claude Code does not know, ask them to update it. Never read its credentials. The review does not read the user's Claude settings files, so a provider, proxy or key helper that is set only there has to be set as environment variables for these commands.

## Review

Write `<scratchpad>/brief.md`: the PR or local change title, its purpose in a few lines, and the user's focus text. The script itself names the rule files the PR changes and gives the rule about secret values, in the prompt it sends to Claude and in the one it prints for Codex. Then start both reviewers concurrently when possible.

**Claude** usually takes several minutes. The default timeout is 30 minutes per Claude process (`--timeout <seconds>`). Large diffs use consecutive batches of up to six files per process for both review and refutation. Tell the user that these can take longer and cost more before dispatch. Allow time for all batches when setting an outer command limit. Track progress in stderr or the output file under `.claude.batch` and `.claude.batches`. Keep the command running and wait for it to exit; do not start a second one because it is quiet.

```bash
python3 "<skill-dir>/scripts/claude_review.py" review --cwd "<worktree>" --base <BASE_SHA> --brief "<scratchpad>/brief.md" --destination "<destination>" --output "<scratchpad>/claude-review.json"
```

Findings are in `.result.findings`, and what Claude could not examine is in `.result.not_checked`. If the command exits non-zero or `.result` is null, the review failed: see `.error` and `.claude.stderr`. On a failed batched run, retain findings from completed batches in `.partial_batches` as partial evidence only. Mention everything in `.warnings` and `.result.not_checked` in the report; if they show that Claude did not see an important part of the change, treat the review as failed. A diff too large for the prompt reaches Claude as files, and the script fails the run unless Claude names every one as read; that is Claude's own word, so the warning about it always goes in the report. Each batch sees the whole worktree but only its slice of the diff. Check interactions across batch boundaries. Conflicting verdicts become UNCERTAIN and missing verdicts in any batch require a retry. Changed files over 5 MB are left out of the diff and named in `.warnings`. `.warnings` also names every finding whose file or lines are not in the worktree: the reviewer saw something but gave a wrong place, or the PR deletes the file. Find where it belongs before sending it to cross-examination.

Pass `--model` or `--effort` only when the user names one. For the report's **Reviewers** line, Claude's model is `.claude.model` (what Claude reported) and its effort is `.claude.effort` (what you passed; "not reported" when null). For Codex, give this session's model and effort if you know them.

**Codex**: save the same instructions (they name the diff command instead of including the diff) to a file and give it to a fresh subagent that does not inherit this conversation (`fork_turns: "none"` where the tool has that option; the default may copy it):

```bash
python3 "<skill-dir>/scripts/claude_review.py" review --cwd "<worktree>" --base <BASE_SHA> --brief "<scratchpad>/brief.md" --print-prompt
```

Tell the subagent only to read that file, follow it, stay read-only and not run the PR's code. If subagents are not available, run a separate Codex process instead, outside the sandbox because it needs the network too. Start it in the scratchpad directory, never in the worktree: Codex takes an `AGENTS.md` in its starting directory as its own instructions, and the worktree's is written by the PR's author. The prompt names the worktree, and the read-only sandbox can read it from anywhere.

```bash
codex exec --ephemeral -s read-only --skip-git-repo-check -C "<scratchpad>" -o "<scratchpad>/codex-review.json" "Read <scratchpad>/review-prompt.md and follow it. Stay read-only and do not run the PR's code."
```

Do not review the PR yourself in place of the subagent: you arbitrate later. Do not open Claude's result until the Codex review has finished.

## Specialist assignments

Keep the broad Codex review above. For each additional lens use a fresh native Codex subagent (`fork_turns: "none"` when supported) with the specialist brief from the shared planning reference. Do not give it the broad review prompt or access to other results. Provide the same safe diff options, changed rules and large-file warnings. Use the isolated `codex exec` fallback above only when you can verify its starting directory, read-only permissions, exact scope, successful exit and output. Give each attempt its own clean scratch directory and unique prompt and output files. Otherwise record a gap. Never substitute Claude or yourself for Codex. Close all specialist agents during cleanup.

## Refute

Write the claims files with `review_ledger.py claims`, as section 3 of the skill shows. `claude_review.py` refuses a claims file with any field but the five, so nothing else from the ledger can reach either prompt.

- **Codex's findings → Claude**:

  ```bash
  python3 "<skill-dir>/scripts/claude_review.py" refute --cwd "<worktree>" --base <BASE_SHA> --claims "<scratchpad>/claims-for-claude.json" --destination "<destination>" --output "<scratchpad>/claude-refute.json"
  ```

  The script applies the same check as `review_ledger.py verdicts`: the usable verdicts are in `.result.verdicts`, and `.retry` names the claims that got none; failures show as in the review. For a retry, write a claims file with only the `.retry` entries, unchanged, and run the command again with another `--output`. Then merge the two:

  ```bash
  python3 "<skill-dir>/scripts/review_ledger.py" verdicts --claims "<scratchpad>/claims-for-claude.json" --answer "<scratchpad>/claude-refute.json" --answer "<scratchpad>/claude-refute-2.json"
  ```

- **Claude's findings → Codex**: run the `refute` command with `--claims "<scratchpad>/claims-for-codex.json" --print-prompt` and without `--output`, save what it prints, and give it to a new fresh subagent (or `codex exec`) as above. Do not reuse the reviewing subagent. Save its reply to a file exactly as it came and check it with `review_ledger.py verdicts`; retry the same way with another new subagent.

What the scripts enforce in both directions: only the five claim fields go out, and a verdict counts only with a known id, valid values and evidence that gives a reason. What stays with you: that the subagent gets nothing but the printed prompt, and whether the evidence supports the verdict (section 4).

Skip a direction that has no findings.

## Clean up

Close the subagents you started. The script stops Claude, and whatever Claude started, when it times out or is interrupted. Only if the script itself was killed can Claude keep running and using the account: its process id is then still in `.claude.pid` of the `--output` file. Check that this process is `claude`, then stop it with `taskkill /PID <pid> /T /F` on Windows or `kill -- -<pid>` elsewhere. Never stop Claude processes by name; the user's other sessions use them too.
