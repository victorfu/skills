# Running in Claude Code

Claude reviews with `pr-review-toolkit`; Codex reviews through the `codex` plugin (`codex@openai-codex`). Both plugins, Node.js and a signed-in Codex CLI are required. You are the arbiter.

## Check

`/codex:adversarial-review` cannot be called through the Skill tool (`disable-model-invocation`), so locate and run the script behind it:

```bash
node -p "const p=require('path'),d=process.env.CLAUDE_CONFIG_DIR||p.join(os.homedir(),'.claude');p.join(require(p.join(d,'plugins','installed_plugins.json')).plugins['codex@openai-codex'][0].installPath,'scripts','codex-companion.mjs')"
node "<companion>" setup --json   # "ready" must be true
```

If Codex is not ready, point the user to `/codex:setup`.

Also confirm that `pr-review-toolkit:review-pr` is among the skills you can call. If it is not, stop before anything is sent to Codex and ask the user to install the `pr-review-toolkit` plugin.

Codex runs inside the worktree here, so two things in it can run programs on the user's machine before the review starts. Check both before starting Codex, and again before the Refute run:

- A `.codex/` directory in the worktree. Codex trusts a worktree of a project it trusts, loads its `.codex/config.toml` and starts the MCP servers named there. If the directory exists, stop: tell the user what it would start and whether the PR changed it, and go on only if they agree.
- `git -C "<worktree>" config --get-regexp "^diff\..*\.textconv$"`. The plugin's own diff runs these converters, and the PR's `.gitattributes` chooses the files they run on. If one names a program inside the repository or by a relative path, stop and ask in the same way.

## Review

Write `<scratchpad>/brief.md` with the Write tool: a first line `PR title: <title>` or `Local review <base>..<head>: <title>`, the PR's purpose in a few lines, and the user's focus text. Add the diff command from section 1 of the skill, saying that any diff Codex runs itself must keep its options. Name every rule file the PR changes, saying that the version before the PR is the one that counts, and add the skill's rule about secret values. Name every submodule the PR changes: the plugin's own diff leaves those out when the PR's `.gitmodules` says to ignore them. Start Codex first and run both concurrently when possible.

**Codex**: Bash with `run_in_background: true`. Pass the brief exactly like this: the shell does not evaluate what `$(cat ...)` returns, and after `--` the script does not read it as options.

```bash
node "<companion>" adversarial-review --json --cwd "<worktree>" --base <BASE_SHA> -- "$(cat "<scratchpad>/brief.md")" > "<scratchpad>/codex-review.json"
```

Findings are in `.result.findings`. If the command exits non-zero, `.result` is null or `.codex.status` is not 0, the review failed: see `.parseError` and `.codex.stderr`.

**Claude**: Skill tool, `pr-review-toolkit:review-pr`, args `code tests errors types comments parallel`. Leave out `simplify`: that agent edits code. The command looks at the current directory's `git diff` by default, which is the wrong code here, so every agent prompt must include the following. For local targets explicitly skip PR discovery and verify toolkit evidence covers the pinned diff before counting it.

- the worktree's absolute path, and that all files are read from there
- the diff command from section 1 of the skill, with all its options
- the PR or local change title, its purpose and the user's focus text
- read-only: no edits, no commits, no GitHub comments, and no running the PR's code
- the rule files the PR changes, and that the version before the PR (`git show <BASE_SHA>:<path>`) is the one that counts
- no secret values in the answer: the file, the line and the kind of secret only
- for each finding: severity, confidence (`high` / `medium` / `low` as section 3 of the skill defines them), `file:line`, the failure scenario, and the evidence

## Which models ran

For the report's **Reviewers** line. Claude's reviewers run on this session's model unless an agent names its own.

Codex does not say which model ran, so read it from the session file Codex keeps for the run, once for the review and once for the refutation (`py -3` instead of `python3` on Windows):

```bash
python3 "<skill-dir>/scripts/codex_settings.py" "<scratchpad>/codex-review.json"
```

It prints `model`, `effort` and `sandbox` as the Codex client applied them. If `sandbox` is anything but `read-only`, say so in the report: that run could have changed files. If the command fails or Python is missing, write "not reported"; never fill in a model from memory.

Skip the aspects the diff does not touch.

## Specialist assignments

During planning map equivalent specialist questions to the toolkit's canonical lens names `code`, `tests`, `errors`, `types`, `comments` only when scope and criterion match. Keep the toolkit and Codex general reviews. Count a mapped lens only with observable work evidence. Do not assume per-agent output or new plugin arguments. Attribute each toolkit finding once, to the mapped row when traceable or the Claude general row otherwise. An aggregate success cannot establish a specialist's coverage.

Dispatch each remaining lens to a fresh read-only Claude Agent with the shared specialist brief. If a mapped aspect is unverifiable, record the gap and use at most one such Agent as its replacement with the original ID and scope. Do not repeat the entire toolkit. Clean up all background jobs and agents you started. Without Python use the shared manual checklist throughout.

## Refute

`<skill-dir>/scripts/review_ledger.py` writes the blind claims and checks the answers, as section 3 of the skill shows. It needs Python 3.10 or later (`py -3` on Windows). Without Python, do both by hand under the same rules and say so in the report.

- **Claude's findings → Codex.** Write the refutation brief to a file: the diff command from section 1 of the skill, the instructions of section 3 and the content of `claims-for-codex.json`. Run it in the background (without `--write`, the task is read-only). The answer is in `.rawOutput`. If the command exits non-zero, `.status` is not 0 or `.rawOutput` is empty, the run failed, even if there is some text; the JSON does not say why.

  ```bash
  node "<companion>" task --fresh --json --cwd "<worktree>" --prompt-file "<scratchpad>/codex-refute.md" > "<scratchpad>/codex-refute.json"
  ```

  Check it with `review_ledger.py verdicts --claims "<scratchpad>/claims-for-codex.json" --answer "<scratchpad>/codex-refute.json"`: the helper reads the verdicts out of `.rawOutput` itself, and takes none from a file whose `.status` is not 0. For a retry, write a claims file with only the `retry` entries, unchanged, run the task again with `--fresh` into a second file, and give both files as `--answer`.

- **Codex's findings → Claude.** Use a fresh `general-purpose` agent, so the judge is not anchored on this conversation. Give it the same brief with the content of `claims-for-claude.json`, and nothing from the ledger or from this conversation. One agent can take all of them; split only when there are many in unrelated areas. Save its reply to a file with the Write tool, exactly as it came, and check it with the same `verdicts` command; retry the same way with a new agent.

What the helper enforces in both directions: only the five claim fields go out, and a verdict counts only with a known id, valid values and evidence that gives a reason. What stays with you: that nothing else from the ledger is in the brief, and whether the evidence supports the verdict (section 4).

## Clean up

Codex leaves a background broker running for each worktree, which on Windows locks the directory, and the plugin only stops the one for the main checkout. Once both Codex runs have ended, stop this worktree's broker with the plugin's own hook (same directory as `<companion>`) before removing the worktree. Use forward slashes in the paths:

```bash
echo '{"cwd":"<worktree>"}' | node "<companion dir>/session-lifecycle-hook.mjs" SessionEnd
sleep 1
```

Never kill Codex processes by name; the user's other sessions and the Codex app use them too.
