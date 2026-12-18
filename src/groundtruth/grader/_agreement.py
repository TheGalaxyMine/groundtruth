"""compare_hand_labels(run_id): the owner's hand labels against the graded run.

Correctness agreement compares `is_correct`. Label agreement compares
`failure_label`, where two nulls (both correct) agree, so a label match implies
a correctness match. The default Gate 3 sample is hw-001 to hw-030 for one model.
"""

import json
from pathlib import Path
from typing import Any

from ._errors import LABELS, GradingError
from ._run import read_jsonl, run_directory, write_atomic

GATE3_SAMPLE = tuple(f"hw-{n:03d}" for n in range(1, 31))


def _rate(agree: int, total: int) -> dict[str, Any]:
    return {"agree": agree, "total": total, "rate": agree / total if total else None}


def _hand_label(number: int, record: dict[str, Any], graded: dict) -> dict[str, Any]:
    where = f"hand_labels.jsonl line {number}"
    pair = (record.get("question_id"), record.get("model_id"))
    if pair not in graded:
        raise GradingError(f"{where}: {pair[0]!r} × {pair[1]!r} has no graded answer in this run.")
    if not isinstance(record.get("is_correct"), bool):
        raise GradingError(f"{where}: is_correct must be true or false.")
    label = record.get("failure_label")
    if label is not None and label not in LABELS:
        raise GradingError(f"{where}: unknown failure label {label!r}.")
    if (label is None) != record["is_correct"]:
        raise GradingError(f"{where}: failure_label must be null exactly when is_correct is true.")
    if not isinstance(record.get("notes"), str):
        raise GradingError(f"{where}: notes must be a string.")
    return record


def compare_hand_labels(run_id: str) -> Path:
    """Write results/runs/<run_id>/agreement.json and return its path."""
    path = run_directory(run_id)
    graded_path = path / "graded.jsonl"
    if not graded_path.is_file():
        raise GradingError(f"Run {run_id} has not been graded; graded.jsonl is missing.")
    graded = {
        (row.get("question_id"), row.get("model_id")): row
        for _, row in read_jsonl(graded_path, "graded.jsonl")
    }
    labels_path = path / "hand_labels.jsonl"
    if not labels_path.is_file():
        raise GradingError(f"Run {run_id} has no hand_labels.jsonl to compare.")
    labels, seen = [], set()
    for number, record in read_jsonl(labels_path, "hand_labels.jsonl"):
        label = _hand_label(number, record, graded)
        pair = (label["question_id"], label["model_id"])
        if pair in seen:
            raise GradingError(f"hand_labels.jsonl line {number}: duplicate label for {pair[0]} × {pair[1]}.")
        seen.add(pair)
        labels.append(label)
    if not labels:
        raise GradingError("hand_labels.jsonl has no hand labels.")

    questions = {}
    bank = path / "questions.jsonl"
    if bank.is_file():
        questions = {q.get("question_id"): q for _, q in read_jsonl(bank, "questions.jsonl")}

    correctness = label_agree = 0
    disagreements = []
    for label in labels:
        row = graded[(label["question_id"], label["model_id"])]
        same_correctness = label["is_correct"] == row.get("is_correct")
        same_label = label["failure_label"] == row.get("failure_label")
        correctness += same_correctness
        label_agree += same_label
        if same_correctness and same_label:
            continue
        question = questions.get(label["question_id"], {})
        disagreements.append({
            "question_id": label["question_id"],
            "model_id": label["model_id"],
            "disagree_on": (["is_correct"] if not same_correctness else []) + ["failure_label"],
            "owner": {
                "is_correct": label["is_correct"],
                "failure_label": label["failure_label"],
                "notes": label["notes"],
            },
            "grader": {
                name: row.get(name)
                for name in ("is_correct", "failure_label", "judge_id", "judge_score", "value_found", "grader_notes")
            },
            "evidence": {
                "question": question.get("text"),
                "type": question.get("type"),
                "answerable": question.get("answerable"),
                "answer_key": question.get("answer"),
                "final_answer": row.get("final_answer"),
                "explanation": row.get("explanation"),
                "queries_run": row.get("queries_run"),
            },
        })

    models = sorted({label["model_id"] for label in labels})
    missing = {
        model: [qid for qid in GATE3_SAMPLE if (qid, model) not in seen] for model in models
    }
    report = {
        "run_id": run_id,
        "labeled": len(labels),
        "correctness": _rate(correctness, len(labels)),
        "label": _rate(label_agree, len(labels)),
        "disagreements": disagreements,
        "gate3_sample": {
            "question_ids": f"{GATE3_SAMPLE[0]} to {GATE3_SAMPLE[-1]}",
            "complete_for": [model for model in models if not missing[model]],
            "missing": missing,
        },
    }
    out = path / "agreement.json"
    write_atomic(out, json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    return out
