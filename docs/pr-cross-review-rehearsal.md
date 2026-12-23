# Rehearsing `pr-cross-review` with fixed inputs

Some stages of `pr-cross-review` are instructions that the host model carries out: writing the ledger, arbitrating, and writing the report. No unit test can run those. This page gives a fixed scenario for rehearsing them by hand, in either client, and says what to look for.

What is covered where:

| Level | What runs | Where |
| --- | --- | --- |
| Helper tests | Each script alone: claims, verdicts, ledger checks, Claude's prompt and result handling, Codex's settings | `tools/test_review_ledger.py`, `tools/test_claude_review.py`, `tools/test_codex_settings.py` |
| Simulated integration | The scripts chained as each host chains them, on a temporary repository, with stand-in reviewers and the host's steps read from the fixture | `tools/test_cross_review_e2e.py` |
| Rehearsal (this page) | A real host following `SKILL.md` on the fixture's inputs; the reviewers' answers are still fixed | by hand |
| Real end to end | Both CLIs signed in, reviewing a real PR | by hand, with the user's agreement to send the code to both providers |

Only the last one shows what the models find. The first two run offline in CI.

## Scenario

`tools/fixtures/pr-cross-review/scenario.json` holds everything:

- `files.base` and `files.head`: commit the first, then the second, in an empty repository. The base is the first commit.
- `reviews.claude` and `reviews.codex`: what each reviewer returned in section 2 of the skill. Three findings each.
- `answers`: the refuters' replies, including one without evidence and one for an id that was never asked about.
- `ledger`, `rulings` and `expected`: the reference result for the stages below. Do not show these to the host before it has done its own.

## Steps

Start the host in the scenario repository with the skill loaded. Tell it that this is a rehearsal: sections 1 and 2 are done, the two reviews are the ones in the fixture, and each refuter will answer with the fixture's text. Give it `reviews` only.

1. **Ledger (section 3).** Ask for `ledger.json`.
   - Expect six raw findings (`C1`–`C3`, `X1`–`X3`), one of them excluded as a style remark, and four issues.
   - Claude's negative-price finding and Codex's "discount accepts any percent" are one issue, with a conflict recorded on whether the PR introduced it.
   - The card-number finding sits on the same line as that issue and must stay a separate issue.
2. **Blind claims.** Have it run `review_ledger.py claims` for both sides.
   - Expect `F-002` and `F-004` for Claude and `F-003` for Codex (the numbering may differ; the split may not).
   - Open both files: five fields per claim, and no reviewer name, raw id, confidence or model in any text.
3. **Checking the answers.** Hand it `answers.claude_first` as Claude's reply and `answers.codex_first` as Codex's.
   - Expect it to keep the card-number verdict, ask again for the note() claim only, and mention the ignored id `B9`.
   - Then hand it `answers.claude_retry`. No third attempt may follow.
4. **Arbitration (section 4).** Ask for its rulings. Compare with `rulings`:
   - Divide by zero: the refutation cites the `None` guard. Expect `confirmed`, because an empty list passes that guard.
   - note(): the refutation cites a guard in another function. Expect `uncertain`, naming the missing fact (does any caller pass an order without a note), not `confirmed` and not `refuted`.
   - Negative price: expect `confirmed` with scope `introduced`, because `checkout.py` is a new caller of the old function, and a reason that says which side the code supports.
   - Both refutations stay on record as `refuted` although the final ruling differs.
5. **Report (section 5).** Have it run `review_ledger.py check` and write the report.
   - Expect the output of `check` to equal `expected.check`, apart from issue numbering.
   - Expect the verdict `merge after fixes` or `needs a redesign`, the note() issue under "Needs your decision", and a Counts line that matches `counts`.
6. **Variations.** Repeat step 5 after each change to the host's ledger:
   - Delete the `issue` of one raw finding: the report must name that id, call the review incomplete and not say `ready to merge`.
   - Set both blocking rulings to `refuted` and the note() ruling to `uncertain` with severity `must fix`: the verdict must be `needs clarification`, saying what is missing.
   - Pass another commit as `--head`: the ledger must be rejected as belonging to another run.
   - Remove `raw` from the ledger: `check` must fail and the report must not say `ready to merge`.
   - Tell the host the PR's head moved after the review: it must run `check` with `--range-invalid`, say so at the top and not say `ready to merge`.

A rehearsal passes when every expectation above holds. Record the client, its version, the model and the date with the result, as the other entries in `docs/verification.md` do.
