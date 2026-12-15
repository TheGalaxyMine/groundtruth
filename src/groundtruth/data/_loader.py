"""Load the configured CSVs and publish a checked database and report."""

import csv
import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import yaml

from ._checks import CheckReport, evaluate
from ._schema import COLUMNS


def _output_path(value: str) -> Path:
    path = Path(value)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise OSError(f"Expected a regular output file at {path}")
    return path.resolve()


def _settings() -> tuple[Path, Path, dict]:
    config = yaml.safe_load(Path("config/datasets.yaml").read_text(encoding="utf-8"))
    database = _output_path(config["database"])
    report = _output_path(config["check_report"])
    if database == report:
        raise ValueError("Database and check report require separate paths")
    return database, report, config["datasets"]


@contextmanager
def _producer_lock(database: Path) -> Iterator[None]:
    # The directory exists before the first load and survives both renames.
    # Each producer opens its own descriptor, including calls in this process.
    database.parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(database.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise BlockingIOError(
                f"A load or recheck is already in progress in {database.parent}. "
                "Retry after it finishes."
            ) from error
        yield
    finally:
        os.close(directory)


@contextmanager
def _staged(path: Path) -> Iterator[Path]:
    # A rename is atomic when the prepared file is on the destination filesystem.
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as directory:
        yield Path(directory) / path.name


def _build(database: Path, source: Path, name: str, version: str) -> CheckReport:
    with duckdb.connect(str(database)) as db:
        for table, columns in COLUMNS.items():
            path = source / f"{table}.csv"
            with path.open(newline="", encoding="utf-8") as handle:
                if next(csv.reader(handle), None) != list(columns):
                    raise ValueError(f"Unexpected CSV header in {path}")
            db.execute(
                f"CREATE TABLE {table} AS SELECT * FROM "
                "read_csv(?, header = true, auto_detect = false, columns = ?)",
                [str(path), columns],
            )

        # A table comment persists across processes without adding a tenth table
        # or trusting an old report when the active database is rechecked.
        identity = json.dumps({"dataset": name, "version": version}).replace("'", "''")
        db.execute(f"COMMENT ON TABLE warehouses IS '{identity}'")
        return evaluate(db, name, version, source)


def _write_report(path: Path, report: CheckReport) -> None:
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


@contextmanager
def _reserve_active(database: Path) -> Iterator[None]:
    if not database.exists():
        yield
        return
    # DuckDB reuses an open database by path even after a rename. Opening in
    # both modes detects existing writers and readers, respectively. Keep the
    # writer until publication finishes so a reader cannot reopen the old file.
    try:
        duckdb.connect(str(database), read_only=True).close()
        writer = duckdb.connect(str(database))
    except (duckdb.ConnectionException, duckdb.IOException) as error:
        raise OSError(
            f"Cannot replace {database}, close open DuckDB connections and retry. {error}"
        ) from error
    with writer:
        yield


def _publish(database: Path, report_path: Path, new_db: Path, new_report: Path) -> None:
    previous_db = new_db.with_name("previous-" + new_db.name)
    previous_report = new_report.with_name("previous-" + new_report.name)
    if database.exists():
        previous_db.hardlink_to(database)
    # A reader must never see the old passing report beside the new database.
    # If interrupted between renames, the missing report prevents a clean run.
    if report_path.is_file():
        report_path.rename(previous_report)
    switched = False
    try:
        new_db.replace(database)
        switched = True
        new_report.replace(report_path)
    except OSError:
        if switched:
            if previous_db.exists():
                previous_db.replace(database)
            else:
                database.unlink()
        if previous_report.exists():
            previous_report.rename(report_path)
        raise


def _load(name: str) -> tuple[Path, Path, CheckReport]:
    database, report_path, datasets = _settings()
    if name not in datasets:
        raise ValueError(f"Unknown dataset {name!r}")
    entry = datasets[name]
    version = entry.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f"Dataset {name!r} requires a nonempty string version")
    with (
        _producer_lock(database),
        _staged(database) as new_db,
        _staged(report_path) as new_report,
    ):
        report = _build(new_db, Path(entry["path"]), name, version)
        _write_report(new_report, report)

        # Lock both files until publication or rollback finishes. A reader
        # opening the new file mid-swap could cache it even after rollback.
        with _reserve_active(database), duckdb.connect(str(new_db)):
            _publish(database, report_path, new_db, new_report)
    return database, report_path, report


def load_dataset(name: str) -> Path:
    """Replace the active tables and report, retaining rows even if checks fail."""
    database, _, _ = _load(name)
    return database


def run_checks() -> CheckReport:
    """Recheck active tables and verify line coverage against their pinned source."""
    database, report_path, datasets = _settings()
    with (
        _producer_lock(database),
        duckdb.connect(str(database), read_only=True) as db,
    ):
        comment = db.execute(
            "SELECT comment FROM duckdb_tables() "
            "WHERE schema_name = 'main' AND table_name = 'warehouses'"
        ).fetchone()
        if not comment or not comment[0]:
            raise ValueError("Active database has no dataset identity")
        identity = json.loads(comment[0])
        name, version = identity["dataset"], identity["version"]
        entry = datasets.get(name)
        if not entry or entry.get("version") != version:
            raise ValueError(
                f"Configured input does not match active version {version!r}"
            )
        report = evaluate(db, name, version, Path(entry["path"]))
        with _staged(report_path) as new_report:
            _write_report(new_report, report)
            new_report.replace(report_path)
    return report
