"""The scorecard measures for every stored run and model, and the contracted scoreboard.

- Accuracy uses every completed answer. Cost per correct answer divides the
  cost of all answers by the correct count and is null with no correct answer.
- A rate over an empty group is null, never zero.
- Consistency needs three same-day repeats of one setup: the same kind, bank,
  prompt, catalog and dataset version. A question is consistent when all three
  answers have the same correctness and the same value within the key's
  tolerance.
- Accuracy change compares with the previous clean baseline for that model,
  dataset and bank, never an experiment.
"""

import json
import math
import statistics
from collections import Counter, defaultdict
from typing import Any

from groundtruth.grader import LABELS

from ._runfiles import BASELINE, TYPES

_ORDER = {label: index for index, label in enumerate(LABELS)}
REPEATS = 3


def most_common_label(labels) -> str | None:
    """The most frequent label; a tie goes to the earlier label in the taxonomy."""
    counts = Counter(label for label in labels if label)
    if not counts:
        return None
    return min(counts, key=lambda label: (-counts[label], _ORDER.get(label, len(_ORDER)), label))


def _ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def previous_baseline(runs: list[dict[str, Any]], run_id: str, model_id: str,
                      models_by_run: dict[str, set[str]]) -> dict[str, Any] | None:
    """The latest clean baseline before `run_id` with the same dataset and bank that includes `model_id`.

    A run on a different bank has no baseline: its questions and keys are not comparable.
    """
    position = next(index for index, run in enumerate(runs) if run["run_id"] == run_id)
    current = runs[position]
    for run in reversed(runs[:position]):
        if (
            run["kind"] == BASELINE
            and run["dataset"] == current["dataset"]
            and run["questions_sha256"] == current["questions_sha256"]
            and model_id in models_by_run[run["run_id"]]
        ):
            return run
    return None


def _same(a: Any, b: Any, tolerance: float) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isfinite(a) and math.isfinite(b) and abs(a - b) <= tolerance + 1e-12
    if isinstance(a, dict) and isinstance(b, dict) and set(a) == set(b) == {"columns", "rows"}:
        columns_a = [str(c).strip().casefold() for c in a["columns"]]
        columns_b = [str(c).strip().casefold() for c in b["columns"]]
        if columns_a != columns_b or len(a["rows"]) != len(b["rows"]):
            return False
        return all(
            isinstance(ra, list) and isinstance(rb, list) and len(ra) == len(rb)
            and all(_same(x, y, tolerance) for x, y in zip(ra, rb, strict=True))
            for ra, rb in zip(a["rows"], b["rows"], strict=True)
        )
    return a == b


def _tolerance(question: dict[str, Any] | None) -> float:
    key = None if question is None else question.get("answer")
    tolerance = key.get("tolerance") if isinstance(key, dict) else None
    return float(tolerance) if isinstance(tolerance, (int, float)) and not isinstance(tolerance, bool) else 0.0


def _consistency(run: dict[str, Any], model_id: str, runs: list[dict[str, Any]],
                 rows_by_pair: dict[tuple[str, str], dict[str, dict]], questions: dict[str, dict]):
    setup = ("kind", "date", "questions_sha256", "prompt_version", "metrics_version", "dataset_version")
    position = next(index for index, r in enumerate(runs) if r["run_id"] == run["run_id"])
    trial = [
        r for r in runs[: position + 1]
        if all(r[f] == run[f] for f in setup) and (r["run_id"], model_id) in rows_by_pair
    ][-REPEATS:]
    if len(trial) < REPEATS:
        return None, None
    answers = [rows_by_pair[(r["run_id"], model_id)] for r in trial]
    shared = set(answers[0]).intersection(*answers[1:])
    if not shared:
        return None, None
    consistent = 0
    for qid in shared:
        first = answers[0][qid]
        tolerance = _tolerance(questions.get(qid))
        consistent += all(
            other[qid]["is_correct"] == first["is_correct"]
            and _same(other[qid]["value_found"], first["value_found"], tolerance)
            for other in answers[1:]
        )
    return consistent / len(shared), [r["run_id"] for r in trial]


def scorecards(runs: list[dict[str, Any]], answers: list[dict[str, Any]], run_questions: list[dict[str, Any]],
               hand_labels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per stored run and model."""
    questions_by_run: dict[str, dict[str, dict]] = defaultdict(dict)
    for q in run_questions:
        questions_by_run[q["run_id"]][q["question_id"]] = {
            **q, "answer": None if q["answer"] is None else json.loads(q["answer"])
        }
    rows_by_pair: dict[tuple[str, str], dict[str, dict]] = defaultdict(dict)
    for row in answers:
        value = row["value_found"]
        rows_by_pair[(row["run_id"], row["model_id"])][row["question_id"]] = {
            **row, "value_found": None if value is None else json.loads(value)
        }
    hand_by_pair: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for hand in hand_labels:
        hand_by_pair[(hand["run_id"], hand["model_id"])].append(hand)
    models_by_run: dict[str, set[str]] = defaultdict(set)
    for run_id, model_id in rows_by_pair:
        models_by_run[run_id].add(model_id)

    cards = []
    accuracy_of: dict[tuple[str, str], float] = {}
    for run in runs:
        run_id = run["run_id"]
        questions = questions_by_run[run_id]
        for model_id in sorted(models_by_run[run_id]):
            rows = list(rows_by_pair[(run_id, model_id)].values())
            correct = sum(r["is_correct"] for r in rows)
            by_type = {t: [r for r in rows if questions[r["question_id"]]["type"] == t] for t in TYPES}
            accuracy = correct / len(rows)
            accuracy_of[(run_id, model_id)] = accuracy
            total_cost = math.fsum(r["cost_usd"] for r in rows)
            consistency, trial = _consistency(run, model_id, runs, rows_by_pair, questions)

            hand = hand_by_pair.get((run_id, model_id), [])
            if hand:
                labeled = len(hand)
                agree = sum(h["is_correct"] == rows_by_pair[(run_id, model_id)][h["question_id"]]["is_correct"]
                            for h in hand)
                same_label = sum(
                    h["failure_label"] == rows_by_pair[(run_id, model_id)][h["question_id"]]["failure_label"]
                    for h in hand
                )
                agreement = (labeled, agree / labeled, same_label / labeled)
            elif run["agreement_source"] == "agreement.json" and len(models_by_run[run_id]) == 1:
                labeled = run["agreement_labeled"]
                agreement = (labeled, _ratio(run["agreement_correctness"], labeled),
                             _ratio(run["agreement_label"], labeled))
            else:
                agreement = (None, None, None)

            previous = previous_baseline(runs, run_id, model_id, models_by_run)
            cards.append({
                "run_id": run_id,
                "model_id": model_id,
                "answers": len(rows),
                "correct": correct,
                "accuracy": accuracy,
                **{
                    f"accuracy_{t}": _ratio(sum(r["is_correct"] for r in by_type[t]), len(by_type[t]))
                    for t in TYPES
                },
                "correct_decline_rate": _ratio(sum(r["is_correct"] for r in by_type["unanswerable"]),
                                               len(by_type["unanswerable"])),
                "unsupported_claim_rate": sum(r["failure_label"] == "Unsupported claim" for r in rows) / len(rows),
                "consistency": consistency,
                "consistency_runs": None if trial is None else json.dumps(trial),
                "total_cost_usd": total_cost,
                "cost_per_correct_usd": _ratio(total_cost, correct),
                "median_seconds": float(statistics.median(r["seconds"] for r in rows)),
                "most_common_failure_label": most_common_label(r["failure_label"] for r in rows),
                "hand_labeled": agreement[0],
                "judge_agreement_correctness": agreement[1],
                "judge_agreement_label": agreement[2],
                "previous_run_id": None if previous is None else previous["run_id"],
                "accuracy_change": None if previous is None
                else accuracy - accuracy_of[(previous["run_id"], model_id)],
            })
    return cards


SCOREBOARD_COLUMNS = ("run_id", "model_id", "accuracy", "cost_per_correct_usd", "median_seconds",
                      "most_common_failure_label")


def scoreboard(runs: list[dict[str, Any]], cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The model showdown: every clean baseline run and model, in run order."""
    baselines = [run["run_id"] for run in runs if run["kind"] == BASELINE]
    by_run = defaultdict(list)
    for card in cards:
        by_run[card["run_id"]].append(card)
    return [
        {column: card[column] for column in SCOREBOARD_COLUMNS}
        for run_id in baselines
        for card in sorted(by_run[run_id], key=lambda c: c["model_id"])
    ]
