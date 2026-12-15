import csv
import json
import select
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest
import yaml

ROWS = {
    "warehouses": 2,
    "suppliers": 6,
    "products": 30,
    "customers": 160,
    "inventory_policy": 60,
    "inventory_daily": 21_900,
    "orders": 7_138,
    "order_lines": 13_551,
    "purchase_orders": 526,
}
QUANTITIES = {
    "promised_lead_time_days",
    "reorder_point",
    "safety_stock",
    "order_up_to",
    "on_hand_units",
    "units_received",
    "units_shipped",
    "units_ordered",
}
DOLLARS = {"unit_price", "unit_cost", "freight_cost"}


def assert_original_rows(db, project, name):
    """Compare multisets so a dropped row and a repeated row cannot cancel out."""
    with duckdb.connect(str(db), read_only=True) as con:
        assert {row[0] for row in con.execute("SHOW TABLES").fetchall()} == ROWS.keys()
        for table, count in ROWS.items():
            if name == "planted_bugs" and table == "order_lines":
                count += 60
            result = con.execute(f"SELECT * FROM {table}")
            columns = [column[0] for column in result.description]
            parsers = []
            for column, kind, *_ in result.description:
                if column == "date" or column.endswith("_date"):
                    assert str(kind) == "DATE"
                    parsers.append(date.fromisoformat)
                elif column in QUANTITIES:
                    assert str(kind) in {"INTEGER", "BIGINT"}
                    parsers.append(int)
                elif column in DOLLARS:
                    assert str(kind).startswith("DECIMAL") or str(kind) == "DOUBLE"
                    parsers.append(
                        Decimal if str(kind).startswith("DECIMAL") else float
                    )
                else:
                    assert str(kind) == "VARCHAR"
                    parsers.append(str)

            rows = result.fetchall()
            assert len(rows) == count
            source = Path(project["datasets"][name]["path"]) / f"{table}.csv"
            with source.open(newline="", encoding="utf-8") as handle:
                reader = csv.reader(handle)
                assert next(reader) == columns
                expected = Counter(
                    tuple(
                        parse(value) if value else None
                        for parse, value in zip(parsers, row, strict=True)
                    )
                    for row in reader
                )
            assert Counter(rows) == expected, table


def read_report(project, name, passed):
    report = json.loads(Path(project["check_report"]).read_text())
    assert set(report) == {"dataset", "version", "checked_at", "passed", "checks"}
    assert report["dataset"] == name
    assert report["version"] == project["datasets"][name]["version"]
    assert datetime.fromisoformat(report["checked_at"]).utcoffset() == timedelta(0)
    assert report["passed"] is passed
    assert report["passed"] == all(not item["ids"] for item in report["checks"])
    assert {item["table"] for item in report["checks"]} == ROWS.keys()
    seen = set()
    for item in report["checks"]:
        assert set(item) == {"check", "table", "ids", "count", "message"}
        assert isinstance(item["check"], str) and item["check"].strip()
        assert isinstance(item["message"], str) and item["message"].strip()
        assert isinstance(item["ids"], list)
        assert all(isinstance(key, str) for key in item["ids"])
        assert type(item["count"]) is int
        assert item["count"] == len(item["ids"]) == len(set(item["ids"]))
        pair = item["check"], item["table"]
        assert pair not in seen
        seen.add(pair)
    return report


def test_clean_reload_and_valid_exceptions(api, project):
    for _ in range(2):
        path = api.load_dataset("raw")
        assert isinstance(path, Path)
        assert path.resolve() == Path(project["database"]).resolve()
        assert_original_rows(path, project, "raw")
        read_report(project, "raw", True)

    with duckdb.connect(str(path), read_only=True) as con:
        assert con.execute("""
            SELECT count(*) FROM purchase_orders
            WHERE received_date IS NULL AND units_received IS NULL
        """).fetchone() == (24,)
        assert con.execute("""
            SELECT count(*) FROM order_lines
            WHERE units_shipped = 0 AND ship_date IS NULL AND delivery_date IS NULL
        """).fetchone() == (289,)
        assert con.execute("""
            SELECT count(*) FROM order_lines JOIN orders USING (order_id)
            WHERE order_date BETWEEN '2025-12-01' AND '2025-12-31'
              AND delivery_date BETWEEN '2026-01-01' AND '2026-01-31'
        """).fetchone() == (166,)
        assert con.execute("""
            SELECT
                (SELECT count(*) FROM order_lines WHERE year(ship_date) = 2026),
                (SELECT count(*) FROM orders WHERE year(promised_delivery_date) = 2026),
                (SELECT count(*) FROM purchase_orders WHERE year(expected_date) = 2026)
        """).fetchone() == (56, 119, 24)


def test_manifest_exact_match_recheck_and_restore(api, project):
    path = api.load_dataset("planted_bugs")
    assert_original_rows(path, project, "planted_bugs")
    planted = read_report(project, "planted_bugs", False)
    manifest = Path(__file__).resolve().parents[2] / "data/planted_bugs/manifest.json"
    bugs = json.loads(manifest.read_text())["bugs"]
    categories = {
        "duplicate_order_lines": 60,
        "missing_product_id": 25,
        "unknown_product_id": 15,
        "delivered_before_shipped": 10,
        "negative_on_hand": 12,
        "received_before_ordered": 8,
        "unit_cost_in_cents": 7,
    }
    expected = {
        (bug["bug"], Path(bug["table"]).stem, key) for bug in bugs for key in bug["ids"]
    }
    actual = {
        (item["check"], item["table"], key)
        for item in planted["checks"]
        if item["check"] in categories
        for key in item["ids"]
    }
    assert Counter(check for check, _, _ in expected) == categories
    assert len(expected) == 137
    assert actual == expected
    extras = {
        item["check"]
        for item in planted["checks"]
        if item["count"] and item["check"] not in categories
    }
    assert {
        "inventory_balance",
        "shipment_reconciliation",
        "receipt_reconciliation",
    } <= extras

    # Rechecking must get the active dataset identity from the database itself.
    Path(project["check_report"]).unlink()
    rechecked = api.run_checks()
    assert rechecked == read_report(project, "planted_bugs", False)
    for report in [planted, rechecked]:
        report.pop("checked_at")
    assert rechecked == planted

    assert api.load_dataset("raw") == path
    restored = read_report(project, "raw", True)
    assert {(c["check"], c["table"]) for c in restored["checks"]} == {
        (c["check"], c["table"]) for c in planted["checks"]
    }
    assert_original_rows(path, project, "raw")


def test_invalid_load_keeps_previous_files(api, project):
    database = Path(project["database"])
    report = Path(project["check_report"])
    with pytest.raises(ValueError):
        api.load_dataset("unknown")
    assert not database.exists() and not report.exists()

    source = Path(project["datasets"]["planted_bugs"]["path"]) / "purchase_orders.csv"
    source.unlink()
    with pytest.raises(FileNotFoundError):
        api.load_dataset("planted_bugs")
    assert not database.exists() and not report.exists()

    api.load_dataset("raw")
    before = database.read_bytes(), report.read_bytes()
    with pytest.raises(FileNotFoundError):
        api.load_dataset("planted_bugs")
    assert (database.read_bytes(), report.read_bytes()) == before

    source.write_text("po_id,wrong_header\nPO-1,test\n")
    with pytest.raises((ValueError, duckdb.Error)):
        api.load_dataset("planted_bugs")
    assert (database.read_bytes(), report.read_bytes()) == before


@pytest.mark.parametrize("version", [None, "", "  ", 42])
def test_version_must_be_a_nonempty_string(api, raw, project, version):
    before = raw.read_bytes(), Path(project["check_report"]).read_bytes()
    project["datasets"]["planted_bugs"]["version"] = version
    Path("config/datasets.yaml").write_text(yaml.safe_dump(project))
    with pytest.raises(ValueError, match="version"):
        api.load_dataset("planted_bugs")
    assert (raw.read_bytes(), Path(project["check_report"]).read_bytes()) == before
    read_report(project, "raw", True)


def test_recheck_cannot_compare_with_a_different_input_version(api, raw, project):
    report = Path(project["check_report"])
    before = report.read_bytes()
    project["datasets"]["raw"]["version"] = "different-version"
    Path("config/datasets.yaml").write_text(yaml.safe_dump(project))
    with pytest.raises(ValueError, match="version"):
        api.run_checks()
    assert report.read_bytes() == before


def test_failed_report_write_keeps_active_database(api, raw, project):
    report = Path(project["check_report"])
    report.unlink()
    report.mkdir()
    contents = report / "keep.txt"
    contents.write_text("untouched")
    with pytest.raises(OSError):
        api.load_dataset("planted_bugs")
    assert contents.read_text() == "untouched"
    assert_original_rows(raw, project, "raw")
    contents.unlink()
    report.rmdir()
    assert api.run_checks() == read_report(project, "raw", True)


def test_report_symlink_never_replaces_unrelated_file(api, raw, project):
    report = Path(project["check_report"])
    report.unlink()
    target = report.parent / "keep.txt"
    target.write_text("untouched")
    report.symlink_to(target.resolve())
    with pytest.raises(OSError):
        api.load_dataset("planted_bugs")
    with pytest.raises(OSError):
        api.run_checks()
    assert report.is_symlink()
    assert target.read_text() == "untouched"
    assert_original_rows(raw, project, "raw")


@pytest.mark.parametrize(
    "initial, target, rollback",
    [
        (None, "raw", False),
        ("raw", "planted_bugs", False),
        ("planted_bugs", "raw", True),
    ],
)
def test_external_reader_cannot_cache_unpublished_database(
    api, project, monkeypatch, initial, target, rollback
):
    if initial:
        api.load_dataset(initial)
    database = Path(project["database"]).resolve()
    report = Path(project["check_report"]).resolve()
    replace = Path.replace
    observed = []

    # Keep any successful connection alive in the same process that rechecks.
    # DuckDB can reuse it by path even if rollback changed the underlying file.
    script = """
import sys
import duckdb
from groundtruth.data import run_checks

if sys.stdin.readline().strip() == "open":
    try:
        reader = duckdb.connect(sys.argv[1], read_only=True)
    except duckdb.IOException as error:
        if "lock" not in str(error).lower():
            raise
        print("locked", flush=True)
    else:
        print(reader.execute("SELECT count(*) FROM order_lines").fetchone()[0], flush=True)
    if sys.stdin.readline().strip() == "recheck":
        run_checks()
"""
    with subprocess.Popen(
        [sys.executable, "-c", script, str(database)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:

        def read_between_renames(path, destination):
            if destination == report:
                assert not report.exists()
                print("open", file=child.stdin, flush=True)
                assert select.select([child.stdout], [], [], 15)[0]
                observed.append(child.stdout.readline().strip())
                if rollback:
                    raise OSError("injected report failure")
            return replace(path, destination)

        monkeypatch.setattr(Path, "replace", read_between_renames)
        try:
            if rollback:
                with pytest.raises(OSError, match="injected report failure"):
                    api.load_dataset(target)
            else:
                api.load_dataset(target)
            child.communicate("recheck\n", timeout=15)
            assert child.returncode == 0
        finally:
            if child.poll() is None:
                child.kill()

    expected = initial if rollback else target
    assert_original_rows(database, project, expected)
    actual = json.loads(report.read_text())
    assert (observed, actual["dataset"], actual["passed"]) == (
        ["locked"],
        expected,
        expected == "raw",
    )


@pytest.mark.parametrize("failure", ["database", "check_report"])
def test_rename_failure_restores_both_files_and_releases_lock(
    api, raw, project, monkeypatch, failure
):
    report = Path(project["check_report"]).resolve()
    before = raw.read_bytes(), report.read_bytes()
    replace = Path.replace
    failed = False

    def fail_once(path, destination):
        nonlocal failed
        if destination == Path(project[failure]).resolve() and not failed:
            failed = True
            assert not report.exists()
            raise OSError("injected publication error")
        return replace(path, destination)

    monkeypatch.setattr(Path, "replace", fail_once)
    with pytest.raises(OSError, match="injected publication error"):
        api.load_dataset("planted_bugs")
    assert failed
    assert (raw.read_bytes(), report.read_bytes()) == before
    assert api.load_dataset("planted_bugs") == raw
    assert api.run_checks() == read_report(project, "planted_bugs", False)


@pytest.mark.parametrize("read_only", [True, False])
def test_reload_with_open_reader_rejects_then_succeeds_after_close(
    api, raw, project, read_only
):
    report = Path(project["check_report"])
    before = raw.read_bytes(), report.read_bytes()
    with duckdb.connect(str(raw), read_only=read_only) as original:
        with pytest.raises(OSError, match="close.*connection"):
            api.load_dataset("planted_bugs")
        assert (raw.read_bytes(), report.read_bytes()) == before
        assert original.execute("SELECT count(*) FROM order_lines").fetchone() == (
            13_551,
        )
        with duckdb.connect(str(raw), read_only=read_only) as fresh:
            assert fresh.execute("SELECT count(*) FROM order_lines").fetchone() == (
                13_551,
            )
        read_report(project, "raw", True)

    assert api.load_dataset("planted_bugs") == raw
    with duckdb.connect(str(raw), read_only=True) as fresh:
        assert fresh.execute("SELECT count(*) FROM order_lines").fetchone() == (13_611,)
    read_report(project, "planted_bugs", False)


def test_recheck_before_load_creates_nothing(api, project):
    with pytest.raises((FileNotFoundError, duckdb.IOException)):
        api.run_checks()
    assert not Path(project["database"]).exists()
    assert not Path(project["check_report"]).exists()


def run_cli(name):
    return subprocess.run(
        [sys.executable, "-m", "groundtruth.data", "--dataset", name],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("stage", ["first_load", "reload", "recheck"])
def test_producers_cannot_overtake_an_unpublished_report(
    api, project, monkeypatch, stage
):
    if stage == "reload":
        api.load_dataset("planted_bugs")
    elif stage == "recheck":
        api.load_dataset("raw")

    # Interrupt the producer after the database rename, just before the report
    # rename. A separately invoked CLI must respect the same exclusion as Python.
    database = Path(project["database"]).resolve()
    report = Path(project["check_report"]).resolve()
    replace = Path.replace
    attempted = False

    def interrupt_publication(path, destination):
        nonlocal attempted
        if destination == report and not attempted:
            attempted = True
            assert database.exists()
            with pytest.raises(OSError, match="in progress"):
                api.load_dataset("planted_bugs")
            with pytest.raises(OSError, match="in progress"):
                api.run_checks()
            blocked = run_cli("planted_bugs")
            assert blocked.returncode == 2
            assert "in progress" in blocked.stderr
        return replace(path, destination)

    monkeypatch.setattr(Path, "replace", interrupt_publication)
    if stage == "recheck":
        assert api.run_checks() == read_report(project, "raw", True)
    else:
        assert api.load_dataset("raw") == database
    assert attempted
    read_report(project, "raw", True)
    assert_original_rows(database, project, "raw")
    assert list(database.parent.iterdir()) == [database]
    assert list(report.parent.iterdir()) == [report]
    assert run_cli("planted_bugs").returncode == 1
    read_report(project, "planted_bugs", False)
    assert_original_rows(database, project, "planted_bugs")


def test_module_cli(project):
    for name, passed in [("raw", True), ("planted_bugs", False), ("raw", True)]:
        process = run_cli(name)
        assert (process.returncode == 0) == passed, process.stderr
        report = read_report(project, name, passed)
        assert project["check_report"] in process.stdout
        for item in report["checks"]:
            if item["count"]:
                assert item["check"] in process.stdout
        with duckdb.connect(project["database"], read_only=True) as con:
            count = con.execute("SELECT count(*) FROM order_lines").fetchone()[0]
            assert count == (13_551 if passed else 13_611)

    invalid = run_cli("absent")
    assert invalid.returncode != 0
    assert "absent" in invalid.stderr
    read_report(project, "raw", True)
