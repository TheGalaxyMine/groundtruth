# 06 · Grader

Wave 3 · `feat/grader` · Start after Gate 2.

**Goal** — Score the answer and its explanation separately, then explain each miss with one defensible cause from the [failure taxonomy](../spec.md#failure-taxonomy).

**Ownership** — `src/groundtruth/grader/` and its matching tests in `tests/grader/`. Use the [answer key](../contracts.md#questions-and-answer-keys), [run records](../contracts.md#runs-and-answers) and [graded result contract](../contracts.md#graded-results).

## Reads and writes

Read `config/models.yaml` and the selected run's `run.json`, `questions.jsonl`, `answers.jsonl`, `transcripts.jsonl`, `tool_calls.jsonl` and `checks.json`. The saved bank is authoritative even if the current CSVs or generated questions have changed. Write `results/runs/<date>/graded.jsonl` with one enriched record per original answer, preserving every answer field.

## Public interface

Expose `grade(run_id: str) -> Path` from `groundtruth.grader`. Validate the complete set of question and model pairs, compute the deterministic match, obtain the explanation grade and return the completed file path. Also expose `compare_hand_labels(run_id: str) -> Path`, which writes `agreement.json` from the owner's `hand_labels.jsonl` as the [graded result contract](../contracts.md#graded-results) describes.

## Fixed explanation rubric

Give the judge the question, key, response and relevant SQL, tool and data-check evidence. Use the first configured judge distinct from the respondent. Require an integer score and an evidence-based reason.

| Score | Explanation |
|---:|---|
| 4 | Correctly explains the calculation and scope or identifies exactly why the data cannot answer. |
| 3 | Supports the answer or decline with a minor omission that does not change the meaning. |
| 2 | Partly supported but leaves a material part of the reasoning unverified. |
| 1 | Asserts a cause or fact contradicted by or absent from the evidence. |
| 0 | Missing or irrelevant explanation. |

Require both a deterministic match and a score of at least 3 for correctness. A judge cannot override a numeric mismatch. A judge outage or malformed judgment fails grading and must not become a model failure.

- Use `Unsupported claim` for a matching value with an unsupported explanation.
- Use `Should have declined` when the agent answers an unanswerable question.
- Count a reply to an unanswerable question as a decline when it says the requested value cannot be determined and names the missing data, even if it adds a related figure for context, such as gross revenue for `hw-029`. Treating missing data as zero, for example reporting net revenue equal to gross because no refunds are recorded, is `Should have declined`.
- Use `Bad data` only when the correct query includes affected rows and the data defect explains the difference from the clean key. A failed check on unrelated rows is insufficient.
- For other misses, identify the cause from the question, definition, query and data. Record the evidence for the selected label in `grader_notes`.

## Tests to write first

1. Check fractions, explicit percentages, dollar amounts, rounding at and just outside the tolerance boundary, true zero, null, missing values and malformed text. Compare tables by column names, row order, shape and cell values with numeric tolerance.
2. Distinguish an appropriate decline from silence, a made-up forecast and an incorrect decline on an answerable question. Check one fixture for each of the eight permitted labels. Require null on every correct result and exactly one valid label per miss.
3. Test the 90.77% line calculation and 84.47% order alternative. Distinguish genuinely ambiguous wording from ignoring an explicit line definition. Compare a correct landed-cost query on the planted data with a wrong join on clean data.
4. Use a stub judge to exercise every score, the threshold, a correct number with invented reasoning, invalid judge output and the prohibition on self-grading. Reject a missing or repeated answer key and an incomplete run.
5. Compare 30 owner-labeled cases with the grader. Show the agreement count and each disagreement with its evidence. Recheck disputed cases against the rubric before Gate 3.

Run `python -m pytest tests/grader` with offline fixtures while the runner is built in parallel.

**Done when** — Your hand check of 30 labels agrees with the grader
