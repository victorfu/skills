# Running in Codex

Codex reviews with a fresh subagent; Claude reviews through [../scripts/claude_review.py](../scripts/claude_review.py), which calls `claude -p`. A signed-in Claude Code CLI and Python 3.10 or later are required; no Claude plugin is. You are the arbiter.

On Windows use `py -3` instead of `python3`, which is often only a Microsoft Store shortcut. Pass paths and text through files as shown, not through shell quoting.

## Sandbox

Claude needs network access and its own login, which the Codex sandbox blocks: inside it, the login check can pass while the review hangs. Run every `claude_review.py` command except `--print-prompt` outside the sandbox, asking for approval the normal way.

The review sends the PR's code to Anthropic through the user's own Claude account and counts against its usage. Codex's automatic approval review rejects this unless the user has agreed to it in their own words, and invoking this skill may not count. So unless the user's request already says so, ask once, right after the Check and before starting either reviewer: name the repository and PR, say that its code goes to Anthropic, and wait for the answer. Never state the user's consent for them. If the user or the approval review refuses, stop and clean up; do not work around it.

The script gives Claude only file reading and search, inside the worktree and, for a large diff, the temporary directory that holds it: no shell, web, MCP servers, project settings, or user or project hooks and plugins.

## Check

```bash
python3 "<skill-dir>/scripts/claude_review.py" setup   # "ready" must be true
```

If `error` says Claude is not signed in, ask the user to run `claude auth login`. Never read its credentials.

## Review

Write `<scratchpad>/brief.md`: the PR title, its purpose in a few lines, and the user's focus text. Then start both reviewers so they run at the same time.

**Claude**: usually takes several minutes, and the script stops it after 30 (`--timeout <seconds>`). Give the command a longer limit than that. Keep the command running and wait for it to exit; do not start a second one because it is quiet.

```bash
python3 "<skill-dir>/scripts/claude_review.py" review --cwd "<worktree>" --base <BASE_SHA> --brief "<scratchpad>/brief.md" --output "<scratchpad>/claude-review.json"
```

Findings are in `.result.findings`, and what Claude could not examine is in `.result.not_checked`. If the command exits non-zero or `.result` is null, the review failed: see `.error` and `.claude.stderr`. Mention everything in `.warnings` and `.result.not_checked` in the report; if they show that Claude did not see an important part of the change, treat the review as failed.

**Codex**: save the same instructions (they name the diff command instead of including the diff) to a file and give it to a fresh subagent that does not inherit this conversation (`fork_turns: "none"` where the tool has that option; the default may copy it):

```bash
python3 "<skill-dir>/scripts/claude_review.py" review --cwd "<worktree>" --base <BASE_SHA> --brief "<scratchpad>/brief.md" --print-prompt
```

Tell the subagent only to read that file, follow it, stay read-only and not run the PR's code. If subagents are not available, run a separate Codex process instead, outside the sandbox because it needs the network too:

```bash
codex exec --ephemeral -s read-only -C "<worktree>" -o "<scratchpad>/codex-review.json" "Read <scratchpad>/review-prompt.md and follow it. Stay read-only and do not run the PR's code."
```

Do not review the PR yourself in place of the subagent: you arbitrate later. Do not open Claude's result until the Codex review has finished.

## Refute

Write each side's findings to a JSON file, a list of `{"id", "severity", "location", "claim", "failure_scenario"}` without the source.

- **Codex's findings → Claude**:

  ```bash
  python3 "<skill-dir>/scripts/claude_review.py" refute --cwd "<worktree>" --base <BASE_SHA> --claims "<scratchpad>/codex-claims.json" --output "<scratchpad>/claude-refute.json"
  ```

  Verdicts are in `.result.verdicts`; failures show as in the review.

- **Claude's findings → Codex**: run the same command with `--claims "<scratchpad>/claude-claims.json" --print-prompt` and without `--output`, save what it prints, and give it to a new fresh subagent (or `codex exec`) as above. Do not reuse the reviewing subagent.

Skip a direction that has no findings.

## Clean up

Close the subagents you started. The script stops Claude, and whatever Claude started, when it times out or is interrupted. Only if the script itself was killed can Claude keep running and using the account: its process id is then still in `.claude.pid` of the `--output` file. Check that this process is `claude`, then stop it with `taskkill /PID <pid> /T /F` on Windows or `kill -- -<pid>` elsewhere. Never stop Claude processes by name; the user's other sessions use them too.
