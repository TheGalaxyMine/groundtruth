"""Bound the encoded response, not just the row count."""

import json
import time

import anyio
import pytest
from mcp_helpers import error_text, mcp_session, payload, read_log

from groundtruth import mcp_server

LIMIT = 1_048_576


def encoded_size(result):
    return len(json.dumps(result, ensure_ascii=False).encode("utf-8"))


def overhead(columns, truncated=False):
    """Bytes of a one-row, one-empty-string-cell result around the cell's text."""
    return encoded_size({"columns": columns, "rows": [[""]], "truncated": truncated})


@pytest.mark.parametrize("character, width", [("x", 1), ("é", 2)])
def test_limit_is_exact_in_utf8_bytes(project, character, width):
    fixed = overhead(["s"])
    fits = (LIMIT - fixed) // width
    result = mcp_server.run_query(f"SELECT repeat('{character}', {fits}) AS s")
    assert encoded_size(result) <= LIMIT
    assert encoded_size(result) > LIMIT - width

    with pytest.raises(mcp_server.QueryTooLarge):
        mcp_server.run_query(f"SELECT repeat('{character}', {fits + 1}) AS s")


def test_limit_counts_every_row(project):
    # 1,000 rows of about 1,100 bytes each exceed the limit together.
    with pytest.raises(mcp_server.QueryTooLarge) as caught:
        mcp_server.run_query(
            "SELECT repeat('x', 1100) AS s FROM order_lines LIMIT 1000"
        )
    message = str(caught.value)
    assert "1 MiB" in message
    assert "fewer columns" in message and "aggregate" in message


def test_single_huge_cell_is_rejected_quickly(project):
    started = time.monotonic()
    with pytest.raises(mcp_server.QueryTooLarge):
        mcp_server.run_query("SELECT repeat('x', 100000000) AS s")
    assert time.monotonic() - started < 5


def test_too_large_is_a_tool_error_and_the_server_recovers(project):
    agg = "SELECT string_agg(order_line_id, ',') AS ids FROM order_lines"

    async def scenario():
        async with mcp_session(project) as client:
            started = time.monotonic()
            huge = await client.call_tool(
                "run_query", {"sql": "SELECT repeat('x', 100000000) AS s"}
            )
            elapsed = time.monotonic() - started
            big = payload(await client.call_tool("run_query", {"sql": agg}))
            small = payload(
                await client.call_tool(
                    "run_query", {"sql": "SELECT COUNT(*) AS n FROM warehouses"}
                )
            )
            return huge, elapsed, big, small

    huge, elapsed, big, small = anyio.run(scenario)
    assert "fewer columns" in error_text(huge)
    assert elapsed < 10
    assert 100_000 < encoded_size(big) < LIMIT
    assert big["rows"][0][0].count(",") == 13_550
    assert small["rows"] == [[2]]

    statuses = [r["status"] for r in read_log(project / "results/mcp_calls.jsonl")]
    assert statuses == ["error", "ok", "ok"]


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("INTERVAL 3 DAY", "P3D"),
        ("INTERVAL '1 hour 30 minutes'", "PT1H30M"),
        ("INTERVAL '2 days 4 seconds'", "P2DT4S"),
        ("INTERVAL '1.5 seconds'", "PT1.5S"),
        ("INTERVAL 0 SECOND", "PT0S"),
        ("-INTERVAL 1 DAY", "-P1D"),
        ("DATE '2025-03-31' - DATE '2025-03-01'", 30),
    ],
)
def test_intervals_are_iso_durations(project, expression, expected):
    assert mcp_server.run_query(f"SELECT {expression} AS d")["rows"] == [[expected]]
