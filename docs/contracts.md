# GroundTruth contracts

The seven components share the files and public functions below. Paths start at the repository root. The [blueprint](architecture.md) sets the flow, the [project spec](spec.md) sets the failure labels, and the [dataset guide](../data/README.md) defines the business calculations. Use the clean data for answer keys, including when an agent is tested on damaged data.

## Public Python interfaces

Import from `groundtruth.<component>`. Each named record below is a dictionary with the documented fields. `Path` is `pathlib.Path`. `Mapping` and `Sequence` are from `collections.abc`. Functions return only after their files are complete. Raise an error on an invalid input or failed write. Never publish a partial file as a successful run.

| Package | Signature | Effect |
|---|---|---|
| `data` | `load_dataset(name: str) -> Path` | Replace the active dataset, run the checks and return the database path. Preserve evidence of failed checks. |
| `data` | `run_checks() -> CheckReport` | Recheck the active tables, write the check report and return that report. |
| `metrics` | `list_metrics() -> list[MetricSummary]` | Return catalog entries in file order. |
| `metrics` | `get_metric(id: str) -> Metric` | Return the complete definition, including SQL. |
| `metrics` | `compute(id: str, filters: Mapping[str, str]) -> float \| None` | Evaluate one slice of the active dataset. |
| `mcp_server` | `list_metrics() -> list[MetricSummary]` | Expose the same catalog through MCP. |
| `mcp_server` | `get_metric(id: str) -> Metric` | Fetch one shared definition. |
| `mcp_server` | `describe_table(table: str) -> TableDescription` | Describe one loaded business table. |
| `mcp_server` | `run_query(sql: str) -> QueryResult` | Execute one bounded read-only query. |
| `testbank` | `build_testbank() -> Path` | Build and return the path to `questions/generated/questions.jsonl`. |
| `runner` | `run(models: Sequence[str], questions: Path) -> str` | Take model IDs and a bank path, write the run files and return `run_id`. |
| `grader` | `grade(run_id: str) -> Path` | Grade the run against its saved bank and return the path to `graded.jsonl`. |
| `grader` | `compare_hand_labels(run_id: str) -> Path` | Compare the owner's hand labels with the graded run and return the path to `agreement.json`. |
| `reporting` | `export(run_id: str) -> Path` | Store graded answers, refresh exports and the scoreboard, and return `results/exports/`. |
| `reporting` | `alert_if_drop(run_id: str) -> bool` | Compare with the previous completed run. Return true if a drop alert was sent. |

## Datasets and checks

[config/datasets.yaml](../config/datasets.yaml) is a mapping with the following fields.

| Field | Type | Meaning |
|---|---|---|
| `default` | string | A key in `datasets`. Use `raw` for the clean build. |
| `database`, `check_report` | string paths | Active DuckDB file and JSON check report. |
| `datasets` | mapping from name to entry | `raw` and `planted_bugs` select separate CSV directories. |
| `datasets.<name>.path`, `version` | strings | Directory and reproducible version of that input. |
| `datasets.<name>.manifest` | optional string path | Expected failures for test assertions only. Checks must discover violations from data. |

Load each CSV as a table with its filename stem. Retain IDs as strings, calendar fields as dates, counts as integers and money as numeric dollars. Preserve nulls, duplicate rows and invalid keys for inspection. Replace the dataset on reload. The table keys below describe valid data, so imposing them before checking would hide damaged rows.

| Table | Key | Clean rows |
|---|---|---:|
| `warehouses` | `warehouse_id` | 2 |
| `suppliers` | `supplier_id` | 6 |
| `products` | `product_id` | 30 |
| `customers` | `customer_id` | 160 |
| `inventory_policy` | `warehouse_id, product_id` | 60 |
| `inventory_daily` | `date, warehouse_id, product_id` | 21,900 |
| `orders` | `order_id` | 7,138 |
| `order_lines` | `order_line_id` | 13,551 |
| `purchase_orders` | `po_id` | 526 |

`CheckReport` at `data/checks.json` has `dataset: str`, `version: str`, `checked_at: str` (UTC timestamp), `passed: bool` and `checks: list[Check]`. Each `Check` has `check: str`, `table: str` (stem), `ids: list[str]` (distinct offending keys), `count: int` equal to the length of `ids`, and `message: str`. Include passing checks with empty lists. Join composite keys in the order above with `|`, for example `2025-04-09|W01|P026`. Use the manifest's `bug` names for its seven checks. Other checks may report the same row for a different reason.

`passed` is true exactly when every check passes. A failed quality check produces a readable report. Nightly processing stops and alerts with the failing check names before any model calls. For a manual experiment, build the bank on checked `raw` data first, then explicitly load `planted_bugs` and run against the saved clean bank. Only that dataset permits a manual run with a failed report. Restore `raw` afterward.

## Metric definitions

[config/metrics.yaml](../config/metrics.yaml) is a sequence of `Metric` records. A `MetricSummary` contains only `id`, `name` and `description`, all strings. Each `id` is unique, stable and in snake case. The full record adds a `unit` (`fraction`, `days`, `usd` or `turns`), `grain` (list of source keys at the calculation grain), `filters` (list of allowed public keys) and `sql` (one DuckDB query). This is one complete entry.

```yaml
- id: stockout_rate
  name: Stockout rate
  description: Share of product-warehouse-days with zero units on hand at the end of the day.
  unit: fraction
  grain: [date, warehouse_id, product_id]
  filters: [product, warehouse, supplier, category, month]
  sql: |
    SELECT AVG(CASE WHEN i.on_hand_units = 0 THEN 1 ELSE 0 END) AS stockout_rate
    FROM inventory_daily AS i
    JOIN products AS p USING (product_id)
    WHERE TRUE /* filters:date */
```

Each query runs unchanged for `{}` and returns one row with one column named after the metric. Compute over all matching observations before dividing. Return `None` for SQL `NULL`, including an empty input or zero denominator. Preserve full precision. A fraction of `0.0254` displays as `2.54%`. Grain describes what is counted or aggregated. For turnover the numerator spans the selected order lines and the denominator averages **daily totals** over the same slice.

Both MCP catalog tools expose descriptions to the answering model. Describe the calculation and relevant alternatives without including benchmark answers. Keep known values in the dataset guide and test expectations.

| Filter | Value | Column or rule |
|---|---|---|
| `product` | `P009` | `product_id` |
| `warehouse` | `W01` | `warehouse_id` |
| `supplier` | `S03` | `supplier_id` from purchase orders for POs and from products otherwise |
| `category` | `Electrical` | `category` from products |
| `month` | `2025-03` | Calendar month on the date column named in the SQL marker |

Use exact IDs and category strings. Combine supplied filters with AND and leave omitted dimensions unrestricted. Reject unknown metric IDs, unlisted keys and malformed months. A valid slice with no observations is distinct from an unknown metric.

In trusted metric SQL, replace each `/* filters:column */` with zero or more `AND` predicates **before** aggregation. Use the unqualified column names `product_id`, `warehouse_id`, `supplier_id` and `category`, plus the date column in the marker. The `USING` joins keep these names unambiguous. Bind values as DuckDB parameters. For March 2025, bind `2025-03-01` and `2025-04-01` to `AND date >= ? AND date < ?`. Repeat the bindings at every marker in SQL order. Never substitute user strings into SQL.

- `date` selects inventory snapshots. Days of supply uses `inventory_daily.units_shipped` over the same calendar days, including zero-shipment days.
- `order_date` selects customer orders, including December orders delivered in January. Turnover applies this month to cost of goods sold and the same month to inventory `date`.
- `received_date` selects received purchase orders. Open POs are excluded even when month is omitted.

## Models and costs

[config/models.yaml](../config/models.yaml) contains `models` (a sequence) and `judge_models` (ordered list of model IDs). Each model has the following fields.

| Field | Type | Meaning |
|---|---|---|
| `id` | unique string | Local ID used by `run`, answers and reports. |
| `provider` | string | `anthropic`, `openai`, `google` or `ollama`. |
| `model` | string | Provider model ID or local tag. Record the resolved version when available. |
| `api_key_env` | string or null | Name of an environment variable for a hosted model. Local Ollama uses null. |
| `base_url` | optional string | Local Ollama endpoint. |
| `input_usd_per_million`, `output_usd_per_million` | nonnegative numbers | Standard text token rates used for comparable estimates. Zero denotes no API charge for local inference. |

Resolve credentials only for selected providers. Never persist their values. Estimate answer cost as `(tokens_in × input_rate + tokens_out × output_rate) / 1,000,000` over all model turns. The estimate excludes cache discounts, judge usage and local hardware costs. Select the first configured judge distinct from the responding model and record its ID. A missing required key or unavailable judge is a run error.

## MCP tools

Serve exactly these four tools using the official Python SDK. Inputs are JSON objects. All four are read-only. Return structured results and report rejected requests as MCP tool errors, never as successful empty results.

| Tool | Input | Success output |
|---|---|---|
| `list_metrics` | `{}` | Array of `MetricSummary` objects. |
| `get_metric` | `{"id":"stockout_rate"}` | One complete `Metric`, including grain, filters and executable SQL. |
| `describe_table` | `{"table":"inventory_daily"}` | `TableDescription` with `table: str` and `columns`, an ordered list of `{name: str, type: str, description: str}`. Restrict names to the loaded dataset. |
| `run_query` | `{"sql":"SELECT product_id FROM products ORDER BY product_id"}` | `QueryResult` with `columns: list[str]`, `rows` as arrays in column order, and `truncated: bool`. |

Use a read-only database connection restricted to the loaded business tables. Permit one `SELECT`, including a read-only `WITH … SELECT`. Reject writes, multiple statements, access to files or networks, extension loading and configuration changes. Return at most **1,000 rows** and set `truncated` when more rows exist. Report a result whose JSON encoding exceeds **1 MiB** as an error that asks for fewer columns or an aggregate. Cancel execution at **10 seconds** and report a timeout. Dates are ISO strings, nulls are JSON nulls and numbers are finite.

For a runner session, start `python -m groundtruth.mcp_server` over stdio for one question and model. The runner sets `GROUNDTRUTH_RUN_ID`, `GROUNDTRUTH_QUESTION_ID` and `GROUNDTRUTH_MODEL_ID` in the server process environment. These identifiers are session metadata, outside the four tool inputs. Standalone clients omit all three.

Log one JSON line per call, including errors and timeouts, with `run_id`, `question_id`, `model_id`, `agent`, `tool`, `input`, `started_at` (UTC), `elapsed_ms` (nonnegative number), `status` (`ok`, `error` or `timeout`) and `error` (message or null). Use `results/runs/<date>/tool_calls.jsonl` in a run. Standalone clients use `results/mcp_calls.jsonl` with null run identifiers. Exclude secrets from all logs.

## Questions and answer keys

Use UTF-8 and one complete JSON object per line for every JSONL file. The examples here are expanded for readability. `questions/generated/questions.jsonl` contains one record per unique `question_id`. The following example uses the March 2025 records for Dallas and the Power Strip 6-Outlet.

```json
{
  "question_id": "q-0001",
  "text": "What was the stockout rate for P009 at W01 in March 2025?",
  "metric_id": "stockout_rate",
  "filters": {
    "product": "P009",
    "warehouse": "W01",
    "month": "2025-03"
  },
  "type": "single_metric",
  "difficulty": "easy",
  "answer": {
    "value": 0.0967741935483871,
    "tolerance": 0.0001
  },
  "answerable": true
}
```

| Fields | Required meaning |
|---|---|
| `question_id`, `text` | Stable nonempty string ID and the question shown to the agent. Change the ID if the question's meaning changes. |
| `metric_id`, `filters` | Primary metric ID or null when none applies, plus a mapping of filter names to string values. Use `{}` when unrestricted. |
| `type`, `difficulty` | One of `single_metric`, `multi_step`, `vague`, `unanswerable` and one of `easy`, `medium`, `hard`, respectively. |
| `answerable`, `answer` | Boolean and a SQL-derived scalar or table key. For `unanswerable` use false and null. The expected response is a decline. |

A scalar key is `{value: number, tolerance: number}`. A table key is `{columns: list[str], rows: list[list[cell]], tolerance: number}` with distinct ordered column names and fixed-width rows. A cell is a JSON number, string, boolean or null. Order table keys deterministically in SQL. Tolerance is absolute, nonnegative and in the metric's unit. No hand-entered answers. Skip undefined numeric slices during generation.

`questions/handwritten.yaml` is a sequence of the same question fields except `answer`. For answerable cases supply `tolerance` and either a metric with filters or `sql` for a multi-step calculation or ordered table. For declines omit both SQL and tolerance. Build all keys on checked `raw` data and exclude authoring SQL from the published bank. Only the question text and common instructions go to the model. Keep keys, tags and expected answerability private.

## Runs and answers

`results/runs/<date>/` is one run directory. Use the UTC date `YYYY-MM-DD` as `run_id` and directory name. Append `-02`, `-03` and so on for further runs that day. Never overwrite a prior run. Save the exact `questions.jsonl`, `checks.json` and `prompt.md` used for this run. Keep `run.json` with `run_id`, `started_at` (UTC), `dataset`, `dataset_version`, `prompt_version`, `metrics_version`, `models` (selected model records with their resolved versions when available), `status` (`running`, `complete` or `incomplete`), `completed_at` (UTC or null), `questions_sha256` and `limits` (the budgets below). `prompt_version`, `metrics_version` and `questions_sha256` are lowercase SHA-256 hex digests of the bytes of `config/prompt.md`, `config/metrics.yaml` and the saved bank. `run` may take a keyword-only `max_workers` that defaults to 1.

`answers.jsonl` contains exactly one answer for each `(run_id, question_id, model_id)`. Reference IDs must resolve within the run. Usage numbers below illustrate the format.

```json
{
  "run_id": "2026-12-13",
  "question_id": "q-0001",
  "model_id": "claude",
  "final_answer": "9.68%",
  "explanation": "P009 ended 3 of 31 March days at W01 with zero stock.",
  "queries_run": [
    "SELECT AVG(CASE WHEN on_hand_units = 0 THEN 1 ELSE 0 END) FROM inventory_daily WHERE product_id = 'P009' AND warehouse_id = 'W01' AND date >= DATE '2025-03-01' AND date < DATE '2025-04-01'"
  ],
  "tool_calls": 3,
  "tokens_in": 2100,
  "tokens_out": 180,
  "seconds": 4.2,
  "cost_usd": 0.006
}
```

- The three IDs, `final_answer` and `explanation` are strings. Preserve the model's final text, including a decline. For tables request a JSON object with `columns` and `rows` in the final answer string.
- `queries_run` is the ordered list of SQL strings attempted through `run_query`. `tool_calls` counts all calls, including failures, from the corresponding trace.
- `tool_calls`, `tokens_in` and `tokens_out` are nonnegative integers. `seconds` is elapsed wall time and `cost_usd` is the unrounded estimate, both nonnegative numbers.
- A missing provider response is an incomplete run. Preserve its trace and surface the error. Do not score it as a decline or invent a failure label.

[config/prompt.md](../config/prompt.md) holds the common instructions. Send its text unchanged as the system instructions and the question `text` as the only user content, apart from the tool-budget reminder below. It asks the model to end with one JSON object, `{"final_answer": str, "explanation": str}`. Parse the last JSON object in the final reply that has a `final_answer` key, allowing a code fence. Store a field that holds a number, table object or other JSON value as its compact JSON text. When no such object exists, store the full final text in both fields. Store empty strings when the model gave no final text. These are completed answers, not provider errors. When a turn stops for any reason other than a normal end or a tool call, such as an output limit, a refusal or a malformed function call, add an `error` step naming the reason to the transcript.

Run each question and model in a fresh `python -m groundtruth.mcp_server` process with the client name `groundtruth-runner`, the project root as working directory, the three session variables set and every provider credential removed. Allow 20 model-requested tool calls per question, then request the final answer once with tools disabled. If that reply has no text, add one user message saying the tool budget is used and asking for the final JSON object, and request once more with tools disabled. Retry a busy `run_query` error up to three times, two seconds apart, before returning it to the model. Each attempt is logged and counted in `tool_calls`. Retry rate limits, server errors and network timeouts with exponential backoff, up to five attempts.

Each `run.json` model record lists `resolved_versions`, the distinct versions the provider reported. `completed_at` stays null unless the run is complete. `limits` also records the per-request output cap, provider and tool timeouts, backoff and the Ollama context size, because they affect comparisons. The runner recognizes a busy refusal by the `Server busy` prefix of the MCP error, so that wording is part of this contract. `queries_run` includes busy retries because each attempt is in the trace. A tool call whose arguments are not a JSON object is never sent to the server. It counts toward the 20-call budget but not toward `tool_calls`. `seconds` runs from the first model request to the final reply. With more than one worker, answers follow completion order.

A provider failure after retries leaves that pair without an answer. Append `{run_id, question_id, model_id, error, failed_at}` to `errors.jsonl`, finish the remaining pairs, set `status` to `incomplete` and raise an error naming the run. Stop at once for authentication, permission or billing errors, an unknown provider model, a missing credential, an MCP server that fails to start or lists unexpected tools, or an internal error. A non-retryable request error or a trace that disagrees with the transcript fails only that pair. Ctrl-C marks the run incomplete and raises `RunInterrupted`, a `KeyboardInterrupt` carrying the run ID. `python -m groundtruth.runner` exits 0 for a complete run, 1 for an incomplete run, 2 when it refuses to start and 130 when interrupted.

`transcripts.jsonl` holds one record per attempted pair, `{run_id, question_id, model_id, steps}`. Each step is an object whose `type` is `assistant` with `text`, `tool_call` with `tool`, `input`, `status` (`ok` or `error`), `output` (cut to 20,000 characters) and `truncated`, or `error` with `message`. Exclude hidden reasoning, credentials and private bank fields. The MCP log records only inputs, so the judge reads the tool outputs the agent saw from this file.

## Graded results

`results/runs/<date>/graded.jsonl` contains the original answer fields plus the fields below, one row per answer with the same key. Look up the expected answer by `question_id` in the run's saved bank. Grade only a run whose `status` is `complete`, whose saved bank matches `questions_sha256` and whose answers cover every saved question for every run model exactly once.

```json
{
  "run_id": "2026-12-13",
  "question_id": "q-0001",
  "model_id": "claude",
  "final_answer": "9.68%",
  "explanation": "P009 ended 3 of 31 March days at W01 with zero stock.",
  "queries_run": [
    "SELECT AVG(CASE WHEN on_hand_units = 0 THEN 1 ELSE 0 END) FROM inventory_daily WHERE product_id = 'P009' AND warehouse_id = 'W01' AND date >= DATE '2025-03-01' AND date < DATE '2025-04-01'"
  ],
  "tool_calls": 3,
  "tokens_in": 2100,
  "tokens_out": 180,
  "seconds": 4.2,
  "cost_usd": 0.006,
  "is_correct": true,
  "value_found": 0.0968,
  "judge_id": "gpt",
  "judge_score": 4,
  "failure_label": null,
  "grader_notes": ""
}
```

| Added field | Type and rule |
|---|---|
| `is_correct` | Boolean. Require a matching value, table or appropriate decline and a supported explanation. |
| `value_found` | Normalized number, table object with `columns` and `rows`, or null for a decline or unparseable value. |
| `judge_id`, `judge_score` | Judge model ID and integer explanation score from 0 through 4 under the [fixed rubric](specs/06-grader.md#fixed-explanation-rubric). A supported explanation scores at least 3. |
| `failure_label` | Null exactly when correct. Every miss has exactly one of the eight case-sensitive strings below. |
| `grader_notes` | String with the evidence for a miss. On a correct row it holds the judge's reason. |

Normalize explicit percentages to fractions and parse currency in dollars. When a reply object is malformed JSON, recover its last `final_answer` string, number or valid table field and parse that. Never guess beyond it. Accept a numeric answer when `abs(found - expected) <= tolerance`. Compare table shape, column order and row order before checking each cell. Apply tolerance only to numeric cells and compare all others exactly. Never treat a missing number as evidence of a decline.

| Permitted label | Evidence | Fix belongs in |
|---|---|---|
| Misread question | Answered a different question or period | Agent instructions |
| Wrong metric | Chose a different calculation from the shared metric | Agent instructions |
| Bad query logic | Used an incorrect join, filter or grouping | Agent instructions or schema hints |
| Made-up field | Referenced a nonexistent column or table | Schema descriptions |
| Unsupported claim | Made an assertion the evidence does not support | Agent instructions |
| Should have declined | Gave an answer to an unanswerable question | Agent instructions |
| Unclear definition | The wording genuinely allows competing definitions | Metric definitions |
| Bad data | The correct calculation on damaged rows explains the miss | Data pipeline |

Offer `Unclear definition` only for questions tagged `vague`, because every other question states its definition. A reply to an unanswerable question that does not decline, including silence, is `Should have declined`. For every decline on an unanswerable question, the judge decides whether the final answer or explanation estimates the requested value or treats missing data as zero, which is also `Should have declined`. On an answerable question, a decline phrase used as a caveat next to a value does not hide that value. A matching value or expected decline whose explanation scores below 3 is `Unsupported claim`. Offer `Bad data` only when the run's saved checks failed on a table the metric reads, the failing IDs fall within the question's scope, the transcript shows the reported value came from one of the agent's own query results, and the judge chooses it. Compare table column names after trimming and ignoring case. Refuse a run with a non-empty `errors.jsonl`. When the current catalog's hash differs from `metrics_version`, leave the shared definition out of the judge request and say so in the notes. A judge reply outside the requested schema or permitted labels stops grading. `grade` may take keyword-only `judge`, a replacement judge for tests, and `workers`, the number of concurrent judge calls.

For the judge-agreement check, the owner writes `results/runs/<run_id>/hand_labels.jsonl` with `question_id`, `model_id`, `is_correct`, `failure_label` (null exactly when correct) and `notes`. `compare_hand_labels` writes `agreement.json` in the same directory with the labeled count, agreement on correctness and on labels, and every disagreement with both verdicts and the grader's evidence. Gate 3 labels the answers to the 30 hand-written questions for one model.

Known limits: token spend on a pair that later fails, or on requests still in flight after a fatal stop, is not recorded. Ollama's input count leaves out prompt tokens reused from its cache. The runner permits a failed check report whenever `planted_bugs` is the active dataset, so nightly runs must reload `raw` first.

## Reporting and nightly runs

Store the graded rows in `results/groundtruth.duckdb` as `fact_answers` keyed by the three IDs. Keep history across dataset reloads. Re-exporting a run must not duplicate answers. Write UTF-8 CSVs with headers to `results/exports/`. Use ISO dates, decimal fractions for rates and empty fields for nulls. Encode nested fields as JSON.

| Export | Grain and essential fields |
|---|---|
| `fact_answers.csv` | One graded result per run, question and model, plus the question's `metric_id`. |
| `fact_kpi.csv` | One clean value per `metric_id`, `product_id` and calendar `month` using the shared definitions. |
| `dim_metric.csv` | One per metric ID with name, description, grain, filters, unit and SQL. |
| `dim_question.csv` | One per question ID with text, type, difficulty, filters, metric ID, answerability and key. |
| `dim_model.csv` | One per configured model ID with provider, model version and token rates. |
| `dim_run.csv` | One per run ID with chronological `run_number`, UTC date, dataset, model, metric and prompt versions. |
| `dim_failure_label.csv` | One per label above with the corresponding fix owner. |
| `checks.csv` | One per run, check and table with count, offending IDs and message. |

Exports may add columns beyond the essential fields. `fact_kpi.level` is `product_month`, `product_total`, `month_total` or `total`, and an empty `product_id` or `month` means all. `month` is the first day of the month as an ISO date, and subtotals are computed from the shared definition, never averaged. `dim_run` adds `kind` (baseline, incomplete or regression) and `baseline_number`. `fact_answers` adds `hand_is_correct` and `hand_failure_label` from the owner's hand labels. The scorecard measures, including consistency over three same-day repeats and judge agreement, live in the `scorecard` table of `results/groundtruth.duckdb`. Power BI computes them from `fact_answers`.

Write `results/scoreboard.csv` with `run_id, model_id, accuracy, cost_per_correct_usd, median_seconds, most_common_failure_label`, one row per clean baseline run and model. Use all completed answers per model, sum cost over all its answers and divide by its correct count. Leave an undefined ratio null. Compare each model's accuracy with its previous completed clean run on the same dataset and bank (`questions_sha256`). A different bank means no baseline. Alert only for a drop strictly greater than the configured absolute margin. Include model, drop and most common new failure label. No previous run means no drop alert.

Nightly order is load and check, run the same bank through MCP, grade, export, then compare. Stop on a failed check and alert with the check names. Power BI reads the resulting files on refresh.

[config/reporting.yaml](../config/reporting.yaml) sets the alert `margin`, the alert `destination` (`github_issue` or `file`) and the nightly `models` and `results_branch`. A `github_issue` alert opens one issue in this repository through `GITHUB_TOKEN`. Outside GitHub Actions, or without a token, alerts fall back to appending a JSON line to `results/alerts.jsonl`. Alerts never include credentials.

The nightly job keeps results history on the orphan `nightly-results` branch, never on `main`: the results database, exports, scoreboard, alerts and completed run directories. It restores that branch first and pushes back only after a complete run is graded and exported, so a failed or incomplete run cannot replace the baseline. An incomplete run may be saved only as `results/runs/<run_id>.incomplete.tar.gz`, and the nightly rebuild exports only complete archives, so it never becomes a baseline. The branch stores each completed run as one deterministic compressed archive, `results/runs/<run_id>.tar.gz`, plus the CSVs, the scoreboard, the alerts and the fixed bank (`results/bank/questions.jsonl` with its SHA-256 in `bank.json`). It does not version `results/groundtruth.duckdb`: each night rebuilds it by re-exporting the stored runs. `results/runs/manifest.json` records each archive's SHA-256 and size, and `results/size_alerts.json` remembers the last size step announced for each file. A restore verifies every archive's full gzip stream against the manifest and refuses symbolic links, submodules and paths outside `results/` before any model call. A push is refused for any file over 95 MB, with a `publish_refused` alert. The first time a published file passes 50 MB, and at each further 10 MB, a `size_warning` alert is sent. If the rebuilt exports would pass 90 MB, a `size_limit` alert stops the night before any model call, so the job never pays for a run it cannot save. That alert repeats on each night the job stops. If an alert cannot be delivered as a GitHub issue, its line is still saved in `results/alerts.jsonl` and the job fails. Without the `GEMINI_API_KEY` repository secret the job ends successfully with a notice and spends nothing. Each night uses a fixed, verified bank, so the answer key never follows an edited catalog. For the Gate 4 demonstration, a manual run can break one metric's definition in the job's working copy only, after the bank is fixed. That run is recorded as a regression experiment, separate from clean baselines: `run.json` gains an optional `experiment` object `{kind: "regression", metric_id, note}`, which the grader ignores. A scheduled night breaks a metric only through the repository variable `NIGHTLY_BREAK_METRIC` written as `<metric_id>@<YYYY-MM-DD>`, on that UTC date. Manual runs use only their own input.
