"""export(run_id): store a graded run once, then refresh the Power BI tables and the scoreboard.

`rebuild_history(run_ids)` builds a fresh results database from stored run
directories, computing fact_kpi once, then refreshes the same files. The
nightly job uses it because the results branch keeps run archives, not the
database.
"""

import json
import os
import sys
import tempfile
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from groundtruth import metrics
from groundtruth.grader import LABELS

from ._csvout import json_cell, write_csv
from ._errors import ReportingError
from ._kpi import checked_raw, compute_kpis
from ._measures import SCOREBOARD_COLUMNS, scoreboard, scorecards
from ._runfiles import load_saved_run
from ._store import (
    KPI_COLUMNS,
    fetch,
    open_results,
    ordered_runs,
    replace_kpis,
    replace_scorecard,
    results_path,
    store_run,
    stored_kpi_count,
)

EXPORTS = Path("results/exports")
SCOREBOARD = Path("results/scoreboard.csv")
MODELS = Path("config/models.yaml")

# The fixed taxonomy from the contract: where each kind of miss is fixed, and its evidence.
FIX_OWNERS = {
    "Misread question": ("Agent instructions", "Answered a different question or period"),
    "Wrong metric": ("Agent instructions", "Chose a different calculation from the shared metric"),
    "Bad query logic": ("Agent instructions or schema hints", "Used an incorrect join, filter or grouping"),
    "Made-up field": ("Schema descriptions", "Referenced a nonexistent column or table"),
    "Unsupported claim": ("Agent instructions", "Made an assertion the evidence does not support"),
    "Should have declined": ("Agent instructions", "Gave an answer to an unanswerable question"),
    "Unclear definition": ("Metric definitions", "The wording genuinely allows competing definitions"),
    "Bad data": ("Data pipeline", "The correct calculation on damaged rows explains the miss"),
}

FACT_ANSWERS = (
    "run_id", "question_id", "model_id", "metric_id", "final_answer", "explanation", "queries_run",
    "tool_calls", "tokens_in", "tokens_out", "seconds", "cost_usd", "is_correct", "value_found",
    "judge_id", "judge_score", "failure_label", "grader_notes", "hand_is_correct", "hand_failure_label",
)
DIM_METRIC = ("metric_id", "name", "description", "unit", "grain", "filters", "sql")
DIM_QUESTION = ("question_id", "text", "type", "difficulty", "metric_id", "filters", "answerable", "answer",
                "answer_value", "tolerance")
DIM_MODEL = ("model_id", "provider", "model", "model_version", "input_usd_per_million", "output_usd_per_million",
             "configured")
DIM_RUN = ("run_id", "run_number", "baseline_number", "date", "started_at", "completed_at", "kind",
           "broken_metric", "dataset", "dataset_version", "prompt_version", "metrics_version", "questions_sha256",
           "models", "judge_ids", "hand_labeled", "judge_agreement_correctness", "judge_agreement_label")
DIM_FAILURE_LABEL = ("failure_label", "fix_owner", "evidence", "sort_order")
CHECKS = ("run_id", "check", "table", "count", "passed", "ids", "message", "dataset", "dataset_version",
          "checked_at")


def _catalog() -> list[dict[str, Any]]:
    try:
        return [metrics.get_metric(m["id"]) for m in metrics.list_metrics()]
    except (OSError, ValueError) as exc:
        raise ReportingError(f"Cannot read the metric catalog for dim_metric: {exc}") from exc


def _configured_models() -> list[dict[str, Any]]:
    if not MODELS.is_file():
        return []
    try:
        config = yaml.safe_load(MODELS.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ReportingError(f"Cannot read {MODELS}: {exc}") from exc
    models = config.get("models") if isinstance(config, dict) else None
    if not isinstance(models, list) or not all(isinstance(m, dict) and isinstance(m.get("id"), str) for m in models):
        raise ReportingError(f"{MODELS} must list models with an id.")
    return models


def _rate(agree: int | None, labeled: int | None) -> float | None:
    return None if agree is None or not labeled else agree / labeled


def _kpi_rows(*, fresh: bool = False) -> list[dict[str, Any]] | None:
    database, version, reason = checked_raw()
    if database is not None:
        return compute_kpis(database, version)
    if fresh or stored_kpi_count() == 0:
        raise ReportingError(
            f"fact_kpi needs checked raw data, but {reason}. "
            "Run `python -m groundtruth.data --dataset raw`, then export again."
        )
    print(f"export: kept the stored fact_kpi because {reason}.", file=sys.stderr)
    return None


def export(run_id: str) -> Path:
    """Store the graded run once, refresh results/exports/ and results/scoreboard.csv, and return the exports."""
    saved = load_saved_run(run_id)
    kpis = _kpi_rows()
    catalog = _catalog()
    configured = _configured_models()
    with open_results() as db:
        store_run(db, saved)
        if kpis is not None:
            replace_kpis(db, kpis)
    return _refresh(catalog, configured)


def rebuild_history(run_ids: Sequence[str]) -> Path | None:
    """Replace results/groundtruth.duckdb with exactly these runs and refresh the exports.

    Every run is validated before anything changes, and the new database is
    built aside and swapped in whole, so a refused rebuild leaves the old one.
    With no runs, the database is removed and the exports are left alone.
    """
    saved = [load_saved_run(run_id) for run_id in run_ids]
    final = results_path()
    if not saved:
        for path in (final, final.with_name(final.name + ".wal")):
            path.unlink(missing_ok=True)
        return None
    kpis = _kpi_rows(fresh=True)
    catalog = _catalog()
    configured = _configured_models()
    final.parent.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=".rebuild-", dir=final.parent))
    try:
        built = scratch / final.name
        with open_results(path=built) as db:
            for run in saved:
                store_run(db, run)
            replace_kpis(db, kpis)
        # A stale write-ahead log would replay onto the new file.
        final.with_name(final.name + ".wal").unlink(missing_ok=True)
        os.replace(built, final)
    finally:
        for leftover in scratch.iterdir():
            leftover.unlink()
        scratch.rmdir()
    return _refresh(catalog, configured)


def _refresh(catalog: list[dict[str, Any]], configured: list[dict[str, Any]]) -> Path:
    """Recompute the scorecard and rewrite every export from the stored history."""
    with open_results() as db:
        runs = ordered_runs(db)
        answers = fetch(db, "SELECT * FROM fact_answers")
        questions = fetch(db, "SELECT * FROM run_questions ORDER BY run_id, position")
        hands = fetch(db, "SELECT * FROM hand_labels")
        cards = scorecards(runs, answers, questions, hands)
        replace_scorecard(db, cards)
        kpi_rows = fetch(db, "SELECT * FROM fact_kpi ORDER BY position")
        checks = fetch(db, "SELECT * FROM checks")

    root = Path.cwd()
    exports = root / EXPORTS
    order = {run["run_id"]: run["run_number"] for run in runs}
    position = {(q["run_id"], q["question_id"]): q["position"] for q in questions}
    hand = {(h["run_id"], h["question_id"], h["model_id"]): h for h in hands}

    answers.sort(key=lambda r: (order[r["run_id"]], r["model_id"], position[(r["run_id"], r["question_id"])]))
    write_csv(exports / "fact_answers.csv", FACT_ANSWERS, (
        [
            r["run_id"], r["question_id"], r["model_id"], r["metric_id"], r["final_answer"], r["explanation"],
            r["queries_run"], r["tool_calls"], r["tokens_in"], r["tokens_out"], r["seconds"], r["cost_usd"],
            r["is_correct"], json_cell(r["value_found"]), r["judge_id"], r["judge_score"], r["failure_label"],
            r["grader_notes"],
            hand.get((r["run_id"], r["question_id"], r["model_id"]), {}).get("is_correct"),
            hand.get((r["run_id"], r["question_id"], r["model_id"]), {}).get("failure_label"),
        ]
        for r in answers
    ))

    write_csv(exports / "fact_kpi.csv", KPI_COLUMNS, ([row[c] for c in KPI_COLUMNS] for row in kpi_rows))

    write_csv(exports / "dim_metric.csv", DIM_METRIC, (
        [m["id"], m["name"], m["description"], m["unit"], m["grain"], m["filters"], m["sql"]] for m in catalog
    ))

    # The latest saved copy of each question; IDs change whenever a question's meaning does.
    latest: dict[str, dict[str, Any]] = {}
    for q in sorted(questions, key=lambda q: (order[q["run_id"]], q["position"])):
        latest[q["question_id"]] = q
    dim_questions = []
    for q in latest.values():
        key = None if q["answer"] is None else json.loads(q["answer"])
        scalar = isinstance(key, dict) and "value" in key
        dim_questions.append([
            q["question_id"], q["text"], q["type"], q["difficulty"], q["metric_id"], q["filters"], q["answerable"],
            q["answer"] or "", key["value"] if scalar else None,
            key.get("tolerance") if isinstance(key, dict) else None,
        ])
    write_csv(exports / "dim_question.csv", DIM_QUESTION, dim_questions)

    seen_in_runs: dict[str, dict[str, Any]] = {}
    for run in runs:
        for model in run["models"]:
            seen_in_runs[model["id"]] = model
    models = []
    for record in configured:
        recorded = seen_in_runs.get(record["id"], {})
        versions = recorded.get("resolved_versions") or []
        models.append([
            record["id"], record.get("provider"), record.get("model"),
            versions[-1] if versions else record.get("model"),
            record.get("input_usd_per_million"), record.get("output_usd_per_million"), True,
        ])
    for model_id in sorted(set(seen_in_runs) - {m["id"] for m in configured}):
        record = seen_in_runs[model_id]
        versions = record.get("resolved_versions") or []
        models.append([
            model_id, record.get("provider"), record.get("model"), versions[-1] if versions else record.get("model"),
            record.get("input_usd_per_million"), record.get("output_usd_per_million"), False,
        ])
    write_csv(exports / "dim_model.csv", DIM_MODEL, models)

    judges = defaultdict(set)
    for r in answers:
        judges[r["run_id"]].add(r["judge_id"])
    write_csv(exports / "dim_run.csv", DIM_RUN, (
        [
            run["run_id"], run["run_number"], run["baseline_number"], run["date"], run["started_at"],
            run["completed_at"], run["kind"], run["broken_metric"], run["dataset"], run["dataset_version"],
            run["prompt_version"], run["metrics_version"], run["questions_sha256"], run["models"],
            sorted(judges[run["run_id"]]), run["agreement_labeled"],
            _rate(run["agreement_correctness"], run["agreement_labeled"]),
            _rate(run["agreement_label"], run["agreement_labeled"]),
        ]
        for run in runs
    ))

    write_csv(exports / "dim_failure_label.csv", DIM_FAILURE_LABEL, (
        [label, FIX_OWNERS[label][0], FIX_OWNERS[label][1], index] for index, label in enumerate(LABELS, start=1)
    ))

    checks.sort(key=lambda c: (order[c["run_id"]], c["position"]))
    write_csv(exports / "checks.csv", CHECKS, (
        [
            c["run_id"], c["check_name"], c["table_name"], c["count"], c["count"] == 0, c["ids"], c["message"],
            c["dataset"], c["dataset_version"], c["checked_at"],
        ]
        for c in checks
    ))

    board = scoreboard(runs, cards)
    write_csv(root / SCOREBOARD, SCOREBOARD_COLUMNS, ([row[c] for c in SCOREBOARD_COLUMNS] for row in board))
    return exports
