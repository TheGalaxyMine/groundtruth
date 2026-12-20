# GroundTruth

**Grading AI agents on business data, so cheaper does not mean worse.**

Companies are putting AI agents on their business data to answer questions about sales, stock and suppliers. The answers sound confident. Usually nobody can say how often they are right, or what each correct answer costs.

### What I built

- **230 business questions with answer keys computed in SQL**, over a simulated year of a Texas distributor's orders, shipments, stock and purchasing. The agent never sees the keys.
- **The same four read-only MCP tools for every agent.** It can look up metric definitions, inspect tables and run queries, but it can't change the data.
- **Every miss labeled by cause**, with one of eight labels such as Wrong metric, Misread question or Should have declined. A different model reviews the explanations, so no model grades itself.
- **Accuracy, cost and time tracked on every run**, so a new model, prompt or dataset shows up as a change in the numbers.

### The numbers

| 94.3% accuracy | $0.007 per correct answer | 137 of 137 | 1,160 tests |
|:---:|:---:|:---:|:---:|
| 217 of 230 questions, run `2026-12-18-04` | answering cost only, run `2026-12-18-04` | planted data errors caught, matched by ID | offline, no paid API calls |

So far that is one model, `gemini-3.5-flash-lite`, on one full run with the default prompt. Other models need their own API keys and haven't run yet.

### What it found

The hardest metric was cost per unit, with 18 of 21 right. The data has two columns named `unit_cost`: the standard cost on the product list and the price actually paid on each purchase order. The agent sometimes took the wrong one or left out freight, and the wrong figure looked just as reasonable: $12.65 instead of $13.12. None of the 13 misses came from bad data or a vague definition. Every one was the agent's own mistake.

### Why a company should care

A wrong answer from an agent looks exactly like a right one. Asked how many hours a product sat at zero stock, this agent said "72.00 hours", though the data only records one stock count per day. Grading against SQL catches misses like that before anyone acts on them, and pricing each correct answer lets a team try a cheaper model or prompt and see what it saves and what it breaks.

Built by **Samprith Mukkera**, UTD SysTech '28 · [linkedin.com/in/samprith-mukkera](https://www.linkedin.com/in/samprith-mukkera)

---

## How it works

The data is a simulated year (2025) of operations for Mesquite Supply Co., a fictional Texas distributor: orders, shipments, daily inventory and purchase orders. See the [dataset guide](data/README.md).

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
- **Every miss gets one label.** The final answer is checked against the SQL key, and a judge model other than the one answering scores the explanation. A miss gets exactly one of the eight failure labels in the [contracts](docs/contracts.md).
- **Runs stay comparable.** Each run saves its question bank, prompt, check report, model versions and token rates.

Component details: [blueprint](docs/architecture.md) · [contracts](docs/contracts.md) · [metric catalog](config/metrics.yaml)

## Results

In run `2026-12-18-04`, `gemini-3.5-flash-lite` answered all 230 questions in 27 minutes with 1,912 tool calls. `gemini-3.8-flash` judged the explanations. The scoreboard (`results/scoreboard.csv`, written by `python -m groundtruth.reporting export`) keeps one row per clean run:

| Run | Model | Accuracy | Cost per correct answer | Median time per answer | Most common miss |
|---|---|---:|---:|---:|---|
| `2026-12-18-04` | `gemini` (`gemini-3.5-flash-lite`) | 94.35% | $0.0073 | 5.28 s | Wrong metric |

By question type:

| Question type | Correct |
|---|---:|
| Single metric | 200 / 206 (97.1%) |
| Multi-step | 11 / 14 (78.6%) |
| Vague | 3 / 4 (75.0%) |
| Unanswerable (should decline) | 3 / 6 (50.0%) |
| **All** | **217 / 230 (94.3%)** |

- **The 13 misses:** Wrong metric 5, Misread question 4, Should have declined 3, Unsupported claim 1. Three were on cost per unit. 4 of the 13 are borderline grading calls: two rounding slips, a renamed column and a missing explanation.
- **Where the cost goes:** the agent read 22 tokens for every one it wrote (3,819,736 in, 173,202 out), because every step of the tool loop sends the whole conversation back to the model. Most of the $1.58 paid for reading, not writing.
- **The KPIs match the source.** The shared metric catalog reproduces the dataset's six published 2025 KPIs: stockout rate 2.54%, order fill rate 97.75%, supplier lead time 10.34 days, on-time delivery 90.77%, cost per unit $24.68 and inventory turnover 13.52.
- **Judge check:** an independent Claude labeler agreed with the judge on 30 of 30 hand-written answers. That is agreement between two models. My own labels, the human check, are still to come.

Every miss, the per-metric breakdown and a command to reproduce each number: [docs/results.md](docs/results.md).

## Experiment: a decline rule in the prompt

Three of the misses came from answering questions the data can't answer, for example by treating missing refunds as zero. One paragraph was added to the agent instructions telling it to answer "Cannot be determined" when the tables don't hold the data it needs. Then the full bank was rerun with everything else identical.

| | Before (`2026-12-18-04`) | After (`2026-12-19`) |
|---|---:|---:|
| All questions | 217 / 230 | 217 / 230 |
| Unanswerable | 3 / 6 | 4 / 6 |
| Answering cost | $1.58 | $1.72 |

The rule fixed 2 of the 3 misses it targeted but not the third, and one correct decline lost its explanation. Meanwhile, 11 unrelated answers flipped between the two runs, 5 better and 6 worse. One run per prompt therefore can't show a real effect, so the rule was not adopted. Repeat runs on the 30 hand-written questions are set up but haven't run yet.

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

## How it was built

GroundTruth was built with Claude Code:
- A lead thread wrote the [contracts](docs/contracts.md) and worker specs.
- Seven worker threads each built one component test-first, in their own git worktree and branch.
- A separate reviewer thread read every change.
- I reviewed and merged each pull request after CI passed on Python 3.11 and 3.12.

The record so far:
- 18 pull requests through Wave 4 and 1,160 tests on `main`.
- At least 35 review findings fixed before merge.
- The first live run caught two defects the offline tests had missed: empty final answers after the tool budget ran out (fixed in #10), and malformed reply JSON that hid a correct answer (fixed in #11).

The [plan](docs/plan.md) tracks each wave and gate. The [decision log](docs/decisions.md) records why each choice was made.

## What's next

- Run the repeat trials that would measure the decline rule.
- Turn on the nightly job by adding the `GEMINI_API_KEY` repository secret, then show an alert after a deliberately broken metric.
- Build the Power BI report from `results/exports/`.
- Replace the model-written hand labels with my own, for a human check on the judge.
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
