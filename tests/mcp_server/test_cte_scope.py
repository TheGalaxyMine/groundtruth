"""CTE names are visible only where DuckDB binds them, and the plan is checked too."""

import re

import duckdb
import pytest

from groundtruth import mcp_server
from groundtruth.mcp_server import _query

FORMS = {
    "plain": "WITH {n} AS (SELECT * FROM {n}) SELECT * FROM {n}",
    "recursive": "WITH RECURSIVE {n} AS (SELECT * FROM {n}) SELECT * FROM {n}",
    "recursive anchor": (
        "WITH RECURSIVE {n} AS (SELECT * FROM {n} UNION ALL SELECT * FROM {n})"
        " SELECT * FROM {n}"
    ),
    "subquery": "SELECT * FROM (WITH {n} AS (SELECT * FROM {n}) SELECT * FROM {n})",
    "later cte": (
        "WITH first AS (SELECT 1 AS x), {n} AS (SELECT * FROM {n}) SELECT * FROM {n}"
    ),
}

# The reviewer's reproductions, which returned data before the fix.
REPRODUCED = [
    "WITH pg_settings AS (SELECT * FROM pg_settings) SELECT count(*) FROM pg_settings",
    (
        "WITH duckdb_databases AS (SELECT path FROM duckdb_databases)"
        " SELECT * FROM duckdb_databases"
    ),
    "WITH duckdb_tables AS (SELECT comment FROM duckdb_tables) SELECT * FROM duckdb_tables",
]


@pytest.fixture(scope="module")
def system_names(checked_project):
    with duckdb.connect(
        str(checked_project / "data/groundtruth.duckdb"), read_only=True
    ) as db:
        views = db.execute(
            "SELECT DISTINCT view_name FROM duckdb_views() WHERE internal"
        ).fetchall()
        functions = db.execute(
            "SELECT DISTINCT function_name FROM duckdb_functions()"
            " WHERE function_type = 'table'"
        ).fetchall()
    names = sorted({name for (name,) in views + functions})
    # Quote names that are not plain identifiers.
    quoted = [n if re.fullmatch(r"[a-z_][a-z0-9_]*", n) else f'"{n}"' for n in names]
    assert len(views) > 40 and len(functions) > 100
    return quoted


@pytest.mark.parametrize("form", FORMS.values(), ids=FORMS.keys())
def test_self_named_ctes_never_reach_system_objects(project, system_names, form):
    leaked = []
    for name in system_names:
        try:
            mcp_server.run_query(form.format(n=name))
        except (mcp_server.QueryRejected, mcp_server.QueryError):
            continue
        leaked.append(name)
    assert leaked == []


@pytest.mark.parametrize("sql", REPRODUCED)
def test_reviewer_reproductions_are_rejected(project, sql):
    with pytest.raises(mcp_server.QueryRejected):
        mcp_server.run_query(sql)


@pytest.mark.parametrize("sql", REPRODUCED)
def test_plan_check_alone_rejects_system_views(project, monkeypatch, sql):
    """Defense in depth: with the syntax check disabled, the bound plan still refuses."""
    monkeypatch.setattr(_query, "_check", lambda *args: None)
    with pytest.raises(mcp_server.QueryRejected, match="business tables"):
        mcp_server.run_query(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM duckdb_settings()",
        "SELECT * FROM range(3)",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM sqlite_master",
        "SELECT (SELECT COUNT(*) FROM duckdb_columns) AS n",
        "SELECT 1 AS x WHERE EXISTS (SELECT 1 FROM pg_settings)",
    ],
)
def test_plan_check_alone_rejects_other_system_access(project, monkeypatch, sql):
    monkeypatch.setattr(_query, "_check", lambda *args: None)
    with pytest.raises(mcp_server.QueryRejected):
        mcp_server.run_query(sql)


@pytest.mark.parametrize(
    "sql",
    [
        # A self-reference that falls through to a business table is fine.
        "WITH products AS (SELECT * FROM products) SELECT COUNT(*) AS n FROM products",
        (
            "WITH a AS (SELECT product_id FROM products), b AS (SELECT * FROM a)"
            " SELECT COUNT(*) AS n FROM b"
        ),
        (
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 5)"
            " SELECT SUM(i) AS n FROM n"
        ),
        (
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 3),"
            " m AS (SELECT * FROM n) SELECT COUNT(*) AS n FROM m"
        ),
        "SELECT * FROM (WITH p AS (SELECT * FROM products) SELECT COUNT(*) AS n FROM p)",
        (
            "WITH p AS (SELECT * FROM products)"
            " SELECT (SELECT COUNT(*) FROM p) + (SELECT COUNT(*) FROM p) AS n"
        ),
    ],
)
def test_legitimate_ctes_still_run(project, sql):
    [[value]] = mcp_server.run_query(sql)["rows"]
    assert value


def test_catalog_sql_passes_both_checks(project):
    for item in mcp_server.list_metrics():
        sql = mcp_server.get_metric(item["id"])["sql"]
        result = mcp_server.run_query(sql)
        assert result["columns"] == [item["id"]]
