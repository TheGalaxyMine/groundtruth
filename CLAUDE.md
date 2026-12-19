# GroundTruth

GroundTruth tests how accurately AI agents answer business questions over the same read-only MCP tools. It compares their answers with SQL results, labels each miss and tracks accuracy, time and cost across runs.

## Before writing code

Read [the blueprint](docs/architecture.md), [the contracts](docs/contracts.md) and your [worker spec](docs/specs/). Check [the wave plan](docs/plan.md) for your branch, dependencies and review gate. Use the [dataset guide](data/README.md) for column meanings and official KPI definitions.

## Ownership

- The lead owns `CLAUDE.md`, `t3.json`, `docs/` and `config/`, and maintains the shared `pyproject.toml` and `.env.example`. Workers read these files and send proposed changes to the lead.
- Each worker edits only its package under `src/groundtruth/` and the matching folder under `tests/`. The reporting worker also owns `.github/workflows/` as specified in the [thread plan](docs/spec.md#thread-plan).
- The project owner builds `dashboard/` and writes `README.md`. Reviewers read diffs and leave notes without editing files.
- Nobody edits `data/raw/`, `data/planted_bugs/` or `scripts/`. Keep the original evidence intact. Fix data issues in the pipeline. Never regenerate the input files as a build step.
- Runtime outputs such as the database, check reports, generated bank, logs and exports are defined in the contracts. Keep generated files and secrets out of worker commits.

## Working rules

1. Use your own branch and worktree. Never commit to `main`. The project owner reviews and merges each worker change.
2. Write failing tests first, then implement the public interface. Use other packages only through their documented interfaces and artifacts.
3. Keep metric definitions in `config/metrics.yaml`. Derive answer keys from SQL on checked clean data. Never send an answer key to the agent.
4. Read API keys from the environment. Never include credentials in source, prompts, logs, tests or commits. `.env.example` lists the variable names.
5. Send any choice affecting another component to the lead with its reason. The lead records it as a dated line in [the decision log](docs/decisions.md) and updates the contracts when needed.
6. Finish only when the tests pass in your worktree and the completion condition in your spec is met. Address reviewer and owner comments before merge.

## Commands

Run from the repository root with an active Python 3.11+ environment. The packages and tests arrive in the worker waves. The database command becomes available with the data layer in Wave 1.

```sh
python -m pip install -e '.[test]'
python -m pytest
python -m pytest tests/data
python -m groundtruth.data --dataset raw
python -c 'from groundtruth.testbank import build_testbank; print(build_testbank())'
python -m groundtruth.mcp_server
python -m groundtruth.runner --models claude
python -m groundtruth.grader RUN_ID
python -m groundtruth.grader --agreement RUN_ID
python -m groundtruth.reporting export RUN_ID
python -m groundtruth.reporting alert RUN_ID
python -m groundtruth.reporting archive RUN_ID
python -m groundtruth.reporting nightly --local
```

The data command builds `data/groundtruth.duckdb` from the original CSVs, runs all checks and writes `data/checks.json`. Use `--dataset planted_bugs` only for an intentional quality experiment. It replaces the active dataset and should report failures. Rebuild `raw` before generating an answer key. The bank command writes `questions/generated/questions.jsonl`, which holds the private answer key. The MCP command serves the four read-only tools over stdio for an MCP client and logs each call to `results/mcp_calls.jsonl`.

The runner asks each named model every bank question through the MCP server and prints the run ID. It reads API keys from the environment and refuses to start on a failed data check. The grader scores a run with the first configured judge other than the respondent, which needs its own key. `--agreement` compares the owner's `hand_labels.jsonl` with the graded run. `export` stores a graded run in `results/groundtruth.duckdb` and refreshes `results/exports/` and `results/scoreboard.csv`. `alert` compares the run with the previous clean baseline and alerts on a drop larger than the margin in `config/reporting.yaml`. `archive` writes the compressed archive of a complete, graded run for the results branch. `nightly --local` runs the whole nightly sequence on this machine. Runner, grader and nightly commands call paid APIs. Tests never do.
