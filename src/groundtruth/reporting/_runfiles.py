"""Read and validate one graded run directory. Nothing is stored unless every file checks out."""

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from groundtruth.grader import LABELS

from ._errors import ReportingError

_RUN_ID = re.compile(r"\d{4}-\d{2}-\d{2}(?:-\d{2,})?")
TYPES = ("single_metric", "multi_step", "vague", "unanswerable")

BASELINE = "baseline"
REGRESSION = "regression_experiment"
PLANTED = "planted_experiment"
EXPERIMENT = "experiment"


def check_run_id(run_id: object) -> str:
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ReportingError(f"Invalid run_id {run_id!r}: expected YYYY-MM-DD or YYYY-MM-DD-NN.")
    try:
        date.fromisoformat(run_id[:10])
    except ValueError:
        raise ReportingError(f"Invalid run_id {run_id!r}: not a calendar date.") from None
    return run_id


def run_directory(run_id: str) -> Path:
    return Path.cwd() / "results" / "runs" / check_run_id(run_id)


def _number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def _read_json(path: Path, name: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReportingError(f"{name} is not valid JSON ({exc}).") from None


def _read_jsonl(path: Path, name: str) -> list[tuple[int, dict[str, Any]]]:
    try:
        lines = path.read_text(encoding="utf-8").split("\n")
    except UnicodeDecodeError:
        raise ReportingError(f"{name} is not valid UTF-8.") from None
    records = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ReportingError(f"{name} line {number}: invalid JSON ({exc.msg}).") from None
        if not isinstance(record, dict):
            raise ReportingError(f"{name} line {number}: expected a JSON object.")
        records.append((number, record))
    return records


def utc_timestamp(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise ReportingError(f"run.json {field} must be a UTC timestamp string.")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ReportingError(f"run.json {field} {value!r} is not an ISO timestamp.") from None
    if moment.utcoffset() is None:
        raise ReportingError(f"run.json {field} {value!r} has no UTC offset.")
    return moment.astimezone(UTC)


@dataclass
class SavedRun:
    run_id: str
    meta: dict[str, Any]
    started: datetime
    kind: str
    broken_metric: str | None
    questions: list[dict[str, Any]]
    rows: list[dict[str, Any]]
    checks: dict[str, Any] | None
    hand_labels: list[dict[str, Any]]
    agreement: dict[str, int] | None  # labeled, correctness and label agreement counts


def _models(meta: dict[str, Any]) -> list[dict[str, Any]]:
    entries = meta.get("models")
    if not isinstance(entries, list) or not entries:
        raise ReportingError("run.json must list the run's models.")
    models = []
    for entry in entries:
        record = {"id": entry} if isinstance(entry, str) else entry
        if not isinstance(record, dict) or not isinstance(record.get("id"), str) or not record["id"]:
            raise ReportingError("run.json models must be records with an id.")
        if any(m["id"] == record["id"] for m in models):
            raise ReportingError(f"run.json lists model {record['id']!r} twice.")
        models.append(record)
    return models


def _question(number: int, record: dict[str, Any]) -> dict[str, Any]:
    qid = record.get("question_id")
    where = f"questions.jsonl line {number}"
    if not isinstance(qid, str) or not qid:
        raise ReportingError(f"{where}: question_id must be a nonempty string.")
    if not isinstance(record.get("text"), str):
        raise ReportingError(f"Question {qid}: text must be a string.")
    if record.get("type") not in TYPES:
        raise ReportingError(f"Question {qid}: unknown type {record.get('type')!r}.")
    if not isinstance(record.get("difficulty"), str):
        raise ReportingError(f"Question {qid}: difficulty must be a string.")
    if not isinstance(record.get("answerable"), bool):
        raise ReportingError(f"Question {qid}: answerable must be true or false.")
    if record.get("metric_id") is not None and not isinstance(record["metric_id"], str):
        raise ReportingError(f"Question {qid}: metric_id must be a string or null.")
    filters = record.get("filters")
    if not isinstance(filters, dict) or not all(isinstance(v, str) for v in filters.values()):
        raise ReportingError(f"Question {qid}: filters must map names to strings.")
    key = record.get("answer")
    if record["answerable"]:
        if not isinstance(key, dict) or not _number(key.get("tolerance")):
            raise ReportingError(f"Question {qid} has a missing or invalid answer key.")
    elif key is not None:
        raise ReportingError(f"Question {qid} is unanswerable but has an answer key.")
    return record


def _graded(number: int, row: dict[str, Any], run_id: str) -> dict[str, Any]:
    where = f"graded.jsonl line {number}"
    if row.get("run_id") != run_id:
        raise ReportingError(f"{where}: row belongs to run {row.get('run_id')!r}.")
    for name in ("question_id", "model_id", "final_answer", "explanation", "judge_id", "grader_notes"):
        if not isinstance(row.get(name), str):
            raise ReportingError(f"{where}: {name} must be a string.")
    queries = row.get("queries_run")
    if not isinstance(queries, list) or not all(isinstance(q, str) for q in queries):
        raise ReportingError(f"{where}: queries_run must be a list of SQL strings.")
    for name in ("tool_calls", "tokens_in", "tokens_out"):
        if not _count(row.get(name)):
            raise ReportingError(f"{where}: {name} must be a nonnegative integer.")
    for name in ("seconds", "cost_usd"):
        if not _number(row.get(name)) or row[name] < 0:
            raise ReportingError(f"{where}: {name} must be a nonnegative number.")
    if not isinstance(row.get("is_correct"), bool):
        raise ReportingError(f"{where}: is_correct must be true or false.")
    score = row.get("judge_score")
    if score is not None and (type(score) is not int or not 0 <= score <= 4):
        raise ReportingError(f"{where}: judge_score must be an integer from 0 to 4.")
    label = row.get("failure_label")
    if label is not None and label not in LABELS:
        raise ReportingError(f"{where}: unknown failure label {label!r}.")
    if (label is None) != row["is_correct"]:
        raise ReportingError(f"{where}: failure_label must be null exactly when is_correct is true.")
    return row


def _checks(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    report = _read_json(path, "checks.json")
    checks = report.get("checks") if isinstance(report, dict) else None
    if not isinstance(checks, list) or not all(
        isinstance(c, dict)
        and isinstance(c.get("check"), str)
        and isinstance(c.get("table"), str)
        and isinstance(c.get("ids"), list)
        and _count(c.get("count"))
        for c in checks
    ):
        raise ReportingError("The run's checks.json does not follow the check report contract.")
    pairs = [(c["check"], c["table"]) for c in checks]
    if len(set(pairs)) != len(pairs):
        raise ReportingError("The run's checks.json repeats a check and table.")
    return report


def _hand_labels(path: Path, graded: set[tuple[str, str]]) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    labels, seen = [], set()
    for number, record in _read_jsonl(path, "hand_labels.jsonl"):
        where = f"hand_labels.jsonl line {number}"
        pair = (record.get("question_id"), record.get("model_id"))
        if pair not in graded:
            raise ReportingError(f"{where}: {pair[0]!r} × {pair[1]!r} has no graded answer in this run.")
        if pair in seen:
            raise ReportingError(f"{where}: duplicate label for {pair[0]} × {pair[1]}.")
        if not isinstance(record.get("is_correct"), bool):
            raise ReportingError(f"{where}: is_correct must be true or false.")
        label = record.get("failure_label")
        if label is not None and label not in LABELS:
            raise ReportingError(f"{where}: unknown failure label {label!r}.")
        if (label is None) != record["is_correct"]:
            raise ReportingError(f"{where}: failure_label must be null exactly when is_correct is true.")
        notes = record.get("notes", "")
        if not isinstance(notes, str):
            raise ReportingError(f"{where}: notes must be a string.")
        seen.add(pair)
        labels.append({**record, "notes": notes})
    return labels


def _agreement(path: Path) -> dict[str, int] | None:
    if not path.is_file():
        return None
    report = _read_json(path, "agreement.json")
    try:
        counts = {
            "labeled": report["labeled"],
            "agree_correctness": report["correctness"]["agree"],
            "agree_label": report["label"]["agree"],
        }
    except (KeyError, TypeError):
        raise ReportingError("agreement.json needs labeled, correctness.agree and label.agree.") from None
    if not all(_count(v) for v in counts.values()) or max(counts["agree_correctness"], counts["agree_label"]) > counts[
        "labeled"
    ]:
        raise ReportingError("agreement.json holds inconsistent counts.")
    return counts


def _kind(meta: dict[str, Any]) -> tuple[str, str | None]:
    experiment = meta.get("experiment")
    if experiment is not None:
        if not isinstance(experiment, dict) or not isinstance(experiment.get("kind"), str):
            raise ReportingError("run.json experiment must be a record with a kind.")
        if experiment["kind"] == "regression":
            metric_id = experiment.get("metric_id")
            if not isinstance(metric_id, str) or not metric_id:
                raise ReportingError("A regression experiment must name its metric_id in run.json.")
            return REGRESSION, metric_id
        if experiment["kind"] == "planted":
            return PLANTED, None
        return EXPERIMENT, None
    if meta.get("dataset") == "planted_bugs":
        return PLANTED, None
    return BASELINE, None


def load_saved_run(run_id: str) -> SavedRun:
    """Read results/runs/<run_id>/ and refuse anything that is not a complete, graded run."""
    path = run_directory(run_id)
    if not (path / "run.json").is_file():
        raise ReportingError(f"Run {run_id} has no run.json at {path / 'run.json'}.")
    meta = _read_json(path / "run.json", "run.json")
    if not isinstance(meta, dict):
        raise ReportingError("run.json must be a JSON object.")
    if meta.get("run_id") != run_id:
        raise ReportingError(f"run.json records run_id {meta.get('run_id')!r}, not {run_id!r}.")
    if meta.get("status") != "complete":
        raise ReportingError(f"Run {run_id} is not complete (status {meta.get('status')!r}); refusing to export.")
    started = utc_timestamp(meta.get("started_at"), "started_at")
    if meta.get("completed_at") is not None:
        utc_timestamp(meta["completed_at"], "completed_at")
    for name in ("dataset", "dataset_version", "prompt_version", "metrics_version", "questions_sha256"):
        if not isinstance(meta.get(name), str):
            raise ReportingError(f"run.json {name} must be a string.")
    models = {m["id"] for m in _models(meta)}
    kind, broken_metric = _kind(meta)

    bank = path / "questions.jsonl"
    if not bank.is_file():
        raise ReportingError(f"Run {run_id} has no saved questions.jsonl.")
    if hashlib.sha256(bank.read_bytes()).hexdigest() != meta["questions_sha256"].lower():
        raise ReportingError("The saved questions.jsonl does not match questions_sha256 in run.json.")
    questions, ids = [], set()
    for number, record in _read_jsonl(bank, "questions.jsonl"):
        question = _question(number, record)
        if question["question_id"] in ids:
            raise ReportingError(f"Question {question['question_id']} is repeated in questions.jsonl.")
        ids.add(question["question_id"])
        questions.append(question)
    if not questions:
        raise ReportingError("The saved questions.jsonl is empty.")

    graded_path = path / "graded.jsonl"
    if not graded_path.is_file():
        raise ReportingError(f"Run {run_id} has not been graded; graded.jsonl is missing.")
    rows, seen = [], set()
    for number, record in _read_jsonl(graded_path, "graded.jsonl"):
        row = _graded(number, record, run_id)
        pair = (row["question_id"], row["model_id"])
        if pair[0] not in ids:
            raise ReportingError(f"graded.jsonl line {number}: unknown question {pair[0]!r}.")
        if pair[1] not in models:
            raise ReportingError(f"graded.jsonl line {number}: model {pair[1]!r} is not in this run.")
        if pair in seen:
            raise ReportingError(f"graded.jsonl line {number}: duplicate row for {pair[0]} × {pair[1]}.")
        seen.add(pair)
        rows.append(row)
    missing = [(q, m) for q in ids for m in models if (q, m) not in seen]
    if missing:
        sample = ", ".join(f"{q} × {m}" for q, m in sorted(missing)[:5])
        raise ReportingError(f"graded.jsonl is missing {len(missing)} question and model pairs: {sample}.")

    return SavedRun(
        run_id=run_id,
        meta=meta,
        started=started,
        kind=kind,
        broken_metric=broken_metric,
        questions=questions,
        rows=rows,
        checks=_checks(path / "checks.json"),
        hand_labels=_hand_labels(path / "hand_labels.jsonl", seen),
        agreement=_agreement(path / "agreement.json"),
    )
