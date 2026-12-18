"""Load and validate one saved run directory. Grading refuses anything incomplete."""

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from ._errors import GRADED_FIELDS, GradingError
from ._parse import finite_number, load_json

_RUN_ID = re.compile(r"\d{4}-\d{2}-\d{2}(?:-\d{2,})?")
_TYPES = {"single_metric", "multi_step", "vague", "unanswerable"}
_STEP_TYPES = {"assistant", "tool_call", "error"}
_PROVIDERS = {"anthropic", "openai", "google", "ollama"}

Pair = tuple[str, str]


def run_directory(run_id: str) -> Path:
    """Resolve results/runs/<run_id> after checking the contract's naming rule."""
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise GradingError(f"Invalid run_id {run_id!r}: expected YYYY-MM-DD or YYYY-MM-DD-NN.")
    try:
        date.fromisoformat(run_id[:10])
    except ValueError:
        raise GradingError(f"Invalid run_id {run_id!r}: not a calendar date.") from None
    return Path.cwd() / "results" / "runs" / run_id


def read_jsonl(path: Path, name: str) -> list[tuple[int, dict[str, Any]]]:
    """Return (line number, object) pairs. Blank lines are skipped."""
    records = []
    try:
        lines = path.read_text(encoding="utf-8").split("\n")
    except UnicodeDecodeError:
        raise GradingError(f"{name} is not valid UTF-8.") from None
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            record = load_json(line)
        except ValueError as exc:
            raise GradingError(f"{name} line {number}: invalid JSON ({exc}).") from None
        if not isinstance(record, dict):
            raise GradingError(f"{name} line {number}: expected a JSON object.")
        records.append((number, record))
    return records


def json_line(record: dict[str, Any]) -> str:
    """One JSONL line. U+2028 and U+2029 are escaped so naive line splitters stay safe."""
    text = json.dumps(record, ensure_ascii=False, allow_nan=False)
    return text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029") + "\n"


def write_atomic(path: Path, text: str) -> None:
    """Publish a complete file or nothing."""
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _key(qid: str, key: Any) -> dict[str, Any]:
    problem = GradingError(f"Question {qid} has a missing or invalid answer key.")
    if not isinstance(key, dict):
        raise problem
    tolerance = key.get("tolerance")
    if not finite_number(tolerance) or tolerance < 0:
        raise problem
    if "columns" in key or "rows" in key:
        columns, rows = key.get("columns"), key.get("rows")
        if (
            set(key) != {"columns", "rows", "tolerance"}
            or not isinstance(columns, list)
            or not columns
            or not all(isinstance(c, str) and c for c in columns)
            or len(set(columns)) != len(columns)
            or not isinstance(rows, list)
            or not all(isinstance(r, list) and len(r) == len(columns) for r in rows)
            or not all(
                cell is None or isinstance(cell, (str, bool)) or finite_number(cell)
                for row in rows
                for cell in row
            )
        ):
            raise problem
        return key
    if set(key) != {"value", "tolerance"} or not finite_number(key["value"]):
        raise problem
    return key


def _question(number: int, record: dict[str, Any]) -> dict[str, Any]:
    qid = record.get("question_id")
    where = f"questions.jsonl line {number}"
    if not isinstance(qid, str) or not qid:
        raise GradingError(f"{where}: question_id must be a nonempty string.")
    if not isinstance(record.get("text"), str):
        raise GradingError(f"Question {qid}: text must be a string.")
    if record.get("type") not in _TYPES:
        raise GradingError(f"Question {qid}: unknown type {record.get('type')!r}.")
    if not isinstance(record.get("answerable"), bool):
        raise GradingError(f"Question {qid}: answerable must be true or false.")
    metric_id = record.get("metric_id")
    if metric_id is not None and not isinstance(metric_id, str):
        raise GradingError(f"Question {qid}: metric_id must be a string or null.")
    filters = record.get("filters")
    if not isinstance(filters, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in filters.items()
    ):
        raise GradingError(f"Question {qid}: filters must map names to strings.")
    if record["answerable"]:
        _key(qid, record.get("answer"))
    elif record.get("answer") is not None:
        raise GradingError(f"Question {qid} is unanswerable but has an answer key.")
    return record


def _steps(where: str, steps: Any) -> list[dict[str, Any]]:
    if not isinstance(steps, list):
        raise GradingError(f"{where}: steps must be a list.")
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict) or step.get("type") not in _STEP_TYPES:
            raise GradingError(f"{where}: step {index} has an unknown type.")
        if step["type"] == "tool_call" and (
            not isinstance(step.get("tool"), str)
            or step.get("status") not in ("ok", "error")
            or not isinstance(step.get("output"), (str, type(None)))
        ):
            raise GradingError(f"{where}: step {index} is not a valid tool call.")
        if step["type"] == "assistant" and not isinstance(step.get("text"), str):
            raise GradingError(f"{where}: step {index} needs assistant text.")
        if step["type"] == "error" and not isinstance(step.get("message"), str):
            raise GradingError(f"{where}: step {index} needs an error message.")
    return steps


@dataclass
class Run:
    run_id: str
    path: Path
    meta: dict[str, Any]
    questions: dict[str, dict[str, Any]]
    answers: list[dict[str, Any]]
    models: dict[str, dict[str, Any]]
    tool_calls: dict[Pair, list[dict[str, Any]]]
    transcripts: dict[Pair, list[dict[str, Any]]] | None
    checks: dict[str, Any] | None
    checks_note: str
    fingerprints: dict[Path, str | None] = field(default_factory=dict)

    def verify_unchanged(self) -> None:
        for path, expected in self.fingerprints.items():
            if digest(path) != expected:
                raise GradingError(f"{path.name} changed while grading; nothing was written.")


def _models(meta: dict[str, Any], configured: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    entries = meta.get("models")
    if not isinstance(entries, list) or not entries:
        raise GradingError("run.json must list the run's models.")
    models: dict[str, dict[str, Any]] = {}
    for entry in entries:
        record = {"id": entry} if isinstance(entry, str) else entry
        if not isinstance(record, dict) or not isinstance(record.get("id"), str):
            raise GradingError("run.json models must be records with an id.")
        if record["id"] in models:
            raise GradingError(f"run.json lists model {record['id']!r} twice.")
        # Prefer the run's own record, which may hold a resolved version.
        models[record["id"]] = {**configured.get(record["id"], {}), **record}
    return models


def _check_report(path: Path) -> tuple[dict[str, Any] | None, str]:
    if not path.exists():
        return None, "the run's checks.json is missing"
    try:
        report = load_json(path.read_text(encoding="utf-8"))
    except ValueError:
        return None, "the run's checks.json is not valid JSON"
    checks = report.get("checks") if isinstance(report, dict) else None
    if not isinstance(checks, list) or not all(
        isinstance(c, dict)
        and isinstance(c.get("check"), str)
        and isinstance(c.get("table"), str)
        and isinstance(c.get("ids"), list)
        and all(isinstance(i, str) for i in c["ids"])
        and isinstance(c.get("count"), int)
        for c in checks
    ):
        return None, "the run's checks.json does not follow the check report contract"
    return report, ""


def load_models_config() -> tuple[dict[str, dict[str, Any]], list[str]]:
    path = Path("config/models.yaml")
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise GradingError(f"Cannot read {path}: {exc}") from None
    models = config.get("models") if isinstance(config, dict) else None
    judges = config.get("judge_models") if isinstance(config, dict) else None
    if not isinstance(models, list) or not isinstance(judges, list):
        raise GradingError(f"{path} needs models and judge_models lists.")
    configured = {}
    for record in models:
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("id"), str)
            or record.get("provider") not in _PROVIDERS
            or not isinstance(record.get("model"), str)
        ):
            raise GradingError(f"{path}: every model needs an id, a known provider and a model.")
        configured[record["id"]] = record
    for judge in judges:
        if judge not in configured:
            raise GradingError(f"Judge model {judge!r} in judge_models is not configured in {path}.")
    return configured, list(judges)


def load_run(run_id: str, configured: dict[str, dict[str, Any]]) -> Run:
    path = run_directory(run_id)
    files = {name: path / name for name in (
        "run.json", "questions.jsonl", "answers.jsonl", "tool_calls.jsonl",
        "transcripts.jsonl", "checks.json", "errors.jsonl",
    )}
    if not files["run.json"].is_file():
        raise GradingError(f"Run {run_id} has no run.json at {files['run.json']}.")
    fingerprints = {file: digest(file) for file in files.values()}

    try:
        meta = load_json(files["run.json"].read_text(encoding="utf-8"))
    except ValueError as exc:
        raise GradingError(f"run.json is not valid JSON ({exc}).") from None
    if not isinstance(meta, dict):
        raise GradingError("run.json must be a JSON object.")
    if meta.get("run_id") != run_id:
        raise GradingError(f"run.json records run_id {meta.get('run_id')!r}, not {run_id!r}.")
    if meta.get("status") != "complete":
        raise GradingError(
            f"Run {run_id} is not complete (status {meta.get('status')!r}); refusing to grade."
        )
    if files["errors.jsonl"].exists():
        failed = read_jsonl(files["errors.jsonl"], "errors.jsonl")
        if failed:
            raise GradingError(
                f"errors.jsonl lists {len(failed)} failed provider pairs; "
                "failures are never graded as declines or misses."
            )
    expected = meta.get("questions_sha256")
    if not files["questions.jsonl"].is_file():
        raise GradingError(f"Run {run_id} has no saved questions.jsonl.")
    if not isinstance(expected, str) or expected.lower() != fingerprints[files["questions.jsonl"]]:
        raise GradingError("The saved questions.jsonl does not match questions_sha256 in run.json.")

    questions: dict[str, dict[str, Any]] = {}
    for number, record in read_jsonl(files["questions.jsonl"], "questions.jsonl"):
        question = _question(number, record)
        if question["question_id"] in questions:
            raise GradingError(f"Question {question['question_id']} is repeated in questions.jsonl.")
        questions[question["question_id"]] = question
    if not questions:
        raise GradingError("The saved questions.jsonl is empty.")

    models = _models(meta, configured)
    if not files["answers.jsonl"].is_file():
        raise GradingError(f"Run {run_id} has no answers.jsonl.")
    answers, seen = [], set()
    for number, record in read_jsonl(files["answers.jsonl"], "answers.jsonl"):
        where = f"answers.jsonl line {number}"
        if record.get("run_id") != run_id:
            raise GradingError(f"{where}: answer belongs to run {record.get('run_id')!r}.")
        pair = (record.get("question_id"), record.get("model_id"))
        if pair[0] not in questions:
            raise GradingError(f"{where}: answer to unknown question {pair[0]!r}.")
        if pair[1] not in models:
            raise GradingError(f"{where}: answer from model {pair[1]!r}, which is not in this run.")
        if pair in seen:
            raise GradingError(f"{where}: duplicate answer for {pair[0]} × {pair[1]}.")
        for name in ("final_answer", "explanation"):
            if not isinstance(record.get(name), str):
                raise GradingError(f"{where}: {name} must be a string.")
        queries = record.get("queries_run")
        if not isinstance(queries, list) or not all(isinstance(q, str) for q in queries):
            raise GradingError(f"{where}: queries_run must be a list of SQL strings.")
        for name in GRADED_FIELDS:
            if name in record:
                raise GradingError(f"{where}: field {name} would be overwritten by grading.")
        seen.add(pair)
        answers.append(record)
    missing = [(q, m) for q in questions for m in models if (q, m) not in seen]
    if missing:
        sample = ", ".join(f"{q} × {m}" for q, m in missing[:5])
        raise GradingError(f"answers.jsonl is missing {len(missing)} question and model pairs: {sample}.")

    tool_calls: dict[Pair, list[dict[str, Any]]] = {}
    if files["tool_calls.jsonl"].exists():
        for _, entry in read_jsonl(files["tool_calls.jsonl"], "tool_calls.jsonl"):
            pair = (entry.get("question_id"), entry.get("model_id"))
            if entry.get("run_id") == run_id and pair in seen:
                tool_calls.setdefault(pair, []).append(entry)

    transcripts = None
    if files["transcripts.jsonl"].exists():
        transcripts = {}
        for number, record in read_jsonl(files["transcripts.jsonl"], "transcripts.jsonl"):
            where = f"transcripts.jsonl line {number}"
            pair = (record.get("question_id"), record.get("model_id"))
            if record.get("run_id") != run_id or pair not in seen:
                raise GradingError(f"{where}: transcript for an unknown pair {pair}.")
            if pair in transcripts:
                raise GradingError(f"{where}: duplicate transcript for {pair[0]} × {pair[1]}.")
            transcripts[pair] = _steps(where, record.get("steps"))

    checks, checks_note = _check_report(files["checks.json"])
    return Run(
        run_id=run_id,
        path=path,
        meta=meta,
        questions=questions,
        answers=answers,
        models=models,
        tool_calls=tool_calls,
        transcripts=transcripts,
        checks=checks,
        checks_note=checks_note,
        fingerprints=fingerprints,
    )


def judge_for(model_id: str, respondent: dict[str, Any], configured: dict[str, dict[str, Any]],
              judges: Iterable[str]) -> dict[str, Any]:
    """First configured judge that is neither the respondent nor the same provider model."""
    # The run may record a resolved version, so compare with the configured name too.
    same = {
        (record.get("provider"), record.get("model"))
        for record in (respondent, configured.get(model_id, {}))
    }
    for judge_id in judges:
        judge = configured[judge_id]
        if judge_id == model_id or (judge["provider"], judge["model"]) in same:
            continue
        return judge
    raise GradingError(
        f"No judge in judge_models is independent of {model_id!r}; a model may not grade its own answers."
    )
