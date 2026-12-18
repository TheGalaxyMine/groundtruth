# GroundTruth: Project Spec

Dec 13, 2026 · @Samprith Mukkera

## What GroundTruth is

GroundTruth tests whether AI agents give correct answers about business data, and when they don't, it shows why. Any agent (Claude, ChatGPT, Gemini, an open-source model or a company's own bot) reaches the same data through one MCP server, answers a bank of test questions, and is graded against answers computed directly in SQL.

### The problem it solves

Companies are putting AI agents on top of their data, but most can't say how often those agents are right. When an answer is wrong, nobody can tell whether the model misread the question, the metric was defined loosely, or the data underneath was broken.

### What it produces

- An accuracy score for each agent, model and question type
- A cause label on every wrong answer: the agent, the metric definition or the data
- A scoreboard comparing models on the same questions
- A nightly check that alerts when a change to the data, prompt or model lowers accuracy

### Who it is for

Teams that ship AI agents, data teams that feed them, and consultants who deploy agents for clients. It grows out of the Supply Chain KPI Dashboard, a Power BI project on the same data, and can point at any dataset after that.

## How it works

```mermaid
flowchart LR
    subgraph serve [Serves data to any agent]
        D["Business data<br/>quality checks on every load"] --> M["Metric definitions<br/>each defined once, as SQL in one file"]
        M --> S["MCP server<br/>read-only data tools, every call logged"]
        S --> A["AI agents<br/>Claude, GPT, Gemini, open-source models"]
    end
    subgraph test [Tests the agents and reports]
        T["Test bank<br/>questions + answer key computed in SQL"] --> R["Runner<br/>asks every agent every question"]
        R --> G["Grader<br/>scores each answer, labels every miss"]
        G --> O["Results<br/>Power BI dashboard, model scoreboard"]
    end
    M -- questions from metrics --> T
    R <-->|asks each question, gets answers| A
    O -.->|nightly rerun; alerts when accuracy drops| R
```

The top row serves data to any agent. The bottom row tests those agents and reports the results.

### One question, end to end

1. The test bank holds a question, "What was the stockout rate for Product A in March?", and its answer, computed by running the stockout rate definition in SQL.
2. The runner sends the question to an agent, for example Claude, connected through the MCP server.
3. The agent looks up the stockout rate definition, writes a query and runs it through the server's query tool.
4. The agent replies with a number and a one-line explanation.
5. The grader compares the number with the answer key and has the judge model score the explanation.
6. If the answer is wrong, the grader labels the cause. Filtering by order date instead of inventory date, for example, is labeled Bad query logic.
7. The result lands in the results table with the model, question type, label, query, tokens, time and cost, and the dashboard updates.

## Components

GroundTruth has seven parts. The first three serve data to agents; the last four test those agents and report what happened.

### 1. Data layer

The dataset is loaded into a local database, with quality checks that run on every load: duplicate rows, missing values in key columns, negative quantities, dates out of range and totals that don't reconcile. A "planted bugs" mode inserts known data problems on purpose, so you can prove the system tells data failures apart from agent failures.

### 2. Metric definitions

One file defines each business metric once: its name, the SQL that computes it, its grain (per product per month, for example), its filters and a plain-English description. Stockout rate, order fill rate, lead time and on-time delivery each get one entry. Agents and the answer key both use these definitions, so everyone measures the same thing.

### 3. MCP server

The server exposes a small set of read-only tools: list the metrics, describe a table, fetch a metric's definition and run a query with a row limit and a timeout. Every call is logged with the query, the time taken and which agent made it. Any MCP-capable client can connect, including Claude Desktop, Claude Code and Cursor.

### 4. Agent runner

The runner sends each test question to each model with the same instructions and the same tools. It records the final answer, every tool call and query the agent made, tokens used, time taken and cost.

### 5. Test bank and answer key

Templates combine metrics, products and time periods into hundreds of questions, such as "What was the stockout rate for Product A in March?" The answer key comes from running the metric definition directly in SQL, so no answer is typed by hand. A smaller hand-written set adds hard cases: multi-step questions, vague wording, and questions the data can't answer, where the right response is to say so. Every question is tagged by type and difficulty.

### 6. Grader

Numbers are compared with the answer key within a small tolerance, and tables are compared row by row. A separate model acting as judge scores the written explanation against a fixed rubric. You hand-label a sample of answers to check how often the judge agrees with you. Every wrong answer gets one cause label (see Failure taxonomy).

### 7. Dashboard and monitoring

All results land in one results table that the Power BI report reads (see Power BI in GroundTruth). A scheduled job reruns the full test bank every night and sends an alert when accuracy drops below the last run by more than a set margin.

## Failure taxonomy

Every wrong answer gets exactly one label, and the label says where the fix belongs. The examples use the supply chain dataset.

| Label | What happened | Example | Fix belongs in |
| --- | --- | --- | --- |
| Misread question | Answered a different question than the one asked | Asked about March, answered for all of Q1 | Agent instructions |
| Wrong metric | Ignored the shared definition and made up its own | Counted fill rate by orders instead of units | Agent instructions |
| Bad query logic | Wrong join, filter or grouping | Joined orders to products twice, doubling the total | Agent instructions or schema hints |
| Made-up field | Used a column or table that doesn't exist | Queried a customer\_region column | Schema descriptions |
| Unsupported claim | Number right, explanation invents a reason | Blamed supplier delays when no supplier data exists | Agent instructions |
| Should have declined | Answered a question the data can't answer | Predicted next year from one year of data | Agent instructions |
| Unclear definition | Two reasonable readings of the metric | "Late delivery" with no cutoff defined | Metric definitions |
| Bad data | Followed the data correctly, but the data was wrong | Duplicate shipment rows inflated volume | Data pipeline |

The last two rows are why the project matters to data teams: a wrong AI answer is often a data or definition problem, not a model problem.

## What it measures

The scorecard reports eight numbers for every agent and every run.

| Metric | What it means |
| --- | --- |
| Accuracy | Share of answers that match the answer key |
| Accuracy by question type | The same, split by easy, multi-step and vague questions |
| Correct declines | Share of unanswerable questions the agent correctly declined |
| Unsupported claims | Share of answers whose explanation states something the data doesn't show |
| Consistency | Whether the same question asked three times gets the same answer |
| Cost per correct answer | Total spend divided by correct answers |
| Time per answer | Median seconds from question to final answer |
| Judge agreement | How often the judge model's grade matches your own hand labels |

### The model showdown

Three or four models (for example Claude, GPT, Gemini and one open-source model) answer the same questions with the same tools and instructions. The results become a public scoreboard in the README: accuracy, cost per correct answer and time per answer for each model, plus their most common failure labels. Each run records the date, model versions and dataset, because rankings change as models update.

## Power BI in GroundTruth

Power BI is where the two halves of the project meet. The original KPI dashboard shows what the supply chain data says, and the GroundTruth pages show how well AI agents answer questions about that same data. Both live in one Power BI report on one data model, so a reader can go from a KPI straight to how often agents get it right.

### Report pages

| Page | Question it answers | What it shows |
| --- | --- | --- |
| Supply chain KPIs | How is the business doing? | The original 6 KPI cards and trends |
| Agent scorecard | Which model is the best analyst? | Accuracy, cost per correct answer and time per answer by model |
| Why answers fail | Where do misses come from? | Misses by cause label and question type, with drill-through to the question, the agent's SQL and its answer |
| KPIs vs AI accuracy | Which metrics do agents get wrong? | Accuracy on questions about each KPI, beside that KPI's definition |
| Accuracy over time | Did a change help or hurt? | Accuracy for each nightly run, with model, prompt and data changes marked |
| Data health | Can the data be trusted? | Quality-check results for each load and the planted bugs caught |

### How the data reaches Power BI

After each run, the reporting component writes the tables in the data model below as CSV files to results/exports/. Power BI imports that folder, so refreshing the report after a nightly run updates every page. Files keep the setup simple and let anyone rebuild the report from the repository.

### Data model

```mermaid
flowchart LR
    K["fact_kpi<br/>KPI values per product per period<br/>(KPI dashboard)"] --- DM["dim_metric<br/>one row per metric, from metrics.yaml<br/>(shared by both)"]
    DM --- FA["fact_answers<br/>one row per question, model and run<br/>(GroundTruth results)"]
    DQ["dim_question<br/>type, difficulty, answer key"] --- FA
    DMo["dim_model<br/>provider, version, price per token"] --- FA
    FA --- DR["dim_run<br/>date, prompt version, dataset version"]
    FA --- DF["dim_failure_label<br/>the 8 cause labels and where fixes go"]
```

One fact table holds every answer, one row per question, model and run. dim\_metric is shared with the KPI pages, and that link is what makes the KPIs vs AI accuracy page possible.

### Key measures

```dax
Accuracy % =
DIVIDE (
    CALCULATE ( COUNTROWS ( fact_answers ), fact_answers[is_correct] = TRUE () ),
    COUNTROWS ( fact_answers )
)

Cost per Correct Answer =
DIVIDE (
    SUM ( fact_answers[cost_usd] ),
    CALCULATE ( COUNTROWS ( fact_answers ), fact_answers[is_correct] = TRUE () )
)

Accuracy Change vs Last Run =
VAR CurrentRun = MAX ( dim_run[run_number] )
VAR ThisRun = CALCULATE ( [Accuracy %], dim_run[run_number] = CurrentRun )
VAR LastRun = CALCULATE ( [Accuracy %], dim_run[run_number] = CurrentRun - 1 )
RETURN ThisRun - LastRun
```

The agents build the export files. You build the report, the data model and these measures yourself.

## Tech stack

Everything runs in Python on a laptop, with Power BI on top. Each choice below is a common default, and any of them can be swapped.

| Part | Tool | Why |
| --- | --- | --- |
| Database | DuckDB | Fast SQL on local files, nothing to install or host |
| Data checks | SQL checks run from Python | Plain, readable and easy to explain in an interview |
| Metric definitions | A YAML file plus a small Python loader | One readable place where every metric is defined |
| MCP server | The official MCP Python SDK | The standard way agents connect to tools and data |
| Models | Anthropic, OpenAI and Google APIs, plus an open-source model through Ollama | Covers the major model families for the showdown |
| Runner and grader | Python, run like a test suite | Each question is a test that passes or fails |
| Results | One results table in DuckDB, exported to CSV | A single source for the dashboard and the README |
| Dashboard | Power BI | Interactive reports on top of the results table |
| Nightly runs and alerts | GitHub Actions or n8n, alerting to Slack or email | Runs the test bank on a schedule and sends alerts |
| Demo interface (optional) | Streamlit | A quick web page for live demos |
| Building it | Claude Code, run and organized in T3 Code | Several agents build in parallel, and every change is reviewed before it merges |

## Repository layout

Every component gets its own folder, and every folder has exactly one owner. That rule is what lets several agents work at once without overwriting each other.

```text
groundtruth/
├── CLAUDE.md                    project rules every agent reads first
├── t3.json                      shared T3 Code project settings
├── README.md                    summary, scoreboard, how to run it
├── pyproject.toml               dependencies and tool settings
├── .env.example                 names of the API keys, never the keys
│
├── docs/                        written by the lead thread
│   ├── plan.md                  the plan and its task list
│   ├── contracts.md             what each component takes in and hands out
│   ├── decisions.md             each choice, its reason and its date
│   └── specs/                   one spec per worker thread
│       ├── 01-data-layer.md
│       ├── 02-metrics.md
│       ├── 03-mcp-server.md
│       ├── 04-test-bank.md
│       ├── 05-runner.md
│       ├── 06-grader.md
│       └── 07-reporting.md
│
├── config/                      settings, not code
│   ├── metrics.yaml             every metric defined once
│   ├── models.yaml              which models to test and how
│   ├── prompt.md                the instructions every agent gets
│   ├── reporting.yaml           alert margin, alert destination, nightly models
│   └── datasets.yaml            which dataset to load and from where
│
├── data/
│   ├── raw/                     original files, never edited
│   ├── planted_bugs/            copies with known problems inserted
│   └── groundtruth.duckdb       the built database (not committed)
│
├── src/groundtruth/             the code, one folder per component
│   ├── data/                    loading and quality checks
│   ├── metrics/                 reads metrics.yaml, builds the SQL
│   ├── mcp_server/              the MCP server and its tools
│   ├── testbank/                question templates and the answer key
│   ├── runner/                  sends questions to each model
│   ├── grader/                  scoring, the judge, failure labels
│   └── reporting/               the results table and exports
│
├── tests/                       same folder names as src/groundtruth/
│
├── questions/
│   ├── generated/               questions built from templates
│   └── handwritten.yaml         the hard cases
│
├── results/
│   ├── exports/                 the tables Power BI imports
│   ├── runs/                    one dated folder per run
│   └── scoreboard.csv           the model showdown table
│
├── dashboard/
│   └── groundtruth.pbix         the Power BI report, built by you
│
└── .github/workflows/
    ├── tests.yml                runs the tests on every pull request
    └── nightly.yml              reruns the test bank and sends alerts
```

### Who may edit what

- The lead thread owns CLAUDE.md, t3.json, docs/ and config/. Worker threads read these files but never change them.
- Each worker thread owns one folder in src/groundtruth/, the matching folder in tests/ and nothing else.
- data/raw/ is never edited by anyone. Fixes happen in the pipeline, so the original data stays the evidence.
- You own dashboard/ and README.md. You build the Power BI report by hand.

### What CLAUDE.md says

CLAUDE.md is the first file every agent reads, so it holds the rules for the whole project in plain words:

- What GroundTruth is, in two sentences
- The folder ownership rules above
- Read docs/contracts.md and your spec in docs/specs/ before writing code
- Write the tests first, and finish only when they pass
- Never commit to main; work on your own branch
- Never put API keys in code; read them from the environment
- Record any choice that affects another component in docs/decisions.md, with a reason
- The commands that run the tests and build the database

## Orchestration in T3 Code

The build runs as one lead thread and seven worker threads in four waves, with a review gate after each wave. T3 Code is the control room: it runs Claude Code in separate threads, gives each worker its own worktree and branch, and shows every change as a diff you review before it merges.

```mermaid
flowchart TD
    L["Lead thread · Claude Code, Plan mode, main checkout<br/>Writes the plan, the specs and contracts<br/>Hands each task to a worker thread with delegate_task<br/>Owns docs/ and config/ · never writes component code"]
    subgraph W1 [Wave 1 · Foundations, in parallel]
        W1a["Data layer<br/>src/groundtruth/data/<br/>branch feat/data-layer"]
        W1b["Metric definitions<br/>src/groundtruth/metrics/<br/>branch feat/metrics"]
    end
    G1{{"Gate 1 · reviewer thread checks, you read the diff, tests pass, merge"}}
    subgraph W2 [Wave 2 · Serve and test, in parallel]
        W2a["MCP server<br/>src/groundtruth/mcp_server/<br/>branch feat/mcp-server"]
        W2b["Test bank<br/>src/groundtruth/testbank/<br/>branch feat/testbank"]
    end
    G2{{"Gate 2 · reviewer thread checks, you read the diff, tests pass, merge"}}
    subgraph W3 [Wave 3 · Run and grade, in parallel]
        W3a["Runner<br/>src/groundtruth/runner/<br/>branch feat/runner"]
        W3b["Grader<br/>src/groundtruth/grader/<br/>branch feat/grader"]
    end
    G3{{"Gate 3 · reviewer thread checks, you read the diff, tests pass, merge"}}
    subgraph W4 [Wave 4 · Report and ship]
        W4a["Reporting and nightly runs<br/>src/groundtruth/reporting/<br/>.github/workflows/"]
        W4b["Power BI and README<br/>dashboard/ and README.md<br/>built by you"]
    end
    REL{{"Release · scoreboard, demo and README published"}}
    L -.-> W1
    L -.-> W2
    L -.-> W3
    L -.-> W4
    W1 --> G1 --> W2 --> G2 --> W3 --> G3 --> W4 --> REL
```

The lead thread plans and delegates. Workers in the same wave run at the same time because they own different folders. Each gate is where you check the work before the next wave starts.

### Why it is organized this way

- Contracts come first. The lead thread writes docs/contracts.md before any worker starts, so two workers building at the same time agree on what passes between them, such as the shape of a test question and of a graded result.
- One folder, one owner. Agents working in parallel never touch the same files, so their branches merge without conflicts.
- One worktree per worker. A T3 Code thread can run in a new Git worktree with its own branch and folder, so each worker builds in isolation.
- A second opinion on every change. Before you merge, a separate reviewer thread reads the diff with fresh context, ideally on a different model, which delegate\_task can pick. The agent that wrote the code never grades its own work.
- You are the final gate. Nothing reaches main until you have read the diff and the tests pass.

### Thread plan

| Thread | Wave | Workspace | Owns | Starts after | Done when |
| --- | --- | --- | --- | --- | --- |
| Lead | All | Main checkout | CLAUDE.md, t3.json, docs/, config/ | You start the project | You approve the plan, the contracts and all seven specs |
| Data layer | 1 | Worktree, branch feat/data-layer | src/groundtruth/data/ | Contracts approved | The checks catch every planted bug |
| Metric definitions | 1 | Worktree, branch feat/metrics | src/groundtruth/metrics/ | Contracts approved | Every metric in metrics.yaml returns a number from SQL |
| MCP server | 2 | Worktree, branch feat/mcp-server | src/groundtruth/mcp\_server/ | Gate 1 | Claude Desktop answers a question using only these tools |
| Test bank | 2 | Worktree, branch feat/testbank | src/groundtruth/testbank/ | Gate 1 | Every question has an answer computed in SQL |
| Runner | 3 | Worktree, branch feat/runner | src/groundtruth/runner/ | Gate 2 | One model answers the full test bank, and every answer is logged |
| Grader | 3 | Worktree, branch feat/grader | src/groundtruth/grader/ | Gate 2 | Your hand check of 30 labels agrees with the grader |
| Reporting and nightly runs | 4 | Worktree, branch feat/reporting | src/groundtruth/reporting/, .github/workflows/ | Gate 3 | A metric broken on purpose triggers an alert the next morning |
| Reviewer | Every gate | Its own thread | Nothing; it only reads | A worker finishes | Its notes are fixed or answered |

The Power BI report and the README are yours, built after Gate 3 from the files in results/.

### Permission settings

T3 Code sets permissions per thread, and new threads start in Full access, which runs without asking. Change that before the first wave:

- Lead thread: Supervised, which asks before every file change and command, plus Plan mode, which lays out a plan before editing anything
- Data layer and MCP server: Supervised, because they build the database and run queries
- Other workers: Auto-accept edits, which edits on its own but asks before shell commands
- Reviewer: Supervised, because it should read, not write

### What happens at each gate

1. The worker finishes, and its tests pass in its own worktree.
2. The reviewer thread reads the branch diff and leaves notes.
3. You read the diff in T3 Code's Diff pane. Lines you select become review comments, sent back to the agent together in one message.
4. Commit and push opens a pull request, and tests.yml runs. T3 Code can watch the pull request and wake the agent on failed checks or new comments.
5. You merge to main, and the lead thread records anything new in docs/decisions.md.

If a turn goes wrong, T3 Code checkpoints every turn, and in a worktree Edit from here can roll the files back.

Sources: [A deep dive into T3 Code, Flavio Copes](https://flaviocopes.com/t3-code/) · [T3 Code, Codrops](https://tympanus.net/codrops/discover/t3-code/)

## Build order

Build in nine phases, each ending in something you can show. Phases 1 to 7 run as the four waves in Orchestration in T3 Code; phases 5 and 6 use the finished runner and grader. Each phase works on its own, so the project is presentable from phase 4 onward.

1. Data foundation: load the dataset, write the quality checks, define the first 10 metrics.
   - Done when every metric returns a number from plain SQL, and the checks catch rows you broke on purpose.
2. MCP server: expose the metric and query tools, read-only.
   - Done when Claude Desktop or Claude Code connects and answers a question using only your tools.
3. Test bank: generate about 200 questions, add 30 hard hand-written ones, compute the answer key in SQL.
   - Done when every question has a verified answer and a type tag.
4. Runner and grader: run one model end to end, grade it, label every miss.
   - Done when you have a first accuracy score, and your hand check of 30 labels agrees with the grader.
5. Improve and measure: change one thing at a time, such as metric descriptions, instructions or schema hints.
   - Done when a before-and-after table shows which change moved accuracy and by how much.
6. Model showdown: run three or four models on the same test bank.
   - Done when the scoreboard shows accuracy, cost per correct answer and time per answer for each model.
7. Dashboard and monitoring: build the Power BI report and the nightly run with alerts.
   - Done when breaking a metric definition on purpose triggers an alert the next morning.
8. Second dataset: point GroundTruth at a public dataset from another field, such as customer support tickets.
   - Done when the new data runs with configuration changes only, and no code changes.
9. Publish: write the README, record a two-minute demo, post the write-up.
   - Done when a stranger can clone the repo and reproduce your scoreboard.
