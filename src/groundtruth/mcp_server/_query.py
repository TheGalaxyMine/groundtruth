"""Validate and run one bounded, read-only SELECT."""

import datetime
import json
import math
import threading
import time
import uuid
from decimal import Decimal
from typing import Any, TypedDict

import duckdb

from . import _database

MAX_ROWS = 1000
TIMEOUT_SECONDS = 10.0
# After interrupt(), how long to wait before abandoning a query that ignores it.
GRACE_SECONDS = 0.5
# Abandoned queries still running before new queries are refused.
MAX_ABANDONED = 2
MAX_RESPONSE_BYTES = 1_048_576  # UTF-8 JSON of the whole QueryResult

# Scalar functions that read settings, variables or the environment. Table
# functions are refused wholesale, so file readers never get this far.
_BLOCKED_FUNCTIONS = {
    "current_setting",
    "getvariable",
    "getenv",
    "query",
    "query_table",
}
_BLOCKED_PREFIXES = ("duckdb_", "pragma_", "read_", "parquet_", "json_execute")


class QueryResult(TypedDict):
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool


class QueryRejected(ValueError):
    """The request is not a single read-only SELECT over the business tables."""


class QueryError(ValueError):
    """A permitted query failed while binding or executing."""


class QueryTooLarge(QueryError):
    """The encoded result would exceed the response size limit."""


class QueryTimeout(TimeoutError):
    """The query was cancelled at the time limit."""


class QueryCancelled(Exception):
    """The caller cancelled the query before it finished."""


class QueryBusy(QueryError):
    """Too many abandoned queries are still stopping to start another."""


_connections = 0
_abandoned = 0
_connections_lock = threading.Lock()
_Worker = threading.Thread


def open_connections() -> int:
    """Connections still held by queries, including abandoned ones that are finishing."""
    with _connections_lock:
        return _connections


def abandoned_queries() -> int:
    """Timed-out or cancelled queries that ignored interrupt() and are still running."""
    with _connections_lock:
        return _abandoned


def run_query(sql: str) -> QueryResult:
    """Execute one read-only SELECT, cap it at 1,000 rows and cancel it after 10 seconds."""
    return execute(sql)


def execute(sql: str, cancel: threading.Event | None = None) -> QueryResult:
    """Run a query in a worker that owns its connection, so a stuck query can be abandoned.

    The worker validates, executes and converts, then closes the connection itself.
    On timeout or cancellation the caller interrupts DuckDB, waits a short grace
    period and returns; a query that ignores the interrupt finishes in the
    background and still closes its connection.
    """
    global _connections, _abandoned
    if not isinstance(sql, str):
        raise QueryRejected("sql must be a string containing one SELECT statement")
    # Each abandoned query can hold CPU and memory beyond the limits until it ends.
    if abandoned_queries() >= MAX_ABANDONED:
        raise QueryBusy(
            "Server busy: an earlier query is still stopping; retry shortly"
        )
    timeout = TIMEOUT_SECONDS
    cancel = cancel or threading.Event()
    db = _database.connect()
    with _connections_lock:
        _connections += 1
    guard = threading.Lock()  # interrupt() never races close()
    closed = False
    abandoned = False
    outcome: dict[str, Any] = {}

    def release() -> None:
        nonlocal closed
        global _connections, _abandoned
        with guard:
            if closed:
                return
            closed = True
            db.close()
            with _connections_lock:
                _connections -= 1
                if abandoned:
                    _abandoned -= 1

    def work() -> None:
        try:
            _validate(db, sql)
            cursor = db.execute(sql)
            columns = [column[0] for column in cursor.description]
            rows = cursor.fetchmany(MAX_ROWS + 1)
            truncated = len(rows) > MAX_ROWS
            outcome["result"] = QueryResult(
                columns=columns,
                rows=_bounded_rows(columns, rows[:MAX_ROWS], truncated),
                truncated=truncated,
            )
        except BaseException as error:  # noqa: BLE001 - re-raised in the caller's thread
            outcome["error"] = error
        finally:
            release()

    try:
        worker = _Worker(target=work, name="groundtruth-query", daemon=True)
        worker.start()
    except BaseException:
        release()
        raise
    deadline = time.monotonic() + timeout
    while worker.is_alive() and not cancel.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        worker.join(min(remaining, 0.05))

    if worker.is_alive():
        with guard:
            if not closed:
                db.interrupt()
        worker.join(GRACE_SECONDS)
        with guard:
            if not closed:  # still running: count it until the worker releases
                abandoned = True
                with _connections_lock:
                    _abandoned += 1
        if cancel.is_set():
            raise QueryCancelled("cancelled by client")
        raise QueryTimeout(f"Query cancelled after {timeout:g} seconds")

    if "error" in outcome:
        error = outcome["error"]
        if isinstance(error, duckdb.Error):
            raise QueryError(_message(error)) from None
        raise error
    return outcome["result"]


def _encoded(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _bounded_rows(
    columns: list[str], rows: list[tuple], truncated: bool
) -> list[list[Any]]:
    """Convert the capped rows while counting the exact encoded size of the result."""
    size = _encoded(QueryResult(columns=columns, rows=[], truncated=truncated))
    converted = []
    for index, row in enumerate(rows):
        separator = 2 if index else 0  # ", " between rows
        # A cheap lower bound refuses a giant cell before it is ever serialized.
        if (
            size + separator + _minimum_size(row, MAX_RESPONSE_BYTES - size)
            > MAX_RESPONSE_BYTES
        ):
            raise _too_large()
        cells = [_cell(value) for value in row]
        size += separator + _encoded(cells)
        if size > MAX_RESPONSE_BYTES:
            raise _too_large()
        converted.append(cells)
    return converted


def _minimum_size(value: Any, budget: int) -> int:
    """A lower bound on encoded bytes, stopping once it exceeds the budget."""
    if isinstance(value, str):
        return len(value) + 2
    if isinstance(value, (bytes, bytearray, memoryview)):
        return 2 * len(value) + 2
    if isinstance(value, dict):
        value = [*value.keys(), *value.values()]
    if isinstance(value, (list, tuple)):
        total = 2  # brackets
        for index, item in enumerate(value):
            total += _minimum_size(item, budget - total) + (2 if index else 0)
            if total > budget:
                break
        return total
    return 1


def _too_large() -> QueryTooLarge:
    return QueryTooLarge(
        f"Result exceeds the {MAX_RESPONSE_BYTES:,} byte (1 MiB) response limit."
        " Select fewer columns or aggregate the rows in SQL."
    )


def _validate(db: duckdb.DuckDBPyConnection, sql: str) -> None:
    try:
        statements = db.extract_statements(sql)
    except duckdb.Error as error:
        raise QueryRejected(f"Could not parse SQL: {_message(error)}") from None
    if len(statements) != 1:
        raise QueryRejected(
            f"Expected exactly one SELECT statement, got {len(statements)}"
        )
    if statements[0].type != duckdb.StatementType.SELECT:
        raise QueryRejected(f"Only SELECT is allowed, got {statements[0].type.name}")

    # The parser's own tree, so the check sees exactly what will execute.
    try:
        tree = json.loads(
            db.execute(
                "SELECT json_serialize_sql(?, skip_null := true, skip_empty := true)",
                [sql],
            ).fetchone()[0]
        )
    except RecursionError:
        raise QueryRejected(
            "Query is nested too deeply; flatten subqueries or use WITH"
        ) from None
    if not isinstance(tree, dict) or not isinstance(tree.get("statements"), list):
        raise _unexpected()
    if tree.get("error") or len(tree.get("statements", [])) != 1:
        raise QueryRejected(
            "Only a single read-only SELECT is allowed: "
            + tree.get("error_message", "unsupported statement")
        )
    allowed = set(_database.loaded_tables(db))
    catalog = _database.catalog_name(db)
    try:
        _check(tree["statements"][0], frozenset(), allowed, catalog)
    except RecursionError:
        raise QueryRejected(
            "Query is nested too deeply; flatten subqueries or use WITH"
        ) from None
    _check_plan(db, sql, allowed, catalog)


def _check(node: Any, ctes: frozenset[str], tables: set[str], catalog: str) -> None:
    if isinstance(node, list):
        for item in node:
            _check(item, ctes, tables, catalog)
        return
    if not isinstance(node, dict):
        return

    cte_map = node.get("cte_map")
    if cte_map is not None:
        if not isinstance(cte_map, dict) or not isinstance(
            cte_map.get("map", []), list
        ):
            raise _unexpected()
        ctes = _check_ctes(cte_map.get("map", []), ctes, tables, catalog)

    # "type" is a string for query nodes but an object for typed literals.
    kind = node.get("type")
    kind = kind if isinstance(kind, str) else None
    if kind == "BASE_TABLE":
        _check_table(node, ctes, tables, catalog)
    elif kind in {"TABLE_FUNCTION", "SHOW_REF"}:
        raise QueryRejected(
            "Only the business tables can be queried; table functions, files and"
            " SHOW/DESCRIBE/SUMMARIZE are not available"
        )
    elif node.get("class") == "FUNCTION":
        name = str(node.get("function_name", "")).lower()
        if name in _BLOCKED_FUNCTIONS or name.startswith(_BLOCKED_PREFIXES):
            raise QueryRejected(f"Function {name}() is not available")

    for key, value in node.items():
        if key != "cte_map" and isinstance(value, (dict, list)):
            _check(value, ctes, tables, catalog)


def _check_ctes(
    entries: list, outer: frozenset[str], tables: set[str], catalog: str
) -> frozenset[str]:
    """Scope CTEs as DuckDB binds them and return the names the main body sees.

    Each body sees the outer scope and the CTEs defined before it. It sees its
    own name only in the recursive term of a recursive CTE; anywhere else a
    self-reference binds to the catalog, so it must not count as a CTE.
    """
    visible = set(outer)
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("key"), str):
            raise _unexpected()
        name = entry["key"].lower()
        definition = entry.get("value", {})
        if not isinstance(definition, dict):
            raise _unexpected()
        body = definition.get("query_node", {})
        scope = frozenset(visible)
        for key, value in definition.items():
            if key != "query_node":
                _check(value, scope, tables, catalog)
        if (
            isinstance(body, dict)
            and body.get("type") == "RECURSIVE_CTE_NODE"
            and str(body.get("cte_name", "")).lower() == name
        ):
            for key, value in body.items():
                inner = scope | {name} if key == "right" else scope
                _check(value, inner, tables, catalog)
        else:
            _check(body, scope, tables, catalog)
        visible.add(name)
    return frozenset(visible)


# Physical operators that read nothing outside the query itself.
_SAFE_LEAVES = {
    "DUMMY_SCAN",
    "COLUMN_DATA_SCAN",
    "EXPRESSION_SCAN",
    "EMPTY_RESULT",
    "CTE_SCAN",
    "REC_CTE_SCAN",
    "RECURSIVE_CTE_SCAN",
    "DELIM_SCAN",
    "CHUNK_SCAN",
}


def _check_plan(
    db: duckdb.DuckDBPyConnection, sql: str, tables: set[str], catalog: str
) -> None:
    """After binding, every relation read must be a business table scan."""
    try:
        rows = db.execute("EXPLAIN (FORMAT JSON) " + sql).fetchall()
        plans = json.loads(rows[0][1])
    except duckdb.Error as error:
        raise QueryError(_message(error)) from None
    except (IndexError, ValueError, TypeError):
        raise QueryRejected("Could not verify the query plan") from None
    stack = list(plans if isinstance(plans, list) else [plans])
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            raise QueryRejected("Could not verify the query plan")
        name = str(node.get("name", "")).strip().upper()
        info = node.get("extra_info")
        info = info if isinstance(info, dict) else {}
        children = node.get("children") or []
        if not isinstance(children, list):
            raise QueryRejected("Could not verify the query plan")
        table = info.get("Table")
        if table is not None:
            parts = str(table).lower().split(".")
            prefix_ok = parts[:-1] in ([], ["main"], [catalog.lower(), "main"])
            if not (prefix_ok and parts[-1] in tables):
                raise _outside()
        elif "Function" in info or (not children and name not in _SAFE_LEAVES):
            raise _outside()
        stack.extend(children)


def _unexpected() -> QueryRejected:
    return QueryRejected("Could not verify the query structure")


def _outside() -> QueryRejected:
    return QueryRejected(
        "Query reads objects outside the business tables; only these can be queried"
    )


def _check_table(
    node: dict, ctes: frozenset[str], tables: set[str], catalog: str
) -> None:
    name = str(node.get("table_name", ""))
    schema = str(node.get("schema_name", "")).lower()
    database = str(node.get("catalog_name", "")).lower()
    if not schema and not database and name.lower() in ctes:
        return
    if (
        name.lower() in tables
        and schema in {"", "main"}
        and database in {"", catalog.lower()}
    ):
        return
    shown = ".".join(part for part in (database, schema, name) if part)
    raise QueryRejected(
        f"Table {shown!r} is not available. Business tables: {', '.join(sorted(tables))}"
    )


def _cell(value: Any) -> Any:
    """Convert DuckDB values to JSON: ISO dates, finite numbers and nulls."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, (float, Decimal)):
        number = float(value)
        if not math.isfinite(number):
            raise QueryError("Result contains a non-finite number")
        return number
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        return _duration(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, (list, tuple)):
        return [_cell(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _cell(item) for key, item in value.items()}
    return str(value)


def _duration(value: datetime.timedelta) -> str:
    """ISO 8601 duration such as P2DT4S or -PT1.5S."""
    micros = value // datetime.timedelta(microseconds=1)
    sign = "-" if micros < 0 else ""
    days, micros = divmod(abs(micros), 86_400_000_000)
    hours, micros = divmod(micros, 3_600_000_000)
    minutes, micros = divmod(micros, 60_000_000)
    seconds = f"{micros / 1_000_000:.6f}".rstrip("0").rstrip(".")
    clock = "".join(
        f"{amount}{unit}"
        for amount, unit in ((hours, "H"), (minutes, "M"), (seconds, "S"))
        if amount not in (0, "0")
    )
    if not days and not clock:
        return "PT0S"
    return sign + "P" + (f"{days}D" if days else "") + (f"T{clock}" if clock else "")


def _message(error: BaseException) -> str:
    # DuckDB's full text names candidate columns, which helps the agent recover.
    text = str(error).strip() or type(error).__name__
    return text[:2000]
