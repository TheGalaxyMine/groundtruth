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
- [ ] Arrange for `.github/workflows/tests.yml` before the first worker PR. The thread plan assigns workflows to Reporting in Wave 4, so early CI ownership needs an explicit decision.

## Review checklist for each gate

Apply this checklist to **each branch** in the wave. Failed checks or unresolved review comments go back to the worker. Repeat the affected checks and reviews after changes.

- [ ] The worker writes tests first, implements the contract and passes the tests in its own worktree.
- [ ] An independent read-only reviewer checks the diff against the spec and contracts. The worker fixes or answers every note.
- [ ] The owner reads the diff in T3 Code, sends line comments and approves the revised change.
- [ ] Commit and push the worker branch, open the pull request and confirm `tests.yml` passes.
- [ ] The owner merges to `main`. The lead records cross-component decisions and verifies the merged handoffs before the next wave.

## Wave 1 — Foundations

- [ ] [01 Data layer](specs/01-data-layer.md) · `feat/data-layer` · Load both datasets independently, check every load and match every planted bug by ID.
- [ ] [02 Metric definitions](specs/02-metrics.md) · `feat/metrics` · Validate the catalog and compute all ten metrics with or without filters.
- [ ] Gate 1 · Rebuild clean data, verify all ten SQL baselines and prove coverage of the 137 planted cases. Complete the review checklist for both branches.
- [ ] Confirm who supplies `questions/handwritten.yaml` for Wave 2. It is a read-only input to the test bank and falls outside the worker's package and tests.

## Wave 2 — Serve and test

- [ ] [03 MCP server](specs/03-mcp-server.md) · `feat/mcp-server` · Serve the four logged, read-only tools with query limits.
- [ ] [04 Test bank](specs/04-test-bank.md) · `feat/testbank` · Generate about 200 questions and add 30 hand-written hard cases. Verify every answerable key in SQL and mark expected declines.
- [ ] Gate 2 · Demonstrate Claude Desktop answering a question using only the tools. Verify the bank's answer keys, types, difficulty tags and declines. Complete the review checklist for both branches.

## Wave 3 — Run and grade

- [ ] [05 Runner](specs/05-runner.md) · `feat/runner` · Run one model over the full bank and log answers, queries, time, tokens and cost.
- [ ] [06 Grader](specs/06-grader.md) · `feat/grader` · Score answers and explanations, assign one label per miss and compare with 30 owner hand labels.
- [ ] Gate 3 · Produce an end-to-end accuracy score and resolve any disagreement with the owner's 30 hand checks. Complete the review checklist for both branches.
- [ ] With the merged runner and grader, change one factor at a time and compare before-and-after scores on the same bank.
- [ ] Run three or four models with the same data, questions, tools and instructions. Save their versions and costs for the scoreboard.

## Wave 4 — Report and ship

- [ ] [07 Reporting and nightly runs](specs/07-reporting.md) · `feat/reporting` · Store results, export the Power BI tables and scoreboard, and schedule the [nightly run](architecture.md#nightly-run).
- [ ] The owner builds the Power BI report in `dashboard/` and writes `README.md` from the exports. Include the KPI, agent, failure, metric accuracy, history and data health pages.
- [ ] Gate 4 · Confirm that the scoreboard shows accuracy, cost per correct answer and median time by model. Demonstrate a next-morning alert after a controlled metric regression. Complete the review checklist for Reporting.
- [ ] Follow the remaining [build order](spec.md#build-order) and verify a second dataset works with configuration changes only.
- [ ] Release · Publish the scoreboard, README, two-minute demo and write-up after a fresh clone can reproduce the scoreboard.
