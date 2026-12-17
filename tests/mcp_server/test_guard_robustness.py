"""The guard handles every shape DuckDB serializes and fails closed with clear errors."""

import pytest

from groundtruth import mcp_server


@pytest.mark.parametrize(
    "sql, expected",
    [
        # Sampling serializes a literal whose "type" key is an object.
        ("SELECT COUNT(*) AS n FROM products USING SAMPLE 2 ROWS", [[2]]),
        # System sampling may legitimately pick no vectors, so only require that it runs.
        ("SELECT COUNT(*) AS n FROM order_lines TABLESAMPLE 10%", None),
        (
            "SELECT COUNT(*) AS n FROM inventory_daily USING SAMPLE 5 PERCENT (bernoulli)",
            None,
        ),
        (
            "SELECT 1::BIGINT AS a, 2::HUGEINT AS b, 1.5::DECIMAL(4, 1) AS c",
            [[1, 2, 1.5]],
        ),
        (
            "SELECT [1, 2] AS l, {'k': 1} AS s, MAP {'a': 1} AS m, 'x'::VARCHAR AS v",
            None,
        ),
        (
            (
                "SELECT CAST(order_date AS TIMESTAMP) + INTERVAL 1 DAY AS t,"
                " TRY_CAST('3' AS INTEGER) AS i FROM orders ORDER BY order_id LIMIT 1"
            ),
            None,
        ),
        (
            (
                "SELECT product_id FROM products WHERE unit_cost > 10::DECIMAL(18, 2)"
                " AND category IN ('Electrical', 'Plumbing') ORDER BY 1 LIMIT 1"
            ),
            None,
        ),
        (
            (
                "WITH s AS (SELECT * FROM order_lines USING SAMPLE 10 ROWS)"
                " SELECT COUNT(*) AS n FROM s"
            ),
            [[10]],
        ),
    ],
)
def test_sampling_and_literal_heavy_queries_run(project, sql, expected):
    result = mcp_server.run_query(sql)
    if expected is not None:
        assert result["rows"] == expected
    else:
        assert result["rows"]


@pytest.mark.parametrize("depth", [400, 900])
def test_deep_nesting_is_rejected_clearly(project, depth):
    sql = "SELECT * FROM (" * depth + "SELECT 1 AS x" + ") t" * depth
    with pytest.raises(mcp_server.QueryRejected, match="nested too deeply"):
        mcp_server.run_query(sql)


def test_moderate_nesting_still_runs(project):
    sql = "SELECT * FROM (" * 50 + "SELECT 1 AS x" + ") t" * 50
    assert mcp_server.run_query(sql)["rows"] == [[1]]
