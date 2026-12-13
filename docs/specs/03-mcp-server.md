# 03 · MCP server

Wave 2 · `feat/mcp-server` · Start after Gate 1.

**Goal** — Let an MCP client discover the metric definitions, inspect a real table and compute an answer through four logged, read-only tools.

**Ownership** — `src/groundtruth/mcp_server/` and its matching tests in `tests/mcp_server/`. Follow the [MCP contract](../contracts.md#mcp-tools) and the [metric contract](../contracts.md#metric-definitions).

## Reads and writes

- Open `data/groundtruth.duckdb` read-only. Use the public `groundtruth.metrics` catalog, the loaded table schema and [column meanings](../../data/README.md#columns).
- Return structured tool results or MCP errors. Write each call to `results/runs/<date>/tool_calls.jsonl` for a runner session or `results/mcp_calls.jsonl` for standalone clients. Keep the protocol stream free of diagnostic text.
- Start a local stdio server with `python -m groundtruth.mcp_server` using the official MCP Python SDK. Receive run, question and model IDs from the session as specified in the contract. The agent supplies only the documented tool arguments.

## Public interface

Expose exactly these tools from `groundtruth.mcp_server`.

| Signature | Behavior |
|---|---|
| `list_metrics() -> list[MetricSummary]` | List the ten metric IDs, names and descriptions. |
| `get_metric(id: str) -> Metric` | Return the complete shared definition. |
| `describe_table(table: str) -> TableDescription` | Return ordered column names, types and descriptions for a loaded table. |
| `run_query(sql: str) -> QueryResult` | Execute one read-only SELECT, cap the result at 1,000 rows and cancel after 10 seconds. |

## Tests to write first

1. Use an SDK client to enumerate exactly four tools. Compare the list and a full definition with the metrics package. Check unknown metrics and tables return errors. Verify all six columns of `inventory_daily` and their types.
2. Execute a simple SELECT and a turnover query with read-only CTEs. Check column order, JSON dates and nulls. Test empty results, exactly 1,000 rows and 1,001 rows. Only the last result should be truncated.
3. Reject mutations, multi-statement input, access outside the business tables, file or network operations, configuration changes and extension loading. Confirm rejected requests leave the source tables unchanged.
4. Force a timeout, verify execution stops and run a subsequent query successfully. Log successes, refusals and timeouts once each with the agent, input, elapsed time and correct session identifiers. Keep separate questions' traces distinct.
5. After the automated tests pass, connect Claude Desktop to the stdio server. Ask for the March 2025 stockout rate of P009 at W01. Confirm the trace shows only the four allowed tools and SQL evidence for 3 zero-stock days out of 31.

Run `python -m pytest tests/mcp_server`. Save the manual demonstration as review evidence.

**Done when** — Claude Desktop answers a question using only these tools
