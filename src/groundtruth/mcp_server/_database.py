"""Open the active dataset read-only, one short-lived connection per call."""

from pathlib import Path

import duckdb
import yaml

# The contracted business tables. Anything else in the file, including
# DuckDB's own catalog views in `main`, stays out of reach of the agent.
BUSINESS_TABLES = (
    "warehouses",
    "suppliers",
    "products",
    "customers",
    "inventory_policy",
    "inventory_daily",
    "orders",
    "order_lines",
    "purchase_orders",
)

# Global options that must be fixed when the database opens.
_OPEN_OPTIONS = {
    "access_mode": "READ_ONLY",
    "enable_external_access": "false",
    "autoinstall_known_extensions": "false",
    "autoload_known_extensions": "false",
    "allow_community_extensions": "false",
    "python_enable_replacements": "false",
    "temp_directory": "",
    "memory_limit": "1GB",
    "threads": "2",
}


def active_paths() -> tuple[Path, Path]:
    """Return the configured database and check report, relative to the repository root."""
    settings = yaml.safe_load(Path("config/datasets.yaml").read_text(encoding="utf-8"))
    return Path(settings["database"]), Path(settings["check_report"])


def require_loaded() -> Path:
    """Refuse to serve an incomplete load: both the database and its report must exist."""
    database, report = active_paths()
    if not report.is_file():
        raise RuntimeError(
            f"No check report at {report}; the dataset load is incomplete. "
            "Run `python -m groundtruth.data --dataset raw` first."
        )
    if not database.is_file():
        raise RuntimeError(f"No database at {database}; load a dataset first.")
    return database


def connect() -> duckdb.DuckDBPyConnection:
    """Open a locked-down read-only connection that cannot reach files, networks or settings."""
    db = duckdb.connect(str(require_loaded()), read_only=True, config=_OPEN_OPTIONS)
    try:
        # Progress output is per connection and must never reach the stdio stream.
        # No lock_configuration: a connection opened while an abandoned query is
        # still finishing joins the same instance, and a lock would stop it from
        # turning progress output off. DuckDB itself refuses to re-enable external
        # access or community extensions while running, and SET never passes the
        # SELECT-only validator.
        db.execute("SET enable_progress_bar = false")
        db.execute("SET enable_progress_bar_print = false")
        settings = db.execute(
            "SELECT current_setting('enable_progress_bar'),"
            " current_setting('enable_external_access'),"
            " current_setting('autoinstall_known_extensions')"
        ).fetchone()
        if settings != (False, False, False):
            raise RuntimeError(f"Unsafe DuckDB settings: {settings}")
    except BaseException:
        db.close()
        raise
    return db


def loaded_tables(db: duckdb.DuckDBPyConnection) -> list[str]:
    """Business tables present as base tables in the active database, in contract order."""
    present = {
        name
        for (name,) in db.execute(
            "SELECT table_name FROM duckdb_tables()"
            " WHERE schema_name = 'main' AND NOT internal AND NOT temporary"
        ).fetchall()
    }
    return [name for name in BUSINESS_TABLES if name in present]


def catalog_name(db: duckdb.DuckDBPyConnection) -> str:
    return db.execute("SELECT current_database()").fetchone()[0]
