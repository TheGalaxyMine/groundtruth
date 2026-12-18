# Blueprint

This file is the reference the agents build from. CLAUDE.md tells every agent to read it before starting a task.

## System blueprint

| Reads | Component | Writes |
| --- | --- | --- |
| data/raw/ (original files) | **Data layer**: loads, cleans, checks | data/groundtruth.duckdb + check report |
| config/metrics.yaml (metric definitions) | **Metric definitions**: turns YAML into SQL | metric SQL for the MCP server, tests and reports |
| data/groundtruth.duckdb + metric SQL | **MCP server**: 4 read-only tools, every call logged | answers to AI agents (Claude, GPT, Gemini) |
| metric SQL, data/groundtruth.duckdb + questions/handwritten.yaml | **Test bank**: builds questions and answers | questions/generated/ with the answer key |
| questions/generated/ + config/models.yaml + config/prompt.md | **Runner**: asks every agent through MCP | results/runs/\<date>/: answers, queries, cost |
| results/runs/ + the answer key | **Grader**: scores, judges, labels | graded results, one row per answer |
| graded results + check report | **Reporting**: builds tables, sends alerts | results/exports/ for Power BI + alerts |

The Runner, Grader and Reporting rows run every night through .github/workflows/nightly.yml.

Read each row left to right: the files a part reads, the part itself, and the files it writes. Parts hand off only through these files, so any part can be rebuilt or tested without touching the others. The middle column is code in src/groundtruth/; the outer columns are files.

## Component reference

Each part lives in its own folder and exposes a small interface. Other parts call only that interface, never its internal code.

| Component | Folder | What it does | Interface it exposes |
| --- | --- | --- | --- |
| Data layer | src/groundtruth/data/ | Loads the raw files into DuckDB and runs the quality checks | load\_dataset(name) builds the database; run\_checks() returns the check report |
| Metric definitions | src/groundtruth/metrics/ | Reads metrics.yaml, validates each entry and returns its SQL | list\_metrics(); get\_metric(id); compute(id, filters) returns a value |
| MCP server | src/groundtruth/mcp\_server/ | Gives any agent read-only access to the data and the metrics | Four tools: list\_metrics, get\_metric, describe\_table, run\_query |
| Test bank | src/groundtruth/testbank/ | Builds questions from templates and computes each answer in SQL | build\_testbank() writes questions/generated/ |
| Runner | src/groundtruth/runner/ | Sends every question to every model in models.yaml and logs everything | run(models, questions) writes results/runs/\<date>/ |
| Grader | src/groundtruth/grader/ | Scores each answer, runs the judge and assigns one failure label per miss | grade(run\_id) writes the graded results |
| Reporting | src/groundtruth/reporting/ | Builds the Power BI tables and the scoreboard, and sends alerts | export(run\_id) writes results/exports/; alert\_if\_drop(run\_id) |

## MCP tools

The server exposes four tools and nothing else. None of them can change the data.

| Tool | Input | Returns | Limits |
| --- | --- | --- | --- |
| list\_metrics | Nothing | The id, name and description of every metric | None |
| get\_metric | A metric id | Its definition, grain, filters and SQL | None |
| describe\_table | A table name | Its columns, their types and descriptions | Only tables in the database |
| run\_query | One SQL SELECT statement | The result rows | Read-only, at most 1,000 rows, 10-second timeout |

Every call is logged with the agent, the tool, the input and the time taken. The runner reads that log to record which queries each agent ran.

## Data contracts

These are the shapes that pass between parts, and they go in docs/contracts.md before any worker starts. The values are examples; table and column names will follow the real dataset.

### A metric definition (config/metrics.yaml)

```yaml
- id: stockout_rate
  name: Stockout rate
  description: Share of days a product had zero units on hand
  grain: [product, month]
  filters: [product, month]
  sql: |
    SELECT product, month,
           AVG(CASE WHEN on_hand = 0 THEN 1 ELSE 0 END) AS stockout_rate
    FROM inventory_daily
    GROUP BY product, month
```

### A question (questions/generated/questions.jsonl, one per line)

```json
{
  "question_id": "q-0001",
  "text": "What was the stockout rate for Product A in March?",
  "metric_id": "stockout_rate",
  "filters": {"product": "Product A", "month": "2025-03"},
  "type": "single_metric",
  "difficulty": "easy",
  "answer": {"value": 0.065, "tolerance": 0.001},
  "answerable": true
}
```

### An answer (results/runs/\<date>/answers.jsonl, one per question and model)

```json
{
  "run_id": "2027-01-15",
  "question_id": "q-0001",
  "model_id": "claude",
  "final_answer": "6.5%",
  "explanation": "Product A had zero units on hand for 2 of 31 days in March.",
  "queries_run": ["SELECT ..."],
  "tool_calls": 3,
  "tokens_in": 2140,
  "tokens_out": 180,
  "seconds": 4.2,
  "cost_usd": 0.011
}
```

### A graded result (the answer plus the grade)

```json
{
  "run_id": "2027-01-15",
  "question_id": "q-0001",
  "model_id": "claude",
  "is_correct": true,
  "value_found": 0.065,
  "judge_score": 4,
  "failure_label": null,
  "grader_notes": ""
}
```

failure\_label is one of the eight labels in Failure taxonomy, or null when the answer is right.

## Task loop

```mermaid
flowchart TD
    A[Lead writes the spec] --> B[Worker starts in a worktree]
    B --> C[Worker writes tests, then code]
    C --> D{Tests pass?}
    D -- no --> C
    D -- yes --> E[Reviewer thread reads the diff]
    E --> F{Reviewer OK?}
    F -- no --> C
    F -- yes --> G[You review the diff]
    G --> H{You approve?}
    H -- no --> C
    H -- yes --> I[Merge to main]
    I --> J[Lead logs decisions]
    J -- next task --> A
```

| Step | File or T3 Code feature used |
| --- | --- |
| Lead writes the spec | docs/specs/ + docs/contracts.md |
| Worker starts in a worktree | delegate\_task, branch feat/\<name> |
| Worker writes tests, then code | tests first, then src/groundtruth/\<name>/ |
| Tests pass? | run inside the worker's own worktree |
| Reviewer thread reads the diff | fresh context, ideally another model |
| Reviewer OK? | notes go back to the worker |
| You review the diff | T3 Code Diff pane, line comments |
| You approve? | comments return in one message |
| Merge to main | pull request, tests.yml, PR watch |
| Lead logs decisions | docs/decisions.md, then the next spec |

Every task in every wave follows this loop. A failed check sends the work back to the worker with notes, and only work that clears all three checks reaches main. The table names the file or T3 Code feature used at each step.

## Nightly run

GitHub Actions runs .github/workflows/nightly.yml at a set time each night, and the steps run in this order:

1. The data layer reloads the dataset and runs the quality checks. If a check fails, the run stops and an alert names the check.
2. The runner sends every question to every model in models.yaml and writes results/runs/\<date>/.
3. The grader scores every answer and assigns the failure labels.
4. Reporting writes results/exports/ and updates scoreboard.csv.
5. Reporting compares accuracy with the previous run. If it dropped by more than the set margin, it sends an alert with the model, the drop and the most common new failure label.
6. The next time you refresh the Power BI report, every page shows the new run.
