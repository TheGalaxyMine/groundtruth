"""The results database: graded history that outlives any dataset reload.

results/groundtruth.duckdb is separate from the active dataset. Each export
replaces one run's rows in a single transaction, so re-exporting never
duplicates an answer and a refused export leaves the stored history as it was.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from ._errors import ReportingError
from ._runfiles import BASELINE, SavedRun

RESULTS_DB = Path("results/groundtruth.duckdb")
SCHEMA_VERSION = "1"

_TABLES = """
CREATE TABLE IF NOT EXISTS meta (key VARCHAR PRIMARY KEY, value VARCHAR);
CREATE TABLE IF NOT EXISTS runs (
    run_id VARCHAR PRIMARY KEY,
    started_at VARCHAR NOT NULL,
    started_utc VARCHAR NOT NULL,
    date VARCHAR NOT NULL,
    completed_at VARCHAR,
    kind VARCHAR NOT NULL,
    broken_metric VARCHAR,
    experiment VARCHAR,
    dataset VARCHAR NOT NULL,
    dataset_version VARCHAR NOT NULL,
    prompt_version VARCHAR NOT NULL,
    metrics_version VARCHAR NOT NULL,
    questions_sha256 VARCHAR NOT NULL,
    models VARCHAR NOT NULL,
    limits VARCHAR,
    agreement_labeled INTEGER,
    agreement_correctness INTEGER,
    agreement_label INTEGER,
    agreement_source VARCHAR,
    exported_at VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS fact_answers (
    run_id VARCHAR NOT NULL,
    question_id VARCHAR NOT NULL,
    model_id VARCHAR NOT NULL,
    metric_id VARCHAR,
    final_answer VARCHAR NOT NULL,
    explanation VARCHAR NOT NULL,
    queries_run VARCHAR NOT NULL,
    tool_calls BIGINT NOT NULL,
    tokens_in BIGINT NOT NULL,
    tokens_out BIGINT NOT NULL,
    seconds DOUBLE NOT NULL,
    cost_usd DOUBLE NOT NULL,
    is_correct BOOLEAN NOT NULL,
    value_found VARCHAR,
    judge_id VARCHAR NOT NULL,
    judge_score INTEGER,
    failure_label VARCHAR,
    grader_notes VARCHAR NOT NULL,
    PRIMARY KEY (run_id, question_id, model_id)
);
CREATE TABLE IF NOT EXISTS run_questions (
    run_id VARCHAR NOT NULL,
    position INTEGER NOT NULL,
    question_id VARCHAR NOT NULL,
    text VARCHAR NOT NULL,
    type VARCHAR NOT NULL,
    difficulty VARCHAR NOT NULL,
    metric_id VARCHAR,
    filters VARCHAR NOT NULL,
    answerable BOOLEAN NOT NULL,
    answer VARCHAR,
    PRIMARY KEY (run_id, question_id)
);
CREATE TABLE IF NOT EXISTS checks (
    run_id VARCHAR NOT NULL,
    position INTEGER NOT NULL,
    check_name VARCHAR NOT NULL,
    table_name VARCHAR NOT NULL,
    count BIGINT NOT NULL,
    ids VARCHAR NOT NULL,
    message VARCHAR,
    dataset VARCHAR,
    dataset_version VARCHAR,
    checked_at VARCHAR,
    PRIMARY KEY (run_id, check_name, table_name)
);
CREATE TABLE IF NOT EXISTS hand_labels (
    run_id VARCHAR NOT NULL,
    question_id VARCHAR NOT NULL,
    model_id VARCHAR NOT NULL,
    is_correct BOOLEAN NOT NULL,
    failure_label VARCHAR,
    notes VARCHAR NOT NULL,
    PRIMARY KEY (run_id, question_id, model_id)
);
CREATE TABLE IF NOT EXISTS fact_kpi (
    metric_id VARCHAR NOT NULL,
    product_id VARCHAR,
    month VARCHAR,
    level VARCHAR NOT NULL,
    value DOUBLE,
    unit VARCHAR NOT NULL,
    dataset_version VARCHAR NOT NULL,
    metrics_version VARCHAR NOT NULL,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS scorecard (
    run_id VARCHAR NOT NULL,
    model_id VARCHAR NOT NULL,
    answers INTEGER NOT NULL,
    correct INTEGER NOT NULL,
    accuracy DOUBLE NOT NULL,
    accuracy_single_metric DOUBLE,
    accuracy_multi_step DOUBLE,
    accuracy_vague DOUBLE,
    accuracy_unanswerable DOUBLE,
    correct_decline_rate DOUBLE,
    unsupported_claim_rate DOUBLE NOT NULL,
    consistency DOUBLE,
    consistency_runs VARCHAR,
    total_cost_usd DOUBLE NOT NULL,
    cost_per_correct_usd DOUBLE,
    median_seconds DOUBLE NOT NULL,
    most_common_failure_label VARCHAR,
    hand_labeled INTEGER,
    judge_agreement_correctness DOUBLE,
    judge_agreement_label DOUBLE,
    previous_run_id VARCHAR,
    accuracy_change DOUBLE,
    PRIMARY KEY (run_id, model_id)
);
"""

SCORECARD_COLUMNS = (
    "run_id", "model_id", "answers", "correct", "accuracy", "accuracy_single_metric", "accuracy_multi_step",
    "accuracy_vague", "accuracy_unanswerable", "correct_decline_rate", "unsupported_claim_rate", "consistency",
    "consistency_runs", "total_cost_usd", "cost_per_correct_usd", "median_seconds", "most_common_failure_label",
    "hand_labeled", "judge_agreement_correctness", "judge_agreement_label", "previous_run_id", "accuracy_change",
)
KPI_COLUMNS = ("metric_id", "product_id", "month", "level", "value", "unit", "dataset_version", "metrics_version")


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def results_path() -> Path:
    return Path.cwd() / RESULTS_DB


def open_results(*, read_only: bool = False, path: Path | None = None) -> duckdb.DuckDBPyConnection:
    path = results_path() if path is None else path
    if read_only:
        if not path.is_file():
            raise ReportingError(f"No results database at {RESULTS_DB}; export a run first.")
        return duckdb.connect(str(path), read_only=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = duckdb.connect(str(path))
    try:
        db.execute(_TABLES)
        stored = db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if stored is None:
            db.execute("INSERT INTO meta VALUES ('schema_version', ?)", [SCHEMA_VERSION])
        elif stored[0] != SCHEMA_VERSION:
            raise ReportingError(
                f"{RESULTS_DB} uses schema version {stored[0]}, but this code writes {SCHEMA_VERSION}."
            )
    except BaseException:
        db.close()
        raise
    return db


def stored_kpi_count() -> int:
    """Rows of fact_kpi already stored, without creating the database."""
    path = results_path()
    if not path.is_file():
        return 0
    with duckdb.connect(str(path), read_only=True) as db:
        exists = db.execute(
            "SELECT count(*) FROM duckdb_tables() WHERE schema_name = 'main' AND table_name = 'fact_kpi'"
        ).fetchone()[0]
        return db.execute("SELECT count(*) FROM fact_kpi").fetchone()[0] if exists else 0


def _model_record(record: dict[str, Any]) -> dict[str, Any]:
    """The run's model record without environment variable names or endpoints."""
    kept = {key: record.get(key) for key in ("id", "provider", "model")}
    kept["resolved_versions"] = list(record.get("resolved_versions") or [])
    for key in ("input_usd_per_million", "output_usd_per_million"):
        kept[key] = record.get(key)
    return kept


def _agreement(saved: SavedRun) -> tuple[int | None, int | None, int | None, str | None]:
    if saved.hand_labels:
        graded = {(r["question_id"], r["model_id"]): r for r in saved.rows}
        correctness = label = 0
        for hand in saved.hand_labels:
            row = graded[(hand["question_id"], hand["model_id"])]
            correctness += hand["is_correct"] == row["is_correct"]
            label += hand["failure_label"] == row["failure_label"]
        return len(saved.hand_labels), correctness, label, "hand_labels.jsonl"
    if saved.agreement is not None:
        a = saved.agreement
        return a["labeled"], a["agree_correctness"], a["agree_label"], "agreement.json"
    return None, None, None, None


def store_run(db: duckdb.DuckDBPyConnection, saved: SavedRun) -> None:
    """Replace every stored row of this run in one transaction."""
    meta = saved.meta
    run_id = saved.run_id
    labeled, agree_correctness, agree_label, source = _agreement(saved)
    metric_of = {q["question_id"]: q.get("metric_id") for q in saved.questions}
    db.execute("BEGIN TRANSACTION")
    try:
        for table in ("runs", "fact_answers", "run_questions", "checks", "hand_labels"):
            db.execute(f"DELETE FROM {table} WHERE run_id = ?", [run_id])
        db.execute(
            "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                run_id,
                meta["started_at"],
                saved.started.isoformat(timespec="microseconds"),
                saved.started.date().isoformat(),
                meta.get("completed_at"),
                saved.kind,
                saved.broken_metric,
                None if meta.get("experiment") is None else dumps(meta["experiment"]),
                meta["dataset"],
                meta["dataset_version"],
                meta["prompt_version"],
                meta["metrics_version"],
                meta["questions_sha256"].lower(),
                dumps([_model_record(m if isinstance(m, dict) else {"id": m}) for m in meta["models"]]),
                None if meta.get("limits") is None else dumps(meta["limits"]),
                labeled,
                agree_correctness,
                agree_label,
                source,
                datetime.now(UTC).isoformat(timespec="seconds"),
            ],
        )
        db.executemany(
            "INSERT INTO fact_answers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                [
                    run_id, r["question_id"], r["model_id"], metric_of[r["question_id"]], r["final_answer"],
                    r["explanation"], dumps(r["queries_run"]), r["tool_calls"], r["tokens_in"], r["tokens_out"],
                    float(r["seconds"]), float(r["cost_usd"]), r["is_correct"],
                    None if r.get("value_found") is None else dumps(r["value_found"]),
                    r["judge_id"], r.get("judge_score"), r["failure_label"], r["grader_notes"],
                ]
                for r in saved.rows
            ],
        )
        db.executemany(
            "INSERT INTO run_questions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                [
                    run_id, position, q["question_id"], q["text"], q["type"], q["difficulty"], q.get("metric_id"),
                    dumps(q["filters"]), q["answerable"], None if q.get("answer") is None else dumps(q["answer"]),
                ]
                for position, q in enumerate(saved.questions)
            ],
        )
        if saved.checks is not None:
            report = saved.checks
            rows = [
                [
                    run_id, position, c["check"], c["table"], c["count"], dumps(c["ids"]), c.get("message"),
                    report.get("dataset"), report.get("version"), report.get("checked_at"),
                ]
                for position, c in enumerate(report["checks"])
            ]
            if rows:
                db.executemany("INSERT INTO checks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        if saved.hand_labels:
            db.executemany(
                "INSERT INTO hand_labels VALUES (?, ?, ?, ?, ?, ?)",
                [
                    [run_id, h["question_id"], h["model_id"], h["is_correct"], h["failure_label"], h["notes"]]
                    for h in saved.hand_labels
                ],
            )
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def replace_kpis(db: duckdb.DuckDBPyConnection, rows: list[dict[str, Any]]) -> None:
    db.execute("BEGIN TRANSACTION")
    try:
        db.execute("DELETE FROM fact_kpi")
        db.executemany(
            "INSERT INTO fact_kpi VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [[row[c] for c in KPI_COLUMNS] + [position] for position, row in enumerate(rows)],
        )
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def replace_scorecard(db: duckdb.DuckDBPyConnection, cards: list[dict[str, Any]]) -> None:
    db.execute("BEGIN TRANSACTION")
    try:
        db.execute("DELETE FROM scorecard")
        if cards:
            marks = ", ".join("?" for _ in SCORECARD_COLUMNS)
            rows = [[c[k] for k in SCORECARD_COLUMNS] for c in cards]
            db.executemany(f"INSERT INTO scorecard VALUES ({marks})", rows)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def fetch(db: duckdb.DuckDBPyConnection, sql: str, parameters: list | None = None) -> list[dict[str, Any]]:
    result = db.execute(sql, parameters or [])
    columns = [c[0] for c in result.description]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def ordered_runs(db: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Every stored run in chronological order, with run and baseline numbers."""
    runs = fetch(db, "SELECT * FROM runs ORDER BY started_utc, run_id")
    baseline = 0
    for number, run in enumerate(runs, start=1):
        run["run_number"] = number
        if run["kind"] == BASELINE:
            baseline += 1
            run["baseline_number"] = baseline
        else:
            run["baseline_number"] = None
        run["models"] = json.loads(run["models"])
    return runs
