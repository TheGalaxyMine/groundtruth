# GroundTruth build plan

The [thread plan](spec.md#thread-plan) assigns seven workers to four waves. Each worker starts from approved `main` in a separate worktree. Workers in the same wave may work in parallel. The next wave waits for the previous gate.

## Before Wave 1

- [x] Read the [spec](spec.md), [blueprint](architecture.md) and [dataset guide](../data/README.md).
- [x] Check the nine raw tables, columns, row counts and six official 2025 SQL results in memory.
- [x] Obtain approval for the Wave 0 plan.
- [x] Validate the ten SQL metrics, configuration, examples and worker handoffs against the source documents.
- [x] Obtain the owner's approval to commit the 16 Wave 0 files together on `main`.
- [x] Confirm the owner approves the [contracts](contracts.md) and all seven worker specs before starting any worker.
- [ ] Set the lead to Supervised with Plan mode. Set Data, MCP and reviewers to Supervised and other workers to Auto-accept edits.
- [x] The lead prepared [the test workflow](../.github/workflows/tests.yml) for the first worker PRs. Reporting retains ongoing ownership.

## Review checklist for each gate

Apply this checklist to **each branch** in the wave. Failed checks or unresolved review comments go back to the worker. Repeat the affected checks and reviews after changes.

- [ ] The worker writes tests first, implements the contract and passes the tests in its own worktree.
- [ ] An independent read-only reviewer checks the diff against the spec and contracts. The worker fixes or answers every note.
- [ ] The owner reads the diff in T3 Code, sends line comments and approves the revised change.
- [ ] Commit and push the worker branch, open the pull request and confirm `tests.yml` passes.
- [ ] The owner merges to `main`. The lead records cross-component decisions and verifies the merged handoffs before the next wave.

## Wave 1 — Foundations

- [x] [01 Data layer](specs/01-data-layer.md) · [PR #1](https://github.com/TheGalaxyMine/groundtruth/pull/1) merged after 32 tests passed on both Python versions.
- [x] [02 Metric definitions](specs/02-metrics.md) · [PR #2](https://github.com/TheGalaxyMine/groundtruth/pull/2) merged after 117 tests passed on both Python versions.
- [x] Gate 1 · On 2026-12-15, merged `main` at `0e46b9e` passed 149 tests. The clean build passed all 57 checks, all ten metrics matched their baselines, all 137 planted cases matched by ID and reloading clean data restored the results.

## Wave 2 — Serve and test

- [x] The lead drafted and verified 30 hard cases in `questions/handwritten.yaml` on `feat/testbank` for owner review. The test-bank worker reads this file.
- [x] Cross-check the draft bank against the raw CSVs. All 200 generated keys, 18 hand-written scalar keys and 22 rows in six ordered tables matched. Cases `hw-025` through `hw-030` require declines because the data lacks carrier names, hourly stock history, payment dates, January 2026 purchase receipts, refunds and abandoned orders.
- [x] [03 MCP server](specs/03-mcp-server.md) · [PR #4](https://github.com/TheGalaxyMine/groundtruth/pull/4) merged on 2026-12-17 after 291 tests passed on both Python versions. The lead's stdio client passed 79 contract checks. The worker fixed all three Gate 2 review findings and all four re-review nits.
- [x] [04 Test bank](specs/04-test-bank.md) · [PR #3](https://github.com/TheGalaxyMine/groundtruth/pull/3) merged on 2026-12-17 after 218 tests passed on both Python versions. Independent pandas and CSV recomputation matched all 224 answerable keys in the 230-record bank.
- [x] Gate 2 · Demonstrate Claude Desktop answering a question using only the tools. Verify the bank's answer keys, types, difficulty tags and declines. Complete the review checklist for both branches.
  - On 2026-12-17, Claude Desktop answered the P009, W01, March 2025 stockout question as 3 of 31 days (9.68%), with zero stock on March 14 to 16, and showed its SQL. It made five logged calls using only the four tools: `list_metrics`, `describe_table`, `get_metric` and two `run_query` calls. All five succeeded with null run IDs. Re-running both logged queries on the database gave the same rows. A headless Claude client limited to the four tools gave the same answer earlier that day.
  - On 2026-12-17, merged `main` at `6a62f4d` passed 360 tests, including [PR #5](https://github.com/TheGalaxyMine/groundtruth/pull/5)'s decisions and pins. The repo database passed all 57 checks.
  - Bank check: 200 generated and 30 hand-written questions. Types are 206 single-metric, 14 multi-step, 4 vague and 6 unanswerable. Difficulty is 140 easy, 60 medium and 30 hard. Expected declines are `hw-025` through `hw-030`.

## Wave 3 — Run and grade

- [x] [05 Runner](specs/05-runner.md) · [PR #8](https://github.com/TheGalaxyMine/groundtruth/pull/8) merged on 2026-12-18 after 238 runner tests passed on both Python versions. [PR #10](https://github.com/TheGalaxyMine/groundtruth/pull/10) asks once more when the final reply is empty.
- [x] [06 Grader](specs/06-grader.md) · [PR #9](https://github.com/TheGalaxyMine/groundtruth/pull/9) merged on 2026-12-18 after 362 grader tests passed on both Python versions. [PR #11](https://github.com/TheGalaxyMine/groundtruth/pull/11) recovers the answer from malformed reply JSON.
- [x] Gate 3 · Produce an end-to-end accuracy score and resolve any disagreement with the owner's 30 hand checks. Complete the review checklist for both branches.
  - On 2026-12-18, the combined Wave 3 tree passed 960 tests on Python 3.11 and 3.12. Synthetic answers from three fake models to all 230 bank questions graded as expected, and a fake-model run through the real runner, MCP server and grader graded as expected on 22 questions.
  - On 2026-12-18, `gemini` (`gemini-3.5-flash-lite`) answered the full bank on the owner's paid Gemini key in run `2026-12-18-04`. The run took 27 minutes and 1,912 tool calls, with no errors or empty answers. The runner's estimate at standard rates is $1.58 for the run. A scratch configuration judged it with `gemini-3.8-flash`, because `judge_models` on `main` names Claude and GPT. Across all four Gate 3 runs, the estimate is about $1.93 for answering and $0.9–3.2 for judging. The grader scored 217 of 230 correct (94.3%), with 200 of 206 single-metric, 11 of 14 multi-step, 3 of 4 vague and 3 of 6 unanswerable questions correct.
  - The live trial found two defects that offline tests missed: empty final replies after the tool budget, and a malformed reply object that hid a correct answer. Both are fixed in #10 and #11.
  - Hand labels: at the owner's request, a fresh `claude-opus-5-5` session labeled the 30 hand-written answers in run `2026-12-18-04` without seeing the grader's output. It checked every key against the database and found none wrong. The owner labeled `hw-001` and agreed. `--agreement` shows 30 of 30 agreement on correctness and 30 of 30 on the failure label, so there were no disputes to resolve. These labels measure agreement between two models, not a human check. The owner can change any label on the hand-label page.
  - Strict-rule cases for the owner to confirm:
    - `hw-019`: the table is right but there is no explanation.
    - `hw-023`: the column is named `inventory_turnover` where the question asked for `turns`.
    - A generated question answered with two figures, one of them right.
  - Question-design note: `hw-014`'s key (−1.85%) follows its wording, but each Coastline product's price rose. The blended price fell only because the mix of products bought changed.
  - On 2026-12-19, [`docs/results.md`](results.md) ([PR #19](https://github.com/TheGalaxyMine/groundtruth/pull/19)) recorded every result with its source and a reproduce command.
- [ ] With the merged runner and grader, change one factor at a time and compare before-and-after scores on the same bank.
  - On 2026-12-19, a decline rule was added to `config/prompt.md` on a local branch. Run `2026-12-19` scored 217 of 230, the same as `2026-12-18-04` (questions 8 and 9 in [`docs/results.md`](results.md)).
  - One run per prompt can't separate the rule from run-to-run variation, so the rule stays off `main`.
  - Repeat runs on the 30 hand-written questions are set up. They are waiting for a valid API key, because the saved key expired before they started.
- [ ] Run three or four models with the same data, questions, tools and instructions. Save their versions and costs for the scoreboard. Deferred: only a Gemini key is available.

## Wave 4 — Report and ship

- [x] [07 Reporting and nightly runs](specs/07-reporting.md) · [PR #18](https://github.com/TheGalaxyMine/groundtruth/pull/18) merged on 2026-12-19 after 1,160 tests passed on Python 3.11 and 3.12. Exports, scoreboard, alerts, run archives and the [nightly run](architecture.md#nightly-run) are in place. The scheduled nightly job skips itself until the `GEMINI_API_KEY` secret is added.
- [ ] The owner builds the Power BI report in `dashboard/` and writes `README.md` from the exports. Include the KPI, agent, failure, metric accuracy, history and data health pages.
  - On 2026-12-19, at the owner's request, the lead wrote `README.md` using only numbers from [`docs/results.md`](results.md). The Power BI report is not built yet. Its exports are ready.
- [ ] Gate 4 · Confirm that the scoreboard shows accuracy, cost per correct answer and median time by model. Demonstrate a next-morning alert after a controlled metric regression. Complete the review checklist for Reporting.
  - On 2026-12-19, `results/scoreboard.csv` showed accuracy, cost per correct answer and median time for run `2026-12-18-04`.
  - The alert demo waits for the `GEMINI_API_KEY` repository secret. Until then the scheduled job skips itself without calling a model, as it did on 2026-12-19, and there is no `nightly-results` branch yet.
- [ ] Follow the remaining [build order](spec.md#build-order) and verify a second dataset works with configuration changes only.
- [ ] Release · Publish the scoreboard, README, two-minute demo and write-up after a fresh clone can reproduce the scoreboard.
  - On 2026-12-19, a check of all 58 commits on GitHub's branches and pull request refs found no API keys, `.env` files, run outputs, generated banks or graded files.
  - Before the repository goes public, the owner needs to decide on two findings:
    - 39 commits carry the owner's personal email address in their metadata.
    - The docs and `questions/handwritten.yaml` include answer keys, tags and expected declines for the hand-written questions.
