"""export(run_id): one stored row per answer, history across reloads and the contracted CSVs."""

import json
import os
import re
import shutil
from statistics import mean

import pytest
from reporting_helpers import (
    BANK,
    FIX_OWNERS,
    LABELS,
    MONTHS,
    PRODUCTS,
    TABLE_KEY,
    check_report,
    graded,
    outcomes,
)

from groundtruth import metrics
from groundtruth.reporting import ReportingError, export

FACT_ANSWERS = [
    "run_id", "question_id", "model_id", "metric_id", "final_answer", "explanation", "queries_run",
    "tool_calls", "tokens_in", "tokens_out", "seconds", "cost_usd", "is_correct", "value_found",
    "judge_id", "judge_score", "failure_label", "grader_notes", "hand_is_correct", "hand_failure_label",
]
HEADERS = {
    "fact_answers.csv": FACT_ANSWERS,
    "fact_kpi.csv": ["metric_id", "product_id", "month", "level", "value", "unit", "dataset_version",
                     "metrics_version"],
    "dim_metric.csv": ["metric_id", "name", "description", "unit", "grain", "filters", "sql"],
    "dim_question.csv": ["question_id", "text", "type", "difficulty", "metric_id", "filters", "answerable",
                         "answer", "answer_value", "tolerance"],
    "dim_model.csv": ["model_id", "provider", "model", "model_version", "input_usd_per_million",
                      "output_usd_per_million", "configured"],
    "dim_run.csv": ["run_id", "run_number", "baseline_number", "date", "started_at", "completed_at", "kind",
                    "broken_metric", "dataset", "dataset_version", "prompt_version", "metrics_version",
                    "questions_sha256", "models", "judge_ids", "hand_labeled", "judge_agreement_correctness",
                    "judge_agreement_label"],
    "dim_failure_label.csv": ["failure_label", "fix_owner", "evidence", "sort_order"],
    "checks.csv": ["run_id", "check", "table", "count", "passed", "ids", "message", "dataset",
                   "dataset_version", "checked_at"],
}
SCOREBOARD = ["run_id", "model_id", "accuracy", "cost_per_correct_usd", "median_seconds",
              "most_common_failure_label"]
NUMBER = re.compile(r"-?\d+(\.\d+)?")


def two_runs(project):
    first = outcomes("2026-12-17", BANK, "gemini", wrong={"q-0002": "Wrong metric"}) + outcomes(
        "2026-12-17", BANK, "claude", wrong={"hw-025": "Should have declined"}
    )
    project.write_run("2026-12-17", first, models=("gemini", "claude"))
    second = outcomes("2026-12-18", BANK, "gemini", wrong={"hw-010": "Bad query logic"})
    project.write_run("2026-12-18", second)
    return first, second


def keys(rows):
    return [(r["run_id"], r["question_id"], r["model_id"]) for r in rows]


def test_export_stores_each_answer_once_and_reexport_does_not_duplicate(project):
    first, second = two_runs(project)
    path = export("2026-12-17")
    assert path == project.root / "results" / "exports"
    export("2026-12-18")
    export("2026-12-17")

    stored = project.query("SELECT * FROM fact_answers ORDER BY run_id, model_id, question_id")
    assert len(stored) == len(first) + len(second) == 15
    assert sorted(keys(stored)) == sorted(keys(first + second))
    assert project.query(
        "SELECT run_id, question_id, model_id FROM fact_answers GROUP BY ALL HAVING count(*) > 1"
    ) == []
    _, rows = project.csv("fact_answers.csv")
    assert sorted(keys(rows)) == sorted(keys(first + second))


def test_run_numbers_follow_start_time_not_export_order(project):
    two_runs(project)
    project.write_run("2026-12-18-02", outcomes("2026-12-18-02", BANK))
    export("2026-12-18-02")
    export("2026-12-18")
    export("2026-12-17")
    _, runs = project.csv("dim_run.csv")
    assert [(r["run_id"], r["run_number"]) for r in runs] == [
        ("2026-12-17", "1"), ("2026-12-18", "2"), ("2026-12-18-02", "3")
    ]
    assert [r["date"] for r in runs] == ["2026-12-17", "2026-12-18", "2026-12-18"]


def test_history_survives_dataset_reload_and_removed_run_directories(project, tiny_database):
    two_runs(project)
    export("2026-12-17")
    # A dataset rebuild replaces the active database and report, never the results database.
    (project.root / "data/groundtruth.duckdb").unlink()
    shutil.copyfile(tiny_database, project.root / "data/groundtruth.duckdb")
    (project.root / "data/checks.json").write_text(json.dumps(check_report()), encoding="utf-8")
    shutil.rmtree(project.run_dir("2026-12-17"))
    export("2026-12-18")
    stored = project.query("SELECT DISTINCT run_id FROM fact_answers ORDER BY run_id")
    assert [r["run_id"] for r in stored] == ["2026-12-17", "2026-12-18"]
    _, answers = project.csv("fact_answers.csv")
    assert len(answers) == 15
    _, runs = project.csv("dim_run.csv")
    assert [r["run_id"] for r in runs] == ["2026-12-17", "2026-12-18"]


def test_all_eight_labels_and_valid_dimension_joins(project):
    two_runs(project)
    export("2026-12-17")
    export("2026-12-18")
    _, labels = project.csv("dim_failure_label.csv")
    assert [(r["failure_label"], r["fix_owner"]) for r in labels] == [(label, FIX_OWNERS[label]) for label in LABELS]
    assert [r["sort_order"] for r in labels] == [str(n) for n in range(1, 9)]

    _, answers = project.csv("fact_answers.csv")
    dims = {
        "question_id": {r["question_id"] for r in project.csv("dim_question.csv")[1]},
        "model_id": {r["model_id"] for r in project.csv("dim_model.csv")[1]},
        "run_id": {r["run_id"] for r in project.csv("dim_run.csv")[1]},
        "metric_id": {r["metric_id"] for r in project.csv("dim_metric.csv")[1]},
        "failure_label": set(LABELS),
    }
    for row in answers:
        for column, values in dims.items():
            if row[column] != "":
                assert row[column] in values, (column, row[column])
    assert {r["question_id"] for r in answers} == dims["question_id"]
    _, kpis = project.csv("fact_kpi.csv")
    assert {r["metric_id"] for r in kpis} == dims["metric_id"]
    assert len(dims["metric_id"]) == 10
    _, checks = project.csv("checks.csv")
    assert {r["run_id"] for r in checks} == dims["run_id"]


def test_headers_types_and_drill_through_fields(project):
    two_runs(project)
    export("2026-12-17")
    for name, header in HEADERS.items():
        columns, _ = project.csv(name)
        assert columns == header, name
    columns, _ = project.scoreboard()
    assert columns == SCOREBOARD

    _, answers = project.csv("fact_answers.csv")
    row = next(r for r in answers if (r["question_id"], r["model_id"]) == ("q-0002", "gemini"))
    # Drill-through: the question, the agent's SQL, its response and the label.
    question = next(r for r in project.csv("dim_question.csv")[1] if r["question_id"] == "q-0002")
    assert question["text"] == "Question q-0002?"
    assert json.loads(row["queries_run"]) == [
        "SELECT AVG(CASE WHEN on_hand_units = 0 THEN 1 ELSE 0 END) FROM inventory_daily"
    ]
    assert row["final_answer"] == "9.68%"
    assert row["explanation"] == "P001 ended 3 of 31 days with zero stock."
    assert row["failure_label"] == "Wrong metric"
    assert row["grader_notes"] == "Wrong metric: the agent's figure differs."
    assert row["metric_id"] == "order_fill_rate"
    assert row["is_correct"] == "false"
    assert row["hand_is_correct"] == row["hand_failure_label"] == ""
    for column in ("tool_calls", "tokens_in", "tokens_out", "judge_score"):
        assert row[column].isdigit()
    for column in ("seconds", "cost_usd"):
        assert NUMBER.fullmatch(row[column])
    assert float(row["value_found"]) == pytest.approx(0.0968)

    correct = next(r for r in answers if (r["question_id"], r["model_id"]) == ("q-0001", "gemini"))
    assert correct["is_correct"] == "true"
    assert correct["failure_label"] == ""

    unanswerable = next(r for r in answers if r["question_id"] == "hw-025")
    assert unanswerable["metric_id"] == ""

    questions = {r["question_id"]: r for r in project.csv("dim_question.csv")[1]}
    table = questions["hw-010"]
    assert json.loads(table["answer"]) == TABLE_KEY
    assert table["answer_value"] == ""
    assert table["tolerance"] == "0"
    assert table["answerable"] == "true"
    scalar = questions["q-0001"]
    assert json.loads(scalar["filters"]) == {"product": "P001", "month": "2025-01"}
    assert float(scalar["answer_value"]) == pytest.approx(0.0967741935483871)
    assert questions["hw-025"]["answer"] == ""
    assert questions["hw-025"]["answerable"] == "false"

    metric = next(r for r in project.csv("dim_metric.csv")[1] if r["metric_id"] == "stockout_rate")
    definition = metrics.get_metric("stockout_rate")
    assert metric["sql"] == definition["sql"]
    assert json.loads(metric["grain"]) == definition["grain"]
    assert json.loads(metric["filters"]) == definition["filters"]
    assert metric["unit"] == "fraction"

    models = {r["model_id"]: r for r in project.csv("dim_model.csv")[1]}
    assert set(models) == {"claude", "gpt", "gemini", "gemini-flash"}
    assert models["gemini"]["model_version"] == "gemini-3.5-flash-lite-001"
    assert models["gpt"]["model_version"] == "gpt-5.4-mini-2026-03-17"
    assert float(models["gemini"]["input_usd_per_million"]) == 0.3
    assert models["gemini"]["configured"] == "true"

    run = project.csv("dim_run.csv")[1][0]
    assert run["kind"] == "baseline"
    assert run["baseline_number"] == "1"
    assert run["started_at"] == "2026-12-17T02:01:00+00:00"
    assert [m["id"] for m in json.loads(run["models"])] == ["gemini", "claude"]
    assert json.loads(run["models"])[0]["resolved_versions"] == ["gemini-3.5-flash-lite-001"]
    assert "api_key_env" not in run["models"]
    assert json.loads(run["judge_ids"]) == ["gemini-flash"]
    assert run["hand_labeled"] == run["judge_agreement_correctness"] == ""

    _, checks = project.csv("checks.csv")
    first = checks[0]
    assert first["run_id"] == "2026-12-17"
    assert json.loads(first["ids"]) == []
    assert first["count"] == "0"
    assert first["passed"] == "true"
    assert first["checked_at"] == "2026-12-17T01:00:00+00:00"


def test_exported_numbers_never_use_exponent_notation(project):
    rows = outcomes("2026-12-17", BANK, cost=0.0000054, seconds=1e-7)
    project.write_run("2026-12-17", rows)
    export("2026-12-17")
    text = (project.root / "results/exports/fact_answers.csv").read_text(encoding="utf-8")
    assert "e-" not in text.lower()
    _, answers = project.csv("fact_answers.csv")
    assert float(answers[0]["cost_usd"]) == 0.0000054
    assert answers[0]["cost_usd"] == "0.0000054"


def test_fact_kpi_recomputes_each_slice_with_compute_and_never_averages_months(project):
    project.write_run("2026-12-17")
    export("2026-12-17")
    _, kpis = project.csv("fact_kpi.csv")
    catalog = [m["id"] for m in metrics.list_metrics()]
    assert len(kpis) == len(catalog) * (len(PRODUCTS) + 1) * (len(MONTHS) + 1)
    index = {(r["metric_id"], r["product_id"], r["month"]): r for r in kpis}
    assert len(index) == len(kpis)

    def value(row):
        return None if row["value"] == "" else float(row["value"])

    for metric_id in catalog:
        for product in PRODUCTS:
            for month in MONTHS:
                row = index[(metric_id, product, f"{month}-01")]
                assert row["level"] == "product_month"
                assert value(row) == pytest.approx(metrics.compute(metric_id, {"product": product, "month": month}))
            total = index[(metric_id, product, "")]
            assert total["level"] == "product_total"
            assert value(total) == pytest.approx(metrics.compute(metric_id, {"product": product}))
        for month in MONTHS:
            row = index[(metric_id, "", f"{month}-01")]
            assert row["level"] == "month_total"
            assert value(row) == pytest.approx(metrics.compute(metric_id, {"month": month}))
        assert index[(metric_id, "", "")]["level"] == "total"
        assert value(index[(metric_id, "", "")]) == pytest.approx(metrics.compute(metric_id, {}))

    # Months have different denominators, so averaging monthly ratios would give other totals.
    differs = []
    for metric_id in catalog:
        monthly = [value(index[(metric_id, "", f"{month}-01")]) for month in MONTHS]
        total = value(index[(metric_id, "", "")])
        if None not in monthly and total is not None and abs(mean(monthly) - total) > 1e-9:
            differs.append(metric_id)
    assert len(differs) >= 3, differs
    assert {r["dataset_version"] for r in kpis} == {"mesquite-2025-v1"}
    assert {r["unit"] for r in kpis if r["metric_id"] == "cost_per_unit"} == {"usd"}


def test_undefined_ratios_are_empty_not_zero(project):
    project.write_run("2026-12-17")
    export("2026-12-17")
    _, kpis = project.csv("fact_kpi.csv")
    # No purchase order for these products was received in January of the tiny dataset.
    undefined = [r for r in kpis if metrics.compute(
        r["metric_id"],
        {k: v for k, v in (("product", r["product_id"]), ("month", r["month"][:7])) if v},
    ) is None]
    assert undefined
    assert all(r["value"] == "" for r in undefined)


def test_fact_kpi_refuses_unchecked_data_and_keeps_stored_values(project, capsys):
    project.write_run("2026-12-17")
    project.write_run("2026-12-18", outcomes("2026-12-18", BANK))
    export("2026-12-17")
    _, before = project.csv("fact_kpi.csv")
    # A planted experiment is active: KPIs must stay the checked clean values.
    planted = check_report({"duplicate_order_lines": ("order_lines", ["L1"])}, dataset="planted_bugs")
    (project.root / "data/checks.json").write_text(json.dumps(planted), encoding="utf-8")
    export("2026-12-18")
    _, after = project.csv("fact_kpi.csv")
    assert after == before
    assert "kept the stored fact_kpi" in capsys.readouterr().err


def test_fact_kpi_without_checked_data_or_stored_values_is_an_error(project):
    project.write_run("2026-12-17")
    (project.root / "data/checks.json").unlink()
    with pytest.raises(ReportingError, match="checked raw"):
        export("2026-12-17")


def test_a_report_older_than_the_database_is_not_trusted(project):
    # A load publishes its report after the database; an older report belongs to another load.
    project.write_run("2026-12-17")
    report = project.root / "data/checks.json"
    database = project.root / "data/groundtruth.duckdb"
    stamp = report.stat().st_mtime
    os.utime(database, (stamp + 60, stamp + 60))
    with pytest.raises(ReportingError, match="predates the active database"):
        export("2026-12-17")


def test_old_judge_ids_are_history_too(project):
    rows = outcomes("2026-12-18-04", BANK, judge_id="gemini-judge")
    project.write_run("2026-12-18-04", rows)
    export("2026-12-18-04")
    _, answers = project.csv("fact_answers.csv")
    assert {r["judge_id"] for r in answers} == {"gemini-judge"}
    run = project.csv("dim_run.csv")[1][0]
    assert json.loads(run["judge_ids"]) == ["gemini-judge"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda p: p.write_run("2026-12-17", status="incomplete"), "not complete"),
        (lambda p: p.write_run("2026-12-17", graded_file=False), "not been graded"),
        (lambda p: p.write_run("2026-12-17", outcomes("2026-12-17", BANK)[:-1]), "missing 1"),
        (lambda p: p.write_run("2026-12-17", outcomes("2026-12-17", BANK) + outcomes("2026-12-17", BANK)[:1]),
         "duplicate"),
        (lambda p: p.write_run(
            "2026-12-17",
            outcomes("2026-12-17", BANK[:-1]) + [graded("2026-12-17", "hw-025", correct=False, label="Typo")],
        ), "failure label"),
        (lambda p: p.write_run(
            "2026-12-17",
            outcomes("2026-12-17", BANK[:-1]) + [{**graded("2026-12-17", "hw-025"), "failure_label": "Bad data"}],
        ), "null exactly when"),
        (lambda p: p.write_run("2026-12-17", run_json={"questions_sha256": "0" * 64}), "questions_sha256"),
        (lambda p: p.write_run("2026-12-17", outcomes("2026-12-17", BANK, "claude")), "not in this run"),
    ],
)
def test_export_refuses_incomplete_or_inconsistent_runs(project, change, message):
    change(project)
    with pytest.raises(ReportingError, match=message):
        export("2026-12-17")
    assert not (project.root / "results/groundtruth.duckdb").exists()
    assert not (project.root / "results/exports").exists()


def test_a_refused_reexport_keeps_the_stored_rows(project):
    project.write_run("2026-12-17")
    export("2026-12-17")
    project.write_run("2026-12-17", outcomes("2026-12-17", BANK)[:-1])
    with pytest.raises(ReportingError):
        export("2026-12-17")
    assert len(project.query("SELECT * FROM fact_answers")) == len(BANK)


def test_invalid_run_ids_are_rejected(project):
    for run_id in ("../2026-12-17", "2026-13-40", "latest"):
        with pytest.raises(ReportingError, match="run_id"):
            export(run_id)
