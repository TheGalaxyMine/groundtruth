import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

import duckdb
import yaml

from groundtruth import data, metrics

from ._generate import generate
from ._handwritten import handwritten


def _identity(path: Path) -> tuple[int, ...]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _verify(pinned: dict[Path, tuple[int, ...]]) -> None:
    for path, identity in pinned.items():
        if _identity(path) != identity:
            raise ValueError(f"{path} changed while building the bank")


def _checked_raw() -> tuple[Path, dict[Path, tuple[int, ...]]]:
    config_path = Path("config/datasets.yaml")
    pinned = {config_path: _identity(config_path)}
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    database = Path(config["database"])
    report = Path(config["check_report"])
    # Pin the database *before* the recheck. A new load could finish between
    # run_checks publishing a passing report and returning it to this caller.
    pinned[database] = _identity(database)
    # A load publishes the report last. A recheck must never complete an interrupted load.
    if report.stat().st_mtime_ns < database.stat().st_mtime_ns:
        raise ValueError("The check report predates the active database")
    saved = json.loads(report.read_text(encoding="utf-8"))
    if (
        not isinstance(saved, dict)
        or saved.get("dataset") != "raw"
        or saved.get("version") != config["datasets"]["raw"]["version"]
        or saved.get("passed") is not True
        or not isinstance(saved.get("checks"), list)
        or not saved["checks"]
        or any(
            not isinstance(check, dict)
            or type(check.get("count")) is not int
            or check["count"] != 0
            or check.get("ids") != []
            for check in saved["checks"]
        )
        or not isinstance(saved.get("checked_at"), str)
    ):
        raise ValueError("A complete, passing raw check report is required")
    checked_at = datetime.fromisoformat(saved["checked_at"])
    if checked_at.utcoffset() != timedelta(0) or checked_at > datetime.now(UTC):
        raise ValueError("Invalid UTC check timestamp")

    # A passing report could have been copied from an earlier load.
    fresh = data.run_checks()
    pinned[report] = _identity(report)
    _verify(pinned)
    if json.loads(report.read_text(encoding="utf-8")) != fresh:
        raise ValueError("The published check report does not match the recheck")
    if fresh["passed"] is not True or any(
        saved.get(field) != fresh[field] for field in ("dataset", "version", "checks")
    ):
        raise ValueError("The active data no longer matches the passing raw report")
    return database, pinned


def build_testbank() -> Path:
    """Recheck the clean dataset, compute every key and atomically publish the bank."""
    catalog = {m["id"]: metrics.get_metric(m["id"]) for m in metrics.list_metrics()}
    database, pinned = _checked_raw()
    cases = handwritten(database, catalog)
    _verify(pinned)
    with duckdb.connect(str(database), read_only=True) as db:
        generated = generate(db, catalog, cases)
    _verify(pinned)
    questions = generated + cases
    if len({q["question_id"] for q in questions}) != len(questions):
        raise ValueError("Duplicate question ID")

    path = Path.cwd() / "questions/generated/questions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            for question in questions:
                json.dump(question, stream, ensure_ascii=False, sort_keys=True, allow_nan=False)
                stream.write("\n")
            # NamedTemporaryFile creates 0600; publish a normally readable file.
            os.chmod(stream.fileno(), 0o644)
            stream.flush()
            os.fsync(stream.fileno())
        _verify(pinned)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path
