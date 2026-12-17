"""Serve the four tools over stdio with the official MCP Python SDK."""

import json
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from . import _database
from ._query import QueryTimeout, execute
from ._tables import describe_table

SESSION_VARIABLES = (
    "GROUNDTRUTH_RUN_ID",
    "GROUNDTRUTH_QUESTION_ID",
    "GROUNDTRUTH_MODEL_ID",
)
_RUN_ID = re.compile(r"\d{4}-\d{2}-\d{2}(?:-\d{2,})?")


@dataclass(frozen=True)
class Session:
    run_id: str | None
    question_id: str | None
    model_id: str | None

    @property
    def log_path(self) -> Path:
        if self.run_id is None:
            return Path("results/mcp_calls.jsonl")
        return Path("results/runs") / self.run_id / "tool_calls.jsonl"


def session_from_environment(environ: Mapping[str, str]) -> Session:
    """Read runner identifiers: all three for a runner session, none for standalone."""
    values = {name: environ.get(name) for name in SESSION_VARIABLES}
    present = [name for name, value in values.items() if value is not None]
    if not present:
        return Session(None, None, None)
    if len(present) != len(SESSION_VARIABLES):
        missing = sorted(set(SESSION_VARIABLES) - set(present))
        raise ValueError(
            f"Runner sessions must set all three identifiers; missing {missing}"
        )
    for name, value in values.items():
        if not value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError(f"{name} must be a nonempty single-line string")
    if not _RUN_ID.fullmatch(values["GROUNDTRUTH_RUN_ID"]):
        raise ValueError(
            "GROUNDTRUTH_RUN_ID must be a UTC date such as 2026-12-13 or 2026-12-13-02"
        )
    return Session(*values.values())


class CallLog:
    """Append one JSON line per tool call; one write per line keeps concurrent appends whole."""

    def __init__(self, session: Session):
        self.session = session
        self.path = session.log_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def write(self, *, agent, tool, arguments, started_at, elapsed_ms, status, error):
        record = {
            "run_id": self.session.run_id,
            "question_id": self.session.question_id,
            "model_id": self.session.model_id,
            "agent": agent,
            "tool": tool,
            "input": arguments,
            "started_at": started_at,
            "elapsed_ms": elapsed_ms,
            "status": status,
            "error": error,
        }
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        with self._lock:
            descriptor = os.open(
                self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644
            )
            try:
                os.write(descriptor, line.encode("utf-8"))
            finally:
                os.close(descriptor)


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


_SUMMARY = _object(
    {
        "id": {"type": "string"},
        "name": {"type": "string"},
        "description": {"type": "string"},
    }
)
_METRIC = _object(
    {
        "id": {"type": "string"},
        "name": {"type": "string"},
        "description": {"type": "string"},
        "unit": {"type": "string"},
        "grain": {"type": "array", "items": {"type": "string"}},
        "filters": {"type": "array", "items": {"type": "string"}},
        "sql": {"type": "string"},
    }
)
_COLUMN = _object(
    {
        "name": {"type": "string"},
        "type": {"type": "string"},
        "description": {"type": "string"},
    }
)
_TABLES = ", ".join(_database.BUSINESS_TABLES)
_READ_ONLY = types.ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


@dataclass(frozen=True)
class _Tool:
    definition: types.Tool
    call: Callable[..., Any]
    cancellable: bool = False


def _metrics():
    # Imported lazily so the catalog is read from the server's working directory.
    from groundtruth import metrics

    return metrics


TOOLS: dict[str, _Tool] = {
    tool.definition.name: tool
    for tool in (
        _Tool(
            types.Tool(
                name="list_metrics",
                description=(
                    "List the shared business metric definitions: the id, name and"
                    " description of each. Call get_metric for the full definition."
                ),
                input_schema=_object({}),
                output_schema=_object({"result": {"type": "array", "items": _SUMMARY}}),
                annotations=_READ_ONLY,
            ),
            lambda: _metrics().list_metrics(),
        ),
        _Tool(
            types.Tool(
                name="get_metric",
                description=(
                    "Return one metric's complete shared definition: unit, grain, allowed"
                    " filters and the DuckDB SQL that computes it. Markers such as"
                    " /* filters:date */ show where slice predicates belong."
                ),
                input_schema=_object(
                    {
                        "id": {
                            "type": "string",
                            "description": "Metric id from list_metrics.",
                        }
                    }
                ),
                output_schema=_METRIC,
                annotations=_READ_ONLY,
            ),
            lambda id: _metrics().get_metric(id),
        ),
        _Tool(
            types.Tool(
                name="describe_table",
                description=(
                    "Return the ordered column names, DuckDB types and meanings of one"
                    f" business table. Tables: {_TABLES}."
                ),
                input_schema=_object(
                    {
                        "table": {
                            "type": "string",
                            "description": "One business table name.",
                        }
                    }
                ),
                output_schema=_object(
                    {
                        "table": {"type": "string"},
                        "columns": {"type": "array", "items": _COLUMN},
                    }
                ),
                annotations=_READ_ONLY,
            ),
            describe_table,
        ),
        _Tool(
            types.Tool(
                name="run_query",
                description=(
                    "Run one read-only DuckDB SELECT (WITH ... SELECT is allowed) over the"
                    f" business tables: {_TABLES}. Returns at most 1,000 rows with"
                    " truncated=true when more exist, and is cancelled after 10 seconds."
                    " Dates are ISO strings."
                ),
                input_schema=_object(
                    {
                        "sql": {
                            "type": "string",
                            "description": "One DuckDB SELECT statement.",
                        }
                    }
                ),
                output_schema=_object(
                    {
                        "columns": {"type": "array", "items": {"type": "string"}},
                        "rows": {"type": "array", "items": {"type": "array"}},
                        "truncated": {"type": "boolean"},
                    }
                ),
                annotations=_READ_ONLY,
            ),
            execute,
            cancellable=True,
        ),
    )
}


def _check_arguments(tool: _Tool, arguments: Any) -> dict[str, str]:
    schema = tool.definition.input_schema
    if not isinstance(arguments, dict):
        raise TypeError("Arguments must be a JSON object")
    expected = set(schema["properties"])
    if unexpected := sorted(set(arguments) - expected):
        raise ValueError(
            f"Unexpected arguments {unexpected}; expected {sorted(expected)}"
        )
    if missing := sorted(expected - set(arguments)):
        raise ValueError(f"Missing required arguments {missing}")
    for name, value in arguments.items():
        if not isinstance(value, str):
            raise TypeError(f"Argument {name!r} must be a string")
    return arguments


def _agent(ctx: Any) -> str | None:
    params = getattr(getattr(ctx, "session", None), "client_params", None)
    info = getattr(params, "client_info", None)
    return getattr(info, "name", None)


def build_server(session: Session) -> Server:
    log = CallLog(session)

    async def list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[tool.definition for tool in TOOLS.values()])

    async def call_tool(
        ctx, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        arguments = params.arguments if params.arguments is not None else {}
        started_at = datetime.now(UTC).isoformat()
        clock = time.perf_counter()
        status, error, value = "error", "cancelled by client", None
        cancel = threading.Event()
        try:
            tool = TOOLS.get(params.name)
            if tool is None:
                raise ValueError(
                    f"Unknown tool {params.name!r}; available: {', '.join(TOOLS)}"
                )
            checked = _check_arguments(tool, arguments)
            extra = {"cancel": cancel} if tool.cancellable else {}
            # On cancellation, stop waiting at once; the query sees `cancel` and stops.
            value = await anyio.to_thread.run_sync(
                lambda: tool.call(**checked, **extra), abandon_on_cancel=True
            )
            status, error = "ok", None
        except QueryTimeout as exc:
            status, error = "timeout", str(exc)
        except Exception as exc:  # noqa: BLE001 - every failure is a logged tool error
            status, error = "error", str(exc) or type(exc).__name__
        finally:
            # Also reached when the client cancels or disconnects mid-call, so the
            # runner's trace counts every call exactly once.
            if status == "error" and error == "cancelled by client":
                cancel.set()
            log.write(
                agent=_agent(ctx),
                tool=params.name,
                arguments=arguments,
                started_at=started_at,
                elapsed_ms=round((time.perf_counter() - clock) * 1000, 3),
                status=status,
                error=error,
            )
        if error is not None:
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=error)], is_error=True
            )
        structured = value if isinstance(value, dict) else {"result": value}
        return types.CallToolResult(
            content=[
                types.TextContent(
                    type="text", text=json.dumps(value, ensure_ascii=False)
                )
            ],
            structured_content=structured,
        )

    return Server(
        "groundtruth",
        version="0.1.0",
        instructions=(
            "Read-only access to the Mesquite 2025 supply chain data. Use list_metrics and"
            " get_metric for the shared KPI definitions, describe_table for columns, and"
            " run_query for one DuckDB SELECT at a time."
        ),
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


async def serve(session: Session) -> None:
    server = build_server(session)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main() -> int:
    """Validate the session and dataset, then serve on stdin/stdout until the client closes."""
    try:
        session = session_from_environment(os.environ)
        _database.require_loaded()
    except (ValueError, RuntimeError, OSError, KeyError) as error:
        print(f"groundtruth.mcp_server: {error}", file=sys.stderr)
        return 2
    anyio.run(serve, session)
    return 0
