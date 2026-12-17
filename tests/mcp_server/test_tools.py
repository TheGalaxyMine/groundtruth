"""Use a real SDK client over stdio against the checked raw database."""

import math

import anyio
import pytest
from mcp_helpers import error_text, mcp_session, payload

from groundtruth import metrics

TOOLS = {"list_metrics", "get_metric", "describe_table", "run_query"}
TABLES = {
    "warehouses",
    "suppliers",
    "products",
    "customers",
    "inventory_policy",
    "inventory_daily",
    "orders",
    "order_lines",
    "purchase_orders",
}


def test_lists_exactly_four_read_only_tools(project):
    async def scenario():
        async with mcp_session(project) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in anyio.run(scenario)}
    assert set(tools) == TOOLS
    arguments = {
        "list_metrics": set(),
        "get_metric": {"id"},
        "describe_table": {"table"},
        "run_query": {"sql"},
    }
    for name, tool in tools.items():
        schema = tool.input_schema
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert set(schema["properties"]) == arguments[name]
        assert set(schema.get("required", [])) == arguments[name]
        assert tool.description
        assert tool.output_schema["type"] == "object"
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.open_world_hint is False


def test_catalog_matches_the_metrics_package(project):
    async def scenario():
        async with mcp_session(project) as client:
            summaries = payload(await client.call_tool("list_metrics", {}))
            definitions = [
                payload(await client.call_tool("get_metric", {"id": item["id"]}))
                for item in summaries
            ]
            return summaries, definitions

    summaries, definitions = anyio.run(scenario)
    assert summaries == metrics.list_metrics()
    assert len(summaries) == 10
    assert definitions == [metrics.get_metric(item["id"]) for item in summaries]


def test_rejects_unknown_names_and_malformed_arguments(project):
    calls = [
        ("get_metric", {"id": "stock_out_rate"}),
        ("get_metric", {}),
        ("get_metric", {"id": 7}),
        ("get_metric", {"id": "stockout_rate", "run_id": "2026-12-13"}),
        ("list_metrics", {"verbose": True}),
        ("describe_table", {"table": "inventory"}),
        ("describe_table", {"table": "duckdb_tables"}),
        ("describe_table", {"table": "information_schema.tables"}),
        ("describe_table", {"table": "main.products"}),
        ("run_query", {"sql": ["SELECT 1"]}),
        ("drop_table", {"table": "products"}),
    ]

    async def scenario():
        async with mcp_session(project) as client:
            return [await client.call_tool(name, args) for name, args in calls]

    for (name, _), result in zip(calls, anyio.run(scenario), strict=True):
        assert error_text(result), name


def test_describes_inventory_daily_in_column_order(project):
    async def scenario():
        async with mcp_session(project) as client:
            return payload(
                await client.call_tool("describe_table", {"table": "inventory_daily"})
            )

    description = anyio.run(scenario)
    assert description["table"] == "inventory_daily"
    assert [(c["name"], c["type"]) for c in description["columns"]] == [
        ("date", "DATE"),
        ("warehouse_id", "VARCHAR"),
        ("product_id", "VARCHAR"),
        ("on_hand_units", "INTEGER"),
        ("units_received", "INTEGER"),
        ("units_shipped", "INTEGER"),
    ]
    assert "end of the day" in description["columns"][3]["description"]


def test_describes_every_business_table(project):
    async def scenario():
        async with mcp_session(project) as client:
            return {
                table: payload(
                    await client.call_tool("describe_table", {"table": table})
                )
                for table in sorted(TABLES)
            }

    for table, description in anyio.run(scenario).items():
        assert description["table"] == table
        assert description["columns"]
        for column in description["columns"]:
            assert set(column) == {"name", "type", "description"}
            assert column["description"].strip(), (table, column["name"])


def test_returns_rows_in_column_order_with_iso_dates_and_nulls(project):
    sql = """
        SELECT po_id, received_date, order_date, unit_cost, units_received
        FROM purchase_orders
        WHERE received_date IS NULL
        ORDER BY po_id
        LIMIT 2
    """

    async def scenario():
        async with mcp_session(project) as client:
            simple = payload(
                await client.call_tool(
                    "run_query",
                    {"sql": "SELECT product_id FROM products ORDER BY product_id"},
                )
            )
            nulls = payload(await client.call_tool("run_query", {"sql": sql}))
            return simple, nulls

    simple, nulls = anyio.run(scenario)
    assert simple["columns"] == ["product_id"]
    assert simple["rows"][:2] == [["P001"], ["P002"]]
    assert len(simple["rows"]) == 30 and simple["truncated"] is False

    assert nulls["columns"] == [
        "po_id",
        "received_date",
        "order_date",
        "unit_cost",
        "units_received",
    ]
    assert len(nulls["rows"]) == 2
    for po_id, received, ordered, cost, units in nulls["rows"]:
        assert isinstance(po_id, str)
        assert received is None and units is None
        assert isinstance(ordered, str) and len(ordered) == 10 and ordered[4] == "-"
        assert isinstance(cost, float) and math.isfinite(cost)


def test_runs_every_catalog_query_unchanged(project):
    """The integration note: all ten shared queries, including turnover's CTEs."""
    ids = [item["id"] for item in metrics.list_metrics()]
    assert "inventory_turnover" in ids
    assert "WITH" in metrics.get_metric("inventory_turnover")["sql"].upper()

    async def scenario():
        async with mcp_session(project) as client:
            results = {}
            for metric_id in ids:
                sql = payload(await client.call_tool("get_metric", {"id": metric_id}))
                results[metric_id] = payload(
                    await client.call_tool("run_query", {"sql": sql["sql"]})
                )
            return results

    for metric_id, result in anyio.run(scenario).items():
        assert result["columns"] == [metric_id]
        assert result["truncated"] is False
        [[value]] = result["rows"]
        expected = metrics.compute(metric_id, {})
        assert value == pytest.approx(expected, rel=1e-12, abs=0), metric_id


def test_caps_results_at_one_thousand_rows(project):
    base = "SELECT date, product_id FROM inventory_daily ORDER BY date, warehouse_id, product_id"

    async def scenario():
        async with mcp_session(project) as client:
            return [
                payload(await client.call_tool("run_query", {"sql": sql}))
                for sql in (
                    base + " LIMIT 0",
                    base + " LIMIT 1000",
                    base + " LIMIT 1001",
                    base,
                )
            ]

    empty, exact, over, full = anyio.run(scenario)
    assert empty == {"columns": ["date", "product_id"], "rows": [], "truncated": False}
    assert len(exact["rows"]) == 1000 and exact["truncated"] is False
    assert len(over["rows"]) == 1000 and over["truncated"] is True
    assert over["rows"] == exact["rows"]
    assert len(full["rows"]) == 1000 and full["truncated"] is True


def test_march_2025_stockout_rate_for_p009_at_w01(project):
    """Tool-only demonstration: 3 zero-stock days out of 31."""
    evidence = """
        SELECT COUNT(*) AS days,
               SUM(CASE WHEN on_hand_units = 0 THEN 1 ELSE 0 END) AS zero_stock_days,
               AVG(CASE WHEN on_hand_units = 0 THEN 1 ELSE 0 END) AS stockout_rate
        FROM inventory_daily
        WHERE product_id = 'P009' AND warehouse_id = 'W01'
          AND date >= DATE '2025-03-01' AND date < DATE '2025-04-01'
    """

    async def scenario():
        async with mcp_session(project) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            catalog = payload(await client.call_tool("list_metrics", {}))
            definition = payload(
                await client.call_tool("get_metric", {"id": "stockout_rate"})
            )
            table = payload(
                await client.call_tool("describe_table", {"table": "inventory_daily"})
            )
            result = payload(await client.call_tool("run_query", {"sql": evidence}))
            return names, catalog, definition, table, result

    names, catalog, definition, table, result = anyio.run(scenario)
    assert names == TOOLS
    assert "stockout_rate" in {item["id"] for item in catalog}
    assert "on_hand_units = 0" in definition["sql"]
    assert "on_hand_units" in {column["name"] for column in table["columns"]}
    assert result["columns"] == ["days", "zero_stock_days", "stockout_rate"]
    [[days, zero_days, rate]] = result["rows"]
    assert (days, zero_days) == (31, 3)
    assert rate == pytest.approx(3 / 31, abs=1e-12)
    assert rate == pytest.approx(
        metrics.compute(
            "stockout_rate", {"product": "P009", "warehouse": "W01", "month": "2025-03"}
        ),
        abs=1e-12,
    )
