# 04 · Test bank and answer key

Wave 2 · `feat/testbank` · Start after Gate 1.

**Goal** — Create a reproducible bank of about 200 generated questions plus 30 hand-written hard cases. Compute all answerable keys from the checked clean dataset.

**Ownership** — `src/groundtruth/testbank/` and its matching tests in `tests/testbank/`. Treat the hand-written YAML as an input. Follow the [question contract](../contracts.md#questions-and-answer-keys).

## Reads and writes

Read `data/checks.json`, `data/groundtruth.duckdb`, the public metric catalog and `questions/handwritten.yaml`. Write `questions/generated/questions.jsonl` at runtime. Preserve the last valid bank if a build fails. The file contains the private answer key and must never be passed to the answering model in full.

## Public interface

Expose `build_testbank() -> Path` from `groundtruth.testbank`. Return the completed bank path. Use `list_metrics`, `get_metric` and `compute` from `groundtruth.metrics` for metric questions. Execute reviewed read-only SQL for multi-step or tabular keys on the same clean data. Keep hand-written authoring SQL out of the generated records.

## Tests to write first

1. Generate a small bank twice from fixed inputs. Require identical question IDs, ordering, filters and keys. Check unique IDs, valid types, difficulty tags, answerability and coverage of all ten metrics in the full bank.
2. Vary products, warehouses, suppliers, categories and calendar months using real dimension values. Verify the words and the bound filters select the same records. Recompute the P009, W01, March 2025 example independently as `3 / 31`.
3. Refuse a failed check report or a planted dataset as the source of an answer key. Skip undefined numeric combinations and keep legitimate zeros. Reject hand-supplied answers, unknown metrics, duplicate IDs and malformed records.
4. Load hand-written fixtures containing a multi-step scalar, a deterministically sorted table, vague wording and an unanswerable request. Check the official line definition and a question explicitly requesting the order alternative separately.
5. Verify each answerable key against SQL. For a question the dataset cannot answer, require `type: unanswerable`, `answerable: false` and `answer: null`. Its expected action is a decline. Never generate a numeric target for it.

Run `python -m pytest tests/testbank`. At Gate 2, show generated and hand-written counts, SQL verification coverage and the list of intentional declines.

**Done when** — Every question has an answer computed in SQL
