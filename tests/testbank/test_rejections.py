import json
import os
from pathlib import Path
from shutil import copy2, copytree

import duckdb
import pytest

from groundtruth import data, metrics
from groundtruth.testbank import build_testbank

REPORT = Path("data/checks.json")
BANK = Path("questions/generated/questions.jsonl")
DATABASE = Path("data/groundtruth.duckdb")
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def previous(project):
    BANK.parent.mkdir()
    BANK.write_bytes(b"previous bank\n")


def expect_failure(*errors):
    with pytest.raises(errors or (ValueError,)):
        build_testbank()
    assert BANK.read_bytes() == b"previous bank\n"
    assert list(BANK.parent.iterdir()) == [BANK]


@pytest.mark.parametrize("bad", [
    {"passed": False}, {"passed": 1}, {"dataset": "planted_bugs"}, {"version": "old"},
    {"checked_at": "not a timestamp"}, {"checks": []}, {"checks": [{"count": 1}]},
])
def test_reject_invalid_or_failed_report(previous, author, decline, bad):
    author([decline])
    report = json.loads(REPORT.read_text())
    REPORT.write_text(json.dumps({**report, **bad}))
    expect_failure()


def test_missing_report_is_an_incomplete_load(previous, author, decline):
    author([decline])
    REPORT.unlink()
    expect_failure(FileNotFoundError, ValueError)
    assert not REPORT.exists()


def test_reject_report_predating_database(previous, author, decline):
    author([decline])
    old = DATABASE.stat().st_mtime - 100
    os.utime(REPORT, (old, old))
    expect_failure()


def test_inconsistent_report_cannot_be_silently_repaired(previous, author, decline):
    author([decline])
    report = json.loads(REPORT.read_text())
    report["checks"][0].update(ids=["bad"], count=1)
    REPORT.write_text(json.dumps(report))
    expect_failure()
    assert json.loads(REPORT.read_text()) == report


def test_report_changed_during_computation_prevents_publication(
    previous, author, decline, monkeypatch
):
    author([decline])
    summary = metrics.list_metrics()[0]
    monkeypatch.setattr(metrics, "list_metrics", lambda: [summary])
    compute = metrics.compute

    def change_report(name, filters):
        REPORT.write_text("{}")
        return compute(name, filters)

    monkeypatch.setattr(metrics, "compute", change_report)
    expect_failure()


def test_recheck_detects_planted_database_with_copied_passing_report(previous, author, decline):
    author([decline])
    raw_report = REPORT.read_bytes()
    copytree(ROOT / "data/planted_bugs", "data/planted_bugs")
    data.load_dataset("planted_bugs")
    REPORT.write_bytes(raw_report)
    expect_failure()
    assert json.loads(REPORT.read_text())["passed"] is False


@pytest.mark.parametrize("swap", ["after_recheck", "after_recheck_restored_report", "during_keys"])
def test_dataset_swap_preserves_the_complete_clean_bank(project, monkeypatch, swap):
    copy2(ROOT / "questions/handwritten.yaml", "questions")
    copytree(ROOT / "data/planted_bugs", "data/planted_bugs")
    path = build_testbank()
    original = path.read_bytes()
    assert len(original.splitlines()) == 230
    checks = data.run_checks
    compute = metrics.compute
    replaced = False

    def replace_dataset():
        nonlocal replaced
        checked = REPORT.read_bytes()
        data.load_dataset("planted_bugs")
        replaced = True
        assert json.loads(REPORT.read_text())["passed"] is False
        if swap == "after_recheck_restored_report":
            REPORT.write_bytes(checked)

    def switch_after_recheck():
        clean = checks()
        assert clean["passed"] is True and clean["dataset"] == "raw"
        replace_dataset()
        return clean

    def switch_after_first_metric(name, filters):
        value = compute(name, filters)
        if not replaced:
            replace_dataset()
        return value

    if swap == "during_keys":
        monkeypatch.setattr(metrics, "compute", switch_after_first_metric)
    else:
        monkeypatch.setattr(data, "run_checks", switch_after_recheck)

    with pytest.raises(ValueError):
        build_testbank()
    assert replaced
    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]


def test_missing_recheck_inputs_fail_closed(previous, author, decline):
    author([decline])
    Path("data/raw").rename("data/unavailable")
    expect_failure(ValueError, OSError, duckdb.Error)


@pytest.mark.parametrize("bad", [
    {"answer": {"value": 1}}, {"value": 1}, {"question_id": " "}, {"text": ""},
    {"type": "unknown"}, {"difficulty": "extreme"}, {"answerable": 1},
    {"answerable": False}, {"type": "unanswerable"}, {"metric_id": None},
    {"metric_id": "not_a_metric"}, {"metric_id": ["order_fill_rate"]},
    {"tolerance": -1}, {"tolerance": True}, {"tolerance": float("nan")},
    {"tolerance": float("inf")}, {"tolerance": "0.01"}, {"filters": []},
    {"filters": {"month": "2025-13"}}, {"filters": {"warehouse": 1}},
    {"filters": {"region": "Texas"}}, {"filters": {"product": "P999"}},
    {"type": "multi_step", "metric_id": "missing", "sql": "SELECT count(*) FROM orders"},
])
def test_reject_malformed_cases(previous, author, metric_case, bad):
    author([{**metric_case, **bad}])
    expect_failure()


@pytest.mark.parametrize("bad", [{"sql": "SELECT 1"}, {"tolerance": 0}, {"answer": None}])
def test_declines_have_no_target(previous, author, decline, bad):
    author([{**decline, **bad}])
    expect_failure()


def test_reject_bad_yaml_and_duplicate_questions(previous, author, metric_case):
    for cases in [
        metric_case,
        ["not a record"],
        [{k: v for k, v in metric_case.items() if k != "tolerance"}],
        [metric_case, {**metric_case, "text": "Another question?"}],
        [metric_case, {**metric_case, "question_id": "other"}],
    ]:
        author(cases)
        expect_failure()
    author([metric_case])
    with Path("questions/handwritten.yaml").open("a") as stream:
        stream.write("  text: a duplicate field\n")
    expect_failure()


@pytest.mark.parametrize("sql", [
    "",
    "DELETE FROM products",
    "SELECT count(*) FROM orders; SELECT count(*) FROM products",
    "COPY (SELECT * FROM orders) TO 'unexpected.csv'",
    "SELECT count(*) FROM read_csv('data/raw/orders.csv')",
    "SELECT NULL::DOUBLE",
    "SELECT 1.0 / 0",
    "SELECT warehouse_id, 0 / 0 FROM warehouses ORDER BY warehouse_id",
    "SELECT product_id AS id, supplier_id AS id FROM products ORDER BY 1",
    "SELECT warehouse_id FROM warehouses -- ORDER BY warehouse_id",
    "WITH w AS (SELECT * FROM warehouses ORDER BY warehouse_id) SELECT * FROM w",
    "SELECT row_number() OVER (ORDER BY warehouse_id) FROM warehouses",
    "SELECT random() FROM orders ORDER BY order_id LIMIT 1",
    "SELECT EXTRACT(YEAR FROM current_date) - 2025 AS elapsed_years",
    "SELECT SUM(units_received) FROM purchase_orders USING SAMPLE 10 ROWS",
    "SELECT units_ordered FROM order_lines LIMIT 1",
    "SELECT warehouse_id AS id, city AS ID FROM warehouses ORDER BY 1",
])
def test_reject_unsafe_or_invalid_keys(previous, author, metric_case, sql):
    author([{**metric_case, "type": "multi_step", "metric_id": None, "sql": sql}])
    expect_failure()
    assert not Path("unexpected.csv").exists()


def test_missing_author_file_prevents_publication(previous):
    expect_failure(FileNotFoundError)


def test_failed_replace_keeps_previous_bank_and_removes_temporary_file(
    previous, author, decline, monkeypatch
):
    author([decline])
    summary = metrics.list_metrics()[0]
    monkeypatch.setattr(metrics, "list_metrics", lambda: [summary])
    replace = os.replace

    def fail_publication(source, target, *args, **kwargs):
        if Path(target).resolve() == BANK.resolve():
            assert Path(source).parent.resolve() == BANK.parent.resolve()
            assert BANK.read_bytes() == b"previous bank\n"
            assert len(Path(source).read_text().splitlines()) == 21
            raise OSError("disk error")
        return replace(source, target, *args, **kwargs)

    monkeypatch.setattr(os, "replace", fail_publication)
    expect_failure(OSError)
