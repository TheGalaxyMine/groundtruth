"""Reject anything beyond one read-only SELECT over the business tables."""

import anyio
import duckdb
import pytest
from mcp_helpers import error_text, mcp_session, payload

from groundtruth import mcp_server

REJECTED = {
    # Mutations and definitions.
    "insert": "INSERT INTO warehouses VALUES ('W09', 'X', 'Y', 'Z')",
    "update": "UPDATE products SET unit_cost = 0",
    "delete": "DELETE FROM inventory_daily",
    "create": "CREATE TABLE copy AS SELECT * FROM products",
    "drop": "DROP TABLE products",
    "alter": "ALTER TABLE products ADD COLUMN x INTEGER",
    "truncate": "TRUNCATE products",
    "macro": "CREATE MACRO one() AS 1",
    "view": "CREATE TEMP VIEW v AS SELECT * FROM products",
    # More than one statement.
    "two selects": "SELECT 1; SELECT 2",
    "select then drop": "SELECT * FROM products; DROP TABLE products",
    "empty": "",
    "comment only": "-- nothing here",
    # Other statement types.
    "explain": "EXPLAIN SELECT * FROM products",
    "describe": "DESCRIBE products",
    "show": "SHOW TABLES",
    "summarize": "SUMMARIZE products",
    "call": "CALL pragma_version()",
    "pragma": "PRAGMA database_list",
    # Files and network.
    "copy out": "COPY products TO 'stolen.csv'",
    "copy in": "COPY products FROM 'data/raw/products.csv'",
    "read csv": "SELECT * FROM read_csv('data/raw/products.csv')",
    "file scan": "SELECT * FROM 'data/raw/products.csv'",
    "read text": "SELECT * FROM read_text('config/datasets.yaml')",
    "glob": "SELECT * FROM glob('*')",
    "http": "SELECT * FROM read_csv('https://example.com/data.csv')",
    "attach": "ATTACH 'other.duckdb' AS other",
    "export": "EXPORT DATABASE 'dump'",
    # Configuration and extensions.
    "set": "SET threads = 1",
    "reset": "RESET memory_limit",
    "set variable": "SET VARIABLE x = 1",
    "install": "INSTALL httpfs",
    "load": "LOAD httpfs",
    "current setting": "SELECT current_setting('memory_limit')",
    "getvariable": "SELECT getvariable('x')",
    # Catalog and system objects outside the business tables.
    "information schema": "SELECT * FROM information_schema.tables",
    "duckdb view": "SELECT * FROM duckdb_tables",
    "duckdb function": "SELECT * FROM duckdb_settings()",
    "sqlite master": "SELECT * FROM sqlite_master",
    "pragma view": "SELECT * FROM pragma_database_list",
    "system catalog": "SELECT * FROM system.main.duckdb_databases()",
    "pg catalog": "SELECT * FROM pg_catalog.pg_class",
    "table function": "SELECT * FROM range(3)",
    "query function": "SELECT * FROM query('SELECT 1')",
    "query table": "SELECT * FROM query_table('products')",
    "subquery on system": "SELECT (SELECT COUNT(*) FROM duckdb_columns) AS n",
    "join to system": (
        "SELECT p.product_id FROM products p JOIN duckdb_tables t ON TRUE"
    ),
    "cte out of scope": (
        "SELECT * FROM (WITH duckdb_settings AS (SELECT 1) SELECT 1), duckdb_settings"
    ),
    "other catalog": "SELECT * FROM temp.main.products",
}


@pytest.mark.parametrize("sql", REJECTED.values(), ids=REJECTED.keys())
def test_rejects_unsafe_sql(project, sql):
    with pytest.raises(mcp_server.QueryRejected):
        mcp_server.run_query(sql)


@pytest.mark.parametrize("value", [None, 1, ["SELECT 1"], b"SELECT 1"])
def test_rejects_non_string_sql(project, value):
    with pytest.raises(mcp_server.QueryRejected):
        mcp_server.run_query(value)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 AS one",
        "FROM products SELECT product_id LIMIT 1",
        "(SELECT product_id FROM products ORDER BY 1 LIMIT 1)",
        "SELECT * FROM main.products LIMIT 1",
        "SELECT * FROM groundtruth.main.products LIMIT 1",
        "SELECT * FROM PRODUCTS LIMIT 1",
        "WITH p AS (SELECT * FROM products) SELECT COUNT(*) FROM p",
        (
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 5)"
            " SELECT SUM(i) FROM n"
        ),
        (
            "SELECT product_id FROM products WHERE supplier_id IN"
            " (SELECT supplier_id FROM suppliers WHERE location IS NOT NULL) LIMIT 1"
        ),
        "SELECT * FROM (VALUES (1, 'a')) AS t(x, y)",
        "SELECT 1 AS x UNION ALL SELECT 2 ORDER BY x",
        "-- leading comment\nSELECT 1 AS x; -- trailing comment",
    ],
)
def test_allows_read_only_selects(project, sql):
    result = mcp_server.run_query(sql)
    assert set(result) == {"columns", "rows", "truncated"}


def test_rejected_requests_leave_the_source_unchanged(project, database_fingerprint):
    before = database_fingerprint()
    counts = (
        "SELECT (SELECT COUNT(*) FROM products), (SELECT COUNT(*) FROM inventory_daily)"
    )
    expected = mcp_server.run_query(counts)["rows"]

    async def scenario():
        async with mcp_session(project) as client:
            refusals = [
                await client.call_tool("run_query", {"sql": sql})
                for sql in REJECTED.values()
            ]
            after = payload(await client.call_tool("run_query", {"sql": counts}))
            return refusals, after

    refusals, after = anyio.run(scenario)
    for result in refusals:
        assert error_text(result)
    assert after["rows"] == expected == [[30, 21900]]
    assert database_fingerprint() == before
    assert not (project / "stolen.csv").exists()
    assert not (project / "dump").exists()
    assert not (project / "other.duckdb").exists()


def test_query_errors_are_reported_not_raised_as_crashes(project):
    with pytest.raises(mcp_server.QueryError):
        mcp_server.run_query("SELECT no_such_column FROM products")


def test_connection_is_read_only_even_without_the_validator(project, monkeypatch):
    """Defense in depth: the database itself refuses writes and file access."""
    from groundtruth.mcp_server import _database

    with _database.connect() as db:
        for sql in (
            "CREATE TABLE x AS SELECT 1",
            "SELECT * FROM read_csv('data/raw/products.csv')",
            "SET enable_external_access = true",
            "RESET enable_external_access",
            "SET allow_community_extensions = true",
        ):
            with pytest.raises(duckdb.Error):
                db.execute(sql)


def test_connections_sharing_an_instance_are_each_locked_down(project):
    """An abandoned query's connection can still be open when the next one starts."""
    from groundtruth.mcp_server import _database

    with _database.connect() as first, _database.connect() as second:
        for db in (first, second):
            assert db.execute(
                "SELECT current_setting('enable_progress_bar'),"
                " current_setting('enable_external_access')"
            ).fetchone() == (False, False)
