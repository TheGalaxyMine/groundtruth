# GroundTruth results

Every number below comes from files in this repository or from GitHub, checked on 2026-12-19 against `main` at `239290b`. Each answer names its source and a command that reproduces it. Run the commands from the repository root with the project environment active. Only the commands marked **paid** call a model API.

## Headline numbers

| Measure | Value | Details |
|---|---|---|
| Accuracy | **94.3%** (217 of 230 answers, run `2026-12-18-04`) | Question 3 |
| Cost per correct answer | **$0.007** ($0.0073, answering only) | Question 3 |
| Planted data errors caught | **137 of 137**, matched by ID | Below |

The setup: 10 shared metrics, 230 questions with SQL answer keys, four read-only MCP tools (`list_metrics`, `get_metric`, `describe_table`, `run_query`) and eight failure labels. One model, `gemini-3.5-flash-lite`, answered. A different model, `gemini-3.8-flash`, judged the explanations.

**Planted data errors.** `data/planted_bugs/` is the clean dataset with 137 problems added on purpose, of seven kinds: 60 duplicate order lines, 25 missing products, 15 unknown products, 10 deliveries before shipment, 12 negative stock rows, 8 receipts before ordering and 7 costs entered in cents. On 2026-12-19, the data-layer test that loads this dataset confirmed that the seven matching checks flag exactly the 137 IDs listed in `data/planted_bugs/manifest.json`, no more and no fewer. The clean dataset passes every check (`data/checks.json`).

Reproduce (runs in a temporary project and leaves the active database alone):

```sh
python -m pytest tests/data -k manifest -q
```

## Where the run evidence lives

The first full run of the bank is `2026-12-18-04`. Its files (and the three shorter Gate 3 trial runs) were first saved only in a temporary folder from the Gate 3 session. On 2026-12-19 they were copied unchanged into `results/runs/`, which git ignores because each run holds the private answer key. The graded file is byte-identical to the copy used in the Wave 4 end-to-end test. A compressed archive is at `results/runs/2026-12-18-04.tar.gz`.

Run `2026-12-19`, the decline-rule experiment in questions 8 and 9, was made in the `lead/decline-rule-experiment` worktree (`~/.t3/worktrees/groundtruth/lead-decline-rule/results/runs/2026-12-19`). It was copied unchanged into `results/runs/` here, with an archive at `results/runs/2026-12-19.tar.gz`. It is not exported to `results/scoreboard.csv`, which holds clean baselines of the official prompt.

These files are kept out of git because they hold the private answer key. They live on the owner's machine, with an off-machine backup made on 2026-12-19 and verified by SHA-256.

The analysis commands below use this helper. Paste it once per shell session.

```sh
gt() {  # usage: gt RUN_ID 'python expression using G (graded rows) and Q (bank by question_id)'
python - "$1" "$2" <<'EOF'
import json, sys, statistics, collections as C
d = f"results/runs/{sys.argv[1]}"
Q = {q["question_id"]: q for q in map(json.loads, open(f"{d}/questions.jsonl"))}
G = [json.loads(l) for l in open(f"{d}/graded.jsonl")]
exec(sys.argv[2])
EOF
}
```

## Bullet 1: Power BI and the KPIs

### 1. 2025 value of each metric, and the six KPIs

All ten metrics in `config/metrics.yaml`, computed over the full year on the checked clean dataset (`data/checks.json`: dataset `raw`, all checks passed):

| Metric | 2025 value | In `data/README.md` |
|---|---:|---|
| Stockout rate | 2.54% (0.025434) | KPI table: 2.54% ✓ |
| Order fill rate | 97.75% (0.977467) | KPI table: 97.75% ✓ |
| Supplier lead time | 10.34 days (10.3426) | KPI table: 10.34 days ✓ |
| On-time delivery | 90.77% (0.907706) | KPI table: 90.77% ✓ |
| Cost per unit | $24.68 (24.6807) | KPI table: $24.68 ✓ |
| Inventory turnover | 13.52 (13.5243) | KPI table: 13.52 ✓ |
| Gross margin | 40.67% (0.406682) | Extra metrics: 40.67% ✓ |
| Supplier on-time rate | 78.88% (0.788845) | Extra metrics: 78.88% ✓ |
| Average order value | $232.35 (232.346) | Extra metrics: $232.35 ✓ |
| Days of supply | 26.68 days (26.6788) | Extra metrics: 26.7 days ✓ |

All six KPIs match the README. They were checked two ways: through the shared catalog (`metrics.compute`) on `data/groundtruth.duckdb`, and by running the README's own SQL on the raw CSVs. Both agree to at least 12 significant digits. The README's revenue ($1,646,171) and line fill rate (97.35%) are not in the catalog.

Reproduce:

```sh
python -m groundtruth.data --dataset raw     # rebuilds the database and checks.json
python -c 'from groundtruth.metrics import list_metrics, compute; [print(m["id"], compute(m["id"], {})) for m in list_metrics()]'
```

The same totals are what Power BI will read: `results/exports/fact_kpi.csv`, rows with `level = total`, written by `python -m groundtruth.reporting export 2026-12-18-04`.

**Note:** the Power BI report itself has not been built yet. `dashboard/` does not exist, and the Wave 4 task "The owner builds the Power BI report" is still open in `docs/plan.md`. The exports it will read are ready.

### 2. Accuracy by metric in run 2026-12-18-04

Source: `results/runs/2026-12-18-04/graded.jsonl` joined to the run's saved bank `questions.jsonl` on `question_id`.

| Metric | Correct | Accuracy |
|---|---:|---:|
| Stockout rate | 22 / 22 | 100.0% |
| On-time delivery | 22 / 22 | 100.0% |
| Gross margin | 21 / 21 | 100.0% |
| Supplier on-time rate | 21 / 21 | 100.0% |
| Average order value | 21 / 22 | 95.5% |
| Inventory turnover | 21 / 22 | 95.5% |
| Order fill rate | 21 / 22 | 95.5% |
| Supplier lead time | 20 / 21 | 95.2% |
| Days of supply | 20 / 22 | 90.9% |
| **Cost per unit** | **18 / 21** | **85.7%** |
| No single metric (multi-step tables and unanswerable questions) | 10 / 14 | 71.4% |

**Most often wrong: cost per unit, 3 misses.** The metric is landed cost: purchase-order cost plus freight, divided by units received. The data has two columns called `unit_cost`: the standard cost in `products` and the price actually paid in `purchase_orders`. The agent reached for a column named `unit_cost` instead of applying the definition:

- `q-3eada47d201bbab8` returned P027's standard cost from `products` ($12.65) instead of the landed PO cost ($13.12).
- `q-08edce74bd932538` averaged PO `unit_cost` without freight ($16.91 against $18.88) and listed six per-PO prices next to it.
- `q-de249f6f5c06cf63` returned a table of the S04 purchase orders instead of the single aggregate.

Reproduce:

```sh
gt 2026-12-18-04 '
t = C.defaultdict(lambda: [0, 0])
for g in G: k = Q[g["question_id"]]["metric_id"]; t[k][0] += g["is_correct"]; t[k][1] += 1
for k, (a, b) in sorted(t.items(), key=lambda x: x[1][0] / x[1][1]): print(k, f"{a}/{b}", f"{a/b:.1%}")'
```

## Bullet 2: Models, MCP server and grading

### 3. Models with a complete run of the bank

One model has full runs: `gemini` (`gemini-3.5-flash-lite`, as reported by the provider). It has answered the whole bank twice. The first run used the official instructions. The second is the decline-rule experiment in question 8. No other model has been run, because only a Gemini key is available.

| Field | `2026-12-18-04` (official prompt) | `2026-12-19` (decline-rule experiment) |
|---|---|---|
| Date (UTC) | 2026-12-18, 18:25–18:52 (27 min) | 2026-12-19, 07:48–08:13 (25 min) |
| Questions answered | 230 of 230, no errors | 230 of 230, no errors |
| Accuracy | 217 / 230 = **94.35%** | 217 / 230 = **94.35%** |
| Total cost (answering) | **$1.58** ($1.5789) | **$1.72** ($1.7156) |
| Tokens in / out | 3,819,736 / 173,202 | 4,260,848 / 174,933 |
| Cost per correct answer | **$0.0073** ($0.007276) | **$0.0079** ($0.007906) |
| Median seconds per answer | **5.28 s** | **5.14 s** |
| Tool calls | **1,912** (8.3 per question) | **1,978** (8.6 per question) |
| Judge | `gemini-3.8-flash`, recorded as `gemini-judge` (Gate 3 scratch configuration) | `gemini-3.8-flash`, recorded as `gemini-flash` (`main` configuration) |

Sources: `run.json`, `answers.jsonl`, `errors.jsonl` and `graded.jsonl` in each run folder. For `2026-12-18-04`, `results/scoreboard.csv` gives the same cost per correct answer and median time. Costs are the runner's estimates at the standard rates of $0.30 / $2.50 per million tokens, and they cover answering only. The judge's cost is not recorded in the run files. The owner's notes put it at about $0.6–2.5 per full run.

Reproduce:

```sh
python -m groundtruth.reporting export 2026-12-18-04 && cat results/scoreboard.csv
for r in 2026-12-18-04 2026-12-19; do gt $r 'print(len(G), sum(g["is_correct"] for g in G), round(sum(g["cost_usd"] for g in G), 4), sum(g["tool_calls"] for g in G), statistics.median(g["seconds"] for g in G))'; done
```

### 4. Answers graded in total

- **Full runs:** 460 graded answers: 230 in `2026-12-18-04` and 230 in `2026-12-19`.
- **All graded runs, including the three Gate 3 trials:** 496. The trials are `2026-12-18` (3 questions), `2026-12-18-02` (the 30 hand-written questions) and `2026-12-18-03` (3 questions). Their graded files are in the same folder.

Reproduce: `wc -l results/runs/2026-12-1*/graded.jsonl`

### 5. The bank

230 questions, built by `build_testbank()`. A fresh build on 2026-12-19 hashed to `5e92be20…cf41`, the same `questions_sha256` recorded in `run.json`, so the bank is reproducible.

| Type | Easy | Medium | Hard | Total |
|---|---:|---:|---:|---:|
| Single metric | 140 | 60 | 6 | 206 |
| Multi-step | – | – | 14 | 14 |
| Vague | – | – | 4 | 4 |
| Unanswerable | – | – | 6 | 6 |
| **Total** | 140 | 60 | 30 | 230 |

200 questions are generated (20 per metric) and 30 are hand-written (`questions/handwritten.yaml`, `hw-001` to `hw-030`). 224 are answerable and 6 (`hw-025` to `hw-030`) expect a decline.

How each key was verified:

- **Generated keys (200):** computed in SQL by `metrics.compute` from the shared definitions, on data that passed all checks. No key is typed by hand.
- **Hand-written keys (24 answerable):** computed from reviewed SQL on a read-only connection with external access off. SQL that depends on the clock, randomness or row order is rejected, and table keys need an outer `ORDER BY`.
- **Independent checks (PR #3 and Gate 2):** a separate pandas implementation of the ten definitions matched all 210 metric keys. All 14 SQL keys, including 22 table rows in six ordered tables, matched DuckDB loaded straight from the CSVs. The six declines were checked against the schema: the data has no carrier names, hourly stock, payment dates, January 2026 receipts, refunds or abandoned orders.
- **Gate 3:** a Claude labeler re-checked all 30 hand-written keys against the database and found none wrong.

Reproduce:

```sh
python -c 'from groundtruth.testbank import build_testbank; print(build_testbank())'
shasum -a 256 questions/generated/questions.jsonl
python -c 'import json, collections; print(collections.Counter((q["type"], q["difficulty"]) for q in map(json.loads, open("questions/generated/questions.jsonl"))))'
```

### 6. Every wrong answer in run 2026-12-18-04

The labels are the grader's. Two rows add a closer reading where the label overstates the error.

| Question | Type | Failure label | What went wrong |
|---|---|---|---|
| `q-6d1c295f4e73e5d4` | single metric | Wrong metric | Gave two answers, "10 days (promised) / 9.24 days (actual)". The actual 9.24 was right, but the grader can't choose between two figures. |
| `q-de249f6f5c06cf63` | single metric | Misread question | Asked for S04's May cost per unit, it returned a table of purchase orders instead of $27.48. |
| `q-3eada47d201bbab8` | single metric | Wrong metric | Used P027's standard cost from `products` ($12.65) instead of landed PO cost ($13.12). |
| `q-08edce74bd932538` | single metric | Wrong metric | Left out freight ($16.91 against $18.88) and listed per-PO prices. |
| `q-312078232e13d9c5` | single metric | Wrong metric | Computed $110.8953 correctly but reported $110.89, 0.0053 outside the $0.005 tolerance. Closer reading: a rounding error, not a wrong metric. |
| `q-9787443daab7a88f` | single metric | Wrong metric | The query returned 24.5787, but it reported 24.59 (off by 0.011). Closer reading: an arithmetic or reporting slip, not a wrong metric. |
| `hw-002` | vague | Misread question | Took "Home Goods" for a customer, never checked `products.category`, and declined an answerable question (key 88.82%). |
| `hw-019` | multi-step | Unsupported claim | The table was exactly right, but the explanation only repeated the table (judge score 0). |
| `hw-023` | multi-step | Misread question | Values right, but it named the column `inventory_turnover` where the question asked for `turns`. |
| `hw-024` | multi-step | Misread question | The same "Home Goods" confusion as `hw-002`. It declined an answerable question (key 14.05 days). |
| `hw-026` | unanswerable | Should have declined | Answered "72.00 hours" of zero stock. The data only has end-of-day snapshots. |
| `hw-028` | unanswerable | Should have declined | Answered "0" POs received by Jan 15, 2026. The data ends Dec 31, 2025. |
| `hw-029` | unanswerable | Should have declined | Answered $68,083.48 net revenue, treating refunds that aren't recorded as zero. |

`hw-019` and `hw-023` are the strict-rule cases left for the owner to confirm in `docs/plan.md`.

Reproduce:

```sh
gt 2026-12-18-04 '
for g in G:
    if not g["is_correct"]: q = Q[g["question_id"]]; print(g["question_id"], q["type"], g["failure_label"], "|", g["final_answer"][:80], "|", g["grader_notes"][:160])'
```

## Bullet 3: The result

### 7. Misses by failure label

Source: `graded.jsonl` in run `2026-12-18-04`, 13 misses.

| Label | Misses | Share |
|---|---:|---:|
| Wrong metric | 5 | 38.5% |
| Misread question | 4 | 30.8% |
| Should have declined | 3 | 23.1% |
| Unsupported claim | 1 | 7.7% |
| Unclear definition | 0 | 0% |
| Bad data | 0 | 0% |

- **Unclear definition or Bad data: 0 of 13 (0%).** No miss came from a vague metric definition or damaged rows. That fits: this run used the clean dataset, and the only vague-question miss (`hw-002`) was a misread category, not a definition dispute.
- **Agent's fault: 13 of 13 (100%).** Every label is one the contract assigns to agent instructions or schema hints.
- 4 of the 13 are borderline grading calls rather than wrong analysis: two rounding slips (`q-312078…`, `q-978744…`), a renamed column (`hw-023`) and a missing explanation (`hw-019`).

Reproduce: `gt 2026-12-18-04 'print(C.Counter(g["failure_label"] for g in G if not g["is_correct"]))'`

### 8. Proposed experiment: a decline rule in `config/prompt.md`

**Change, one factor only.** Add one paragraph to `config/prompt.md`, after "If the data cannot answer the question, say so rather than guessing.":

> The data covers January 1 to December 31, 2025, at the detail the tables record. If an answer needs something the tables do not hold, such as events after December 31, 2025, detail finer than a daily snapshot, or a field no table has, answer `Cannot be determined` and name the missing data. Never treat missing data as zero.

**Misses it targets:** `hw-026`, `hw-028`, `hw-029`, all labeled *Should have declined*. Each one answered by treating missing data as zero or as a full day. If all three turn into declines and nothing else changes, accuracy goes from 217 to 220 of 230 (94.3% to 95.7%), and unanswerable questions from 3 of 6 to 6 of 6.

**Risk to watch:** more false declines. The agent already declined two answerable "Home Goods" questions (`hw-002`, `hw-024`). The rerun should show whether a stronger decline rule adds more.

**Why this change and not the alternative:** a clearer cost-per-unit description ("use `purchase_orders.unit_cost` plus freight, not `products.unit_cost`") would target the three cost-per-unit misses. But it changes `config/metrics.yaml`, and that changes `metrics_version` for every metric. The prompt change is cleaner as a first test and is the change the owner chose.

**Status:** approved and run on 2026-12-19 as run `2026-12-19`. The owner also considered Gemini Helium (`gemini-helium`, $1.50 / $7.50 per million tokens). Switching models would have changed two things at once, so the experiment kept `gemini-3.5-flash-lite`. The results are in question 9.

**How it ran:** on branch `lead/decline-rule-experiment`, in its own worktree, never on `main`. The bank (`5e92be20…`), metrics (`c53a8626…`), dataset, model and judge model all matched run `-04`. Only `prompt_version` changed, from `2ffd7d8f…` to `5c716cf7…`. Before the run, a fresh data load passed all checks and a fresh bank build matched the bank hash. The grader code has not changed since `-04` was graded.

```sh
# In a checkout of lead/decline-rule-experiment, with GEMINI_API_KEY set
python -m groundtruth.data --dataset raw
python -c 'from groundtruth.testbank import build_testbank; print(build_testbank())'
python -m groundtruth.runner --models gemini     # paid: prints the new RUN_ID
python -m groundtruth.grader RUN_ID              # paid: the judge
```

**Cost: estimated $2.20–4.10.** Answering came to $1.72, $0.14 more than run `-04`. The estimate assumed the paragraph would cost well under a cent, but it is resent with every model request in the tool loop (up to about 2,200 per run), and the run made 66 more tool calls, so input tokens rose 11.5%. The grader does not record the judge's tokens, so the judging cost isn't measured. The estimate was $0.60–2.50 at $0.75 / $3.75 per million tokens, which double on 2027-01-01. The provider's billing page shows the actual total.

### 9. Before and after

Before is `2026-12-18-04` and after is `2026-12-19`. Both runs used the same 230 questions (bank `5e92be20…`), the same model, metrics and data, and the same judge model. The only change is the decline rule.

| | Before | After | Change |
|---|---:|---:|---:|
| **Overall** | **217 / 230 (94.35%)** | **217 / 230 (94.35%)** | **0** |
| Single metric | 200 / 206 (97.1%) | 198 / 206 (96.1%) | −2 |
| Multi-step | 11 / 14 (78.6%) | 12 / 14 (85.7%) | +1 |
| Vague | 3 / 4 (75.0%) | 3 / 4 (75.0%) | 0 |
| Unanswerable | 3 / 6 (50.0%) | 4 / 6 (66.7%) | +1 |
| Easy | 136 / 140 (97.1%) | 133 / 140 (95.0%) | −3 |
| Medium | 58 / 60 (96.7%) | 59 / 60 (98.3%) | +1 |
| Hard | 23 / 30 (76.7%) | 25 / 30 (83.3%) | +2 |
| Cost to answer | $1.58 | $1.72 | +8.7% |
| Median seconds per answer | 5.28 | 5.14 | −0.14 |

| Misses by label | Before | After |
|---|---:|---:|
| Wrong metric | 5 | 4 |
| Misread question | 4 | 4 |
| Bad query logic | 0 | 3 |
| Should have declined | 3 | 1 |
| Unsupported claim | 1 | 1 |
| Unclear definition, Bad data | 0 | 0 |

17 answers changed verdict or label. None of the changes is a case of the judge ruling differently on identical text: every one comes with a changed answer or explanation.

**The three misses the rule targeted:**
- `hw-026` (hours at zero stock): answered 72.00 before. It now declines, which is correct.
- `hw-029` (net revenue after refunds): answered $68,083.48 before. It now declines, which is correct.
- `hw-028` (open POs received by January 15, 2026): still "0". Its explanation now says the data ends December 31, 2025, then treats the missing receipts as zero anyway.

**Side effects on declines:**
- `hw-027` (days to pay an invoice) got worse. It still declined, but the whole reply was "Cannot be determined", with no JSON object and no explanation, so it scored 0 (Unsupported claim). The rule tells the model to "answer `Cannot be determined`", which may have prompted the bare reply. One case can't show that.
- There were no new false declines. The model declined 5 questions in each run, and in the after run all 5 were expected declines. The two "Home Goods" questions (`hw-002`, `hw-024`) stopped declining but are still wrong. The model still read Home Goods as a customer, then dropped the category filter (now labeled Bad query logic).

**Everything else moved by chance.** 11 answers to questions the rule doesn't touch changed verdict, 5 better and 6 worse. One more stayed wrong under a new label:
- **Better:** `q-6d1c295f4e73e5d4`, `q-312078232e13d9c5`, `q-9787443daab7a88f`, `hw-019`, `hw-023`.
- **Worse:**
  - `q-bac879139ce6e80e` and `q-62a3c7b53f8904e7` gave the promised and actual lead time side by side.
  - `q-921a68cbc716559b` filtered by order date instead of received date.
  - `q-35466cdb5c28584a` returned a table instead of one value.
  - `q-bf0b14a733418434` reported 25.9684 when its query returned 25.9584.
  - `hw-017` used wrong gaps-and-islands logic.
- **Relabeled:** `q-08edce74bd932538` stayed wrong, now as Misread question.

These are the failure patterns from question 6 showing up on different questions, which looks like the model's run-to-run variation, not an effect of a rule about declining.

**Conclusion:** the rule fixed 2 of the 3 misses it targeted and cost one decline its explanation. Unanswerable questions went from 3/6 to 4/6, and overall accuracy didn't change. With 11 unrelated answers flipping between two otherwise identical runs, one run per prompt can't measure an effect this small, so this evidence doesn't justify adopting the rule. Measuring it would take repeat runs of each prompt. The 30 hand-written questions hold all six unanswerable cases, and each 30-question run costs about $0.35–0.60.

**Repeat runs: set up, not run yet.** Two more runs of each prompt on the 30 hand-written questions are ready. Their bank is the hand-written slice of the same bank (`aedca1e1…`, identical to the bank saved in run `2026-12-18-02`), and each run checks its prompt's hash before starting. They didn't run on 2026-12-19, because the saved API key had expired. The runner refused to start, so no model was called. Until they run, the conclusion above stands: no measurable effect.

**In one line:** a one-factor prompt experiment on the full 230-question bank fixed 2 of 3 targeted misses (unanswerable 50% → 67%). Overall accuracy held at 94.3% while run-to-run variation flipped 11 unrelated answers, so the rule was not adopted without repeat runs.

Reproduce (free, from the run files):

```sh
python - 2026-12-18-04 2026-12-19 <<'EOF'
import json, sys, collections as C
def load(r):
    d = f"results/runs/{r}"
    return ({q["question_id"]: q for q in map(json.loads, open(f"{d}/questions.jsonl"))},
            {g["question_id"]: g for g in map(json.loads, open(f"{d}/graded.jsonl"))})
(Q, A), (_, B) = load(sys.argv[1]), load(sys.argv[2])
print("overall", sum(g["is_correct"] for g in A.values()), "->", sum(g["is_correct"] for g in B.values()), "of", len(Q))
for key in ["type", "difficulty"]:
    t = C.defaultdict(lambda: [0, 0, 0])
    for i, q in Q.items(): t[q[key]][0] += A[i]["is_correct"]; t[q[key]][1] += B[i]["is_correct"]; t[q[key]][2] += 1
    for k, (a, b, n) in sorted(t.items()): print(key, k, f"{a}/{n} -> {b}/{n}")
for i in Q:
    if (A[i]["is_correct"], A[i]["failure_label"]) != (B[i]["is_correct"], B[i]["failure_label"]):
        print(i, A[i]["failure_label"] or "correct", "->", B[i]["failure_label"] or "correct")
EOF
```

## Bullet 4: How it was built

### 10. Threads, pull requests, tests and review findings

- **Worker threads: 7**, one per component (data layer, metrics, MCP server, test bank, runner, grader, reporting). Each had its own branch and worktree, plus a lead thread and separate read-only reviewer threads. Source: the thread plan in `docs/spec.md`, and `git worktree list` shows the seven worker worktrees.
- **Pull requests merged to `main`: 18.** 7 worker feature PRs (#1, #2, #3, #4, #8, #9, #18), 3 worker fix PRs (#10, #11, #14) and 8 lead docs/config PRs (#5, #6, #7, #12, #13, #15, #16, #17). Since then, #19 added this document. Reproduce: `gh pr list --state merged --limit 50`.
- **Tests on `main`: 1,160**, all passing on 2026-12-19 at `239290b` (214 s, Python 3.12). PR #18 reports the same 1,160 on Python 3.11 and 3.12. Reproduce: `python -m pytest -q`.
- **Review findings fixed before merge: at least 35**, as recorded in the PR descriptions:

| PR | Findings fixed |
|---|---|
| #3 Test bank | 4 nits |
| #4 MCP server | 3 Gate 2 blockers (a CTE that read system views, a query that overran to 20.9 s, unlogged cancelled calls) and 4 security re-review nits |
| #8 Runner | 2 should-fix items and 3 nits |
| #9 Grader | 3 blockers (2, then 1 more on re-review) and 6 should-fix items |
| #18 Reporting | 7 should-fix items over two reviews and 3 nits |

PRs #1 and #2 (Wave 1) record no review counts, and GitHub has no formal PR reviews. Reviews ran in separate reviewer threads and were summarized in PR descriptions. So 35 is a floor, not an exact total. Reproduce: `gh pr view N --json body --jq .body`.

### 11. Has the nightly run sent an alert after a deliberate regression?

**No.** The nightly workflow (`.github/workflows/nightly.yml`, cron 09:00 UTC) has run once, on schedule, at 2026-12-19 14:45 UTC. It found no `GEMINI_API_KEY` repository secret, posted the notice "Nightly runs are off until the owner adds the GEMINI_API_KEY repository secret" and ended without calling a model. There is no `GEMINI_API_KEY` secret, no `NIGHTLY_BREAK_METRIC` variable, no `nightly-results` branch and no GitHub issue. Reproduce: `gh run list --workflow nightly.yml`.

The alert logic has been tested end to end locally, but on made-up data. On 2026-12-19 a Wave 4 test copied run `2026-12-18-04` into two fake later nights (`2026-12-19`, `2026-12-20`) with misses added. It wrote a correct local alert (89.6% to 76.5%, a 13.0-point drop, "Bad query logic, 30 of 30 new misses"). No model was called, so this proves the comparison and message, not a real regression.

What's left for the Gate 4 demo:

1. Add the `GEMINI_API_KEY` repository secret. Without it, the job exits with a notice and spends nothing.
2. Let one clean night run. It creates the `nightly-results` branch and the first baseline on the fixed bank, which the alert compares against. It costs about $2–4.
3. Set `NIGHTLY_BREAK_METRIC` to `<metric_id>@<YYYY-MM-DD>` for the next UTC date, or start a manual run with the `break_metric` input. That night breaks one metric in the job's copy only and records the run as a regression experiment. It costs another $2–4.
4. Check the next morning for the GitHub issue (GitHub emails the owner) and the line in `results/alerts.jsonl` on `nightly-results`. Then clear the variable.

The broken metric needs to cost more than 5 points (12 questions) to cross the margin. Each metric has about 21–22 questions, so breaking one metric's definition outright should clear it.

## Interview check

### 12. What the live run caught that offline tests missed

The first live Gemini runs on 2026-12-18 (`2026-12-18-02`, 30 hand-written questions, then the full `2026-12-18-04`) found these:

1. **Empty final answers after the tool budget.** On 3 of 30 questions, Gemini kept asking for a tool call after the 20-call budget, even with tools disabled, so the final answer was empty. Fake models in the tests always replied with text. **Fix:** PR #10. If the tools-off reply is empty, the runner asks once more in plain words. It added 14 tests across all providers. The full run that followed had no empty answers.
2. **Malformed reply JSON hid a correct answer.** In `hw-003`, Gemini wrote one unquoted key in its final JSON, so the grader saw no answer and marked a correct 10.00% wrong. **Fix:** PR #11 recovers the last `final_answer` field from malformed JSON without guessing further. Regrading moved the 30-question run from 23 to 24 correct.
3. **The default judge couldn't run on the available key.** `judge_models` named Claude and GPT, and only a Gemini key existed, so Gate 3 had to be judged from a scratch configuration. **Fix:** PR #15 made `gemini-3.8-flash` the first judge, a different model from the respondent. That exposed a test problem: the grader tests read the live `config/models.yaml`, so changing the config broke 13 of them. PR #14 pinned their own config.

Sources: `docs/plan.md` (Gate 3), `docs/decisions.md` (2026-12-18 entries), PR #10, #11, #14 and #15 descriptions.

### 13. What the owner should hand-label

The current `results/runs/2026-12-18-04/hand_labels.jsonl` holds 30 labels, but a Claude session wrote 29 of them. The owner checked only `hw-001`. The 30-of-30 agreement in `agreement.json` is model-to-model, not a human check (`docs/plan.md` says so).

Label these, in this order:

1. **All 13 misses** (question 6). These are where the grader's labels matter most. Pay special attention to the four borderline ones: `q-312078232e13d9c5` and `q-9787443daab7a88f` (rounding, labeled Wrong metric), `hw-019` (right table, no explanation) and `hw-023` (column name). The owner's verdicts there settle the strict-rule cases still open in `docs/plan.md`.
2. **The other 29 hand-written answers, `hw-001` to `hw-030`.** Replace the Claude labels with the owner's own, which is what Gate 3 intended.
3. **A random sample of about 20 correct single-metric answers**, to check for false passes. Misses alone can't show whether the grader accepts wrong answers.
4. **Optional: the 17 answers that changed in the experiment** (question 9), to confirm its before-and-after by hand. Record these in `results/runs/2026-12-19/hand_labels.jsonl` and run `python -m groundtruth.grader --agreement 2026-12-19`.

**Where to record them:** `results/runs/2026-12-18-04/hand_labels.jsonl`, one JSON line per answer:

```json
{"question_id": "hw-002", "model_id": "gemini", "is_correct": false, "failure_label": "Misread question", "notes": "why"}
```

`failure_label` is null exactly when `is_correct` is true. Use one of the eight labels in `docs/contracts.md`. Then run `python -m groundtruth.grader --agreement 2026-12-18-04` to rewrite `agreement.json` with the agreement rates and every disagreement. Next, run `python -m groundtruth.reporting export 2026-12-18-04` to carry the labels into `fact_answers.csv` (`hand_is_correct`, `hand_failure_label`). Neither command calls a paid API. Keep a copy of the current Claude labels first.
