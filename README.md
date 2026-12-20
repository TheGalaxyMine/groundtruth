# GroundTruth

GroundTruth tests how accurately AI agents answer business questions when their only access to the data is the same four read-only MCP tools. It checks every answer against a SQL answer key, labels each miss, and tracks accuracy, time and cost across runs.

| 94.3% accuracy | $0.007 per correct answer | 137 of 137 planted data errors caught |
|:---:|:---:|:---:|
| 217 of 230 questions in run `2026-12-18-04` | answering cost with `gemini-3.5-flash-lite` | every seeded error flagged by ID |

**Scoreboard** (`results/scoreboard.csv`, written by `python -m groundtruth.reporting export`)

| Run | Model | Accuracy | Cost per correct answer | Median time per answer | Most common miss |
|---|---|---:|---:|---:|---|
| `2026-12-18-04` | `gemini` (`gemini-3.5-flash-lite`) | 94.35% | $0.0073 | 5.28 s | Wrong metric |

The data is a simulated year (2025) of operations for Mesquite Supply Co., a fictional Texas distributor: orders, shipments, daily inventory and purchase orders. See the [dataset guide](data/README.md).

## How it works

```mermaid
flowchart LR
    raw["data/raw/<br/>2025 CSVs"] --> data["Data layer<br/>DuckDB + quality checks"]
    catalog["config/metrics.yaml<br/>10 shared metrics"] --> metrics["Metric definitions"]
    data --> bank["Test bank<br/>230 questions<br/>SQL answer keys"]
    metrics --> bank
    data --> mcp["MCP server<br/>4 read-only tools"]
    metrics --> mcp
    bank -->|"question text only"| runner["Runner"]
    runner <-->|"prompt and replies"| model["AI model<br/>(config/models.yaml)"]
    runner <-->|"tool calls"| mcp
    runner --> runs[("results/runs/RUN_ID<br/>answers, queries, cost")]
    runs --> grader["Grader<br/>SQL key + LLM judge<br/>8 failure labels"]
    bank -->|"answer key"| grader
    grader --> reporting["Reporting<br/>Power BI exports,<br/>scoreboard, alerts"]
```

- **Same tools for every agent.** The MCP server exposes `list_metrics`, `get_metric`, `describe_table` and `run_query`. Queries are read-only and bounded, and every call is logged.
- **Keys from SQL, never from people.** Every answer key is computed in SQL on data that passed the quality checks, and no key is ever sent to the agent.
- **Every miss gets one label.** A miss is labeled as one of eight failure types, such as Wrong metric, Misread question or Should have declined. A different model from the one answering judges each explanation, so no model grades itself.
- **Runs stay comparable.** Each run saves its question bank, prompt, check report, model versions and token rates.

Component details: [blueprint](docs/architecture.md) · [contracts](docs/contracts.md) · [metric catalog](config/metrics.yaml)

## Run it

```sh
python -m pip install -e '.[test]'                # Python 3.11+
python -m pytest                                  # 1,160 offline tests, no API calls
python -m groundtruth.reporting nightly --local   # full pipeline, paid: needs GEMINI_API_KEY
```

The last command runs the whole pipeline:
1. Loads and checks the data.
2. Fixes the question bank.
3. Asks every question through the MCP server.
4. Grades the answers.
5. Exports the Power BI tables.
6. Compares the result with the previous run.

One full run of the bank cost $1.58 to answer, and judging adds an estimated $0.60–2.50. The stages can also run one at a time with the [commands in CLAUDE.md](CLAUDE.md#commands).

## Results

In run `2026-12-18-04`, `gemini-3.5-flash-lite` answered all 230 questions in 27 minutes with 1,912 tool calls. `gemini-3.8-flash` judged the explanations.

| Question type | Correct |
|---|---:|
| Single metric | 200 / 206 (97.1%) |
| Multi-step | 11 / 14 (78.6%) |
| Vague | 3 / 4 (75.0%) |
| Unanswerable (should decline) | 3 / 6 (50.0%) |
| **All** | **217 / 230 (94.3%)** |

- **The 13 misses:** Wrong metric 5, Misread question 4, Should have declined 3, Unsupported claim 1. None was Unclear definition or Bad data, so every miss was the agent's own. 4 of the 13 are borderline grading calls: two rounding slips, a renamed column and a missing explanation.
- **Hardest metric:** cost per unit, 18 of 21 correct. The data has two `unit_cost` columns, the standard cost and the price paid on each purchase order. The agent picked the wrong one or left out freight.
- **The KPIs match the source.** The shared metric catalog reproduces the dataset's six published 2025 KPIs: stockout rate 2.54%, order fill rate 97.75%, supplier lead time 10.34 days, on-time delivery 90.77%, cost per unit $24.68 and inventory turnover 13.52.
- **Judge check:** an independent Claude labeler agreed with the judge on 30 of 30 hand-written answers. That is agreement between two models. The owner's own labels, a human check, are still to come.

Every miss, the per-metric breakdown and a command to reproduce each number: [docs/results.md](docs/results.md).

## Experiment: a decline rule in the prompt

Three of the misses came from answering questions the data can't answer, for example by treating missing refunds as zero. One paragraph was added to the agent instructions telling it to answer "Cannot be determined" when the tables don't hold the data it needs. Then the full bank was rerun with everything else identical.

| | Before (`2026-12-18-04`) | After (`2026-12-19`) |
|---|---:|---:|
| All questions | 217 / 230 | 217 / 230 |
| Unanswerable | 3 / 6 | 4 / 6 |
| Answering cost | $1.58 | $1.72 |

The rule fixed 2 of the 3 misses it targeted but not the third, and one correct decline lost its explanation. Meanwhile, 11 unrelated answers flipped between the two runs, 5 better and 6 worse. One run per prompt therefore can't show a real effect, so the rule was not adopted. Repeat runs on the 30 hand-written questions are set up but haven't run yet.

## How it was built

GroundTruth was built with Claude Code:
- A lead thread wrote the [contracts](docs/contracts.md) and worker specs.
- Seven worker threads each built one component test-first, in their own git worktree and branch.
- A separate reviewer thread read every change.
- The owner reviewed and merged each pull request after CI passed on Python 3.11 and 3.12.

The record so far:
- 18 pull requests through Wave 4 and 1,160 tests on `main`.
- At least 35 review findings fixed before merge.
- The first live run caught two defects the offline tests had missed: empty final answers after the tool budget ran out (fixed in #10), and malformed reply JSON that hid a correct answer (fixed in #11).

The [plan](docs/plan.md) tracks each wave and gate. The [decision log](docs/decisions.md) records why each choice was made.

## What's next

- Run the repeat trials that would measure the decline rule.
- Turn on the nightly job by adding the `GEMINI_API_KEY` repository secret, then show an alert after a deliberately broken metric.
- Build the Power BI report from `results/exports/`.
- Replace the model-written hand labels with the owner's own, for a human check on the judge.
- Run more models (only a Gemini key is available today) and a second dataset with configuration changes only.

## Repository map

| Path | Contents |
|---|---|
| `src/groundtruth/` | One package per component: `data`, `metrics`, `mcp_server`, `testbank`, `runner`, `grader`, `reporting` |
| `tests/` | One test folder per component |
| `config/` | Metric catalog, models and token rates, agent instructions, reporting settings |
| `data/` | The 2025 dataset, a copy with planted errors, and the [dataset guide](data/README.md) |
| `questions/` | Hand-written questions (the generated bank and its answer key stay out of git) |
| `docs/` | Blueprint, contracts, specs, plan, decision log and [results](docs/results.md) |
