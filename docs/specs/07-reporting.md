# 07 · Reporting and nightly runs

Wave 4 · `feat/reporting` · Start after Gate 3.

**Goal** — Preserve a history of graded answers, refresh the Power BI tables and model scoreboard, and alert the owner when quality or accuracy drops.

**Ownership** — `src/groundtruth/reporting/` and its matching tests in `tests/reporting/`. The [thread plan](../spec.md#thread-plan) also assigns this worker `.github/workflows/` for CI and the nightly job. The owner builds `dashboard/` and writes `README.md`.

## Reads and writes

- Read the [reporting contract](../contracts.md#reporting-and-nightly-runs), [Power BI model](../spec.md#power-bi-in-groundtruth) and [nightly sequence](../architecture.md#nightly-run).
- Use the run's saved metadata, bank, checks and graded answers, the shared metric definitions and checked raw data for the KPI table. Preserve the run's recorded versions and rates. Keep planted experiments distinct from clean baselines.
- Read `config/reporting.yaml` for the alert margin and destination and the nightly models and results branch.
- Write `results/groundtruth.duckdb`, the eight contracted CSVs under `results/exports/` and the separate `results/scoreboard.csv`. Send check-failure and accuracy-drop alerts through the configured destination. Keep credentials in the environment.

## Public interface

Expose both functions from `groundtruth.reporting`.

| Signature | Behavior |
|---|---|
| `export(run_id: str) -> Path` | Store the run once, refresh the CSVs and scoreboard, and return the export directory. |
| `alert_if_drop(run_id: str) -> bool` | Compare per-model accuracy with the previous completed run and return whether a drop alert was sent. |

## Tests to write first

1. Export two fixture runs, then export one again. Verify one fact row per run, model and question, all eight labels, valid dimension joins, chronological run numbers and no duplication or history loss on a dataset rebuild.
2. Check the CSV headers, types and drill-through fields, including question, SQL, response and label. Recompute a product-month KPI with `compute`. Do not average monthly ratios to reconstruct annual KPIs.
3. Verify accuracy overall and by type, correct decline and unsupported claim rates, consistency over three repeats, total cost per correct answer, median seconds and judge agreement against hand labels. Check zero correct answers and absent baselines.
4. Test no alert for the first run, unchanged accuracy or a drop equal to the margin. For a greater drop verify the model, magnitude and most common new failure label. Use a fake destination during automated tests. A failed load check must name the check and stop before the runner.
5. Exercise `.github/workflows/nightly.yml` with fixtures. Load and check data, run every configured model through MCP on the same bank, grade, export and compare. Preserve earlier completed results across CI jobs. Verify a failed or partial run cannot replace the baseline. Confirm `.github/workflows/tests.yml` runs the offline suite on pull requests.

Run `python -m pytest tests/reporting`. For the release check, use an isolated copy of a metric definition and keep the verified answer key fixed. Demonstrate that the intentional regression produces a next-morning alert, then restore the clean setup. Leave the lead-owned catalog untouched.

**Done when** — A metric broken on purpose triggers an alert the next morning
