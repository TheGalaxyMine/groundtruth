"""Read the question bank and the active dataset's check report as exact bytes."""

import json
from pathlib import Path

import yaml

from . import _config
from ._config import single_line
from ._errors import DataCheckError

PLANTED = "planted_bugs"  # the only dataset that may run with a failing report


def read_bank(path: Path) -> tuple[bytes, list[dict]]:
    """Return the bank's bytes and its questions; only `question_id` and `text` are required."""
    data = Path(path).read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"{path} must be UTF-8") from error
    # Split on newlines only: JSON strings may hold U+2028 and other separators.
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    questions: list[dict] = []
    seen: set[str] = set()
    for number, line in enumerate(lines, start=1):
        where = f"{path} line {number}"
        try:
            question = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"{where} is not one JSON object: {error.msg}") from error
        if not isinstance(question, dict):
            raise ValueError(f"{where} is not a JSON object")
        question_id = question.get("question_id")
        if not single_line(question_id):
            raise ValueError(f"{where} needs a nonempty single-line question_id")
        if not isinstance(question.get("text"), str) or not question["text"].strip():
            raise ValueError(f"{where} needs nonempty question text")
        if question_id in seen:
            raise ValueError(f"Duplicate question_id {question_id!r} at {where}")
        seen.add(question_id)
        questions.append(question)
    if not questions:
        raise ValueError(f"{path} contains no questions")
    return data, questions


def read_check_report() -> tuple[bytes, dict]:
    """Return the active report found through datasets.yaml, refusing unsafe data.

    A failing report stops the run unless the active dataset is `planted_bugs`,
    which is loaded only for an intentional quality experiment.
    """
    config = yaml.safe_load(_config.DATASETS_PATH.read_text(encoding="utf-8"))
    report_path = Path(config["check_report"])
    database = Path(config["database"])
    datasets = config.get("datasets") or {}
    if not report_path.is_file():
        raise DataCheckError(
            f"No check report at {report_path}; the dataset load is missing or incomplete. "
            "Run `python -m groundtruth.data --dataset raw` first."
        )
    data = report_path.read_bytes()
    try:
        report = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DataCheckError(f"Unreadable check report {report_path}: {error}") from error
    if (
        not isinstance(report, dict)
        or not isinstance(report.get("dataset"), str)
        or not isinstance(report.get("version"), str)
        or not isinstance(report.get("passed"), bool)
        or not isinstance(report.get("checks"), list)
    ):
        raise DataCheckError(f"{report_path} is not a complete check report")
    entry = datasets.get(report["dataset"])
    if not isinstance(entry, dict) or entry.get("version") != report["version"]:
        raise DataCheckError(
            f"{report_path} describes {report['dataset']} {report['version']}, which config/datasets.yaml"
            " does not list; reload the dataset"
        )
    if not report["passed"] and report["dataset"] != PLANTED:
        failed = [
            check.get("check")
            for check in report["checks"]
            if isinstance(check, dict) and check.get("count")
        ]
        names = ", ".join(dict.fromkeys(map(str, failed))) or "see the report"
        raise DataCheckError(
            f"The {report['dataset']} data failed its checks ({names}); fix the data before running models"
        )
    if not database.is_file():
        raise DataCheckError(f"No database at {database}; load a dataset first")
    return data, report
