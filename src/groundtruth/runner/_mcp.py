"""One stdio MCP server per question and model, reached through the official client."""

import sys
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Protocol

import anyio
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from ._errors import ToolServerError
from ._limits import (
    BUSY_RETRIES,
    BUSY_RETRY_SECONDS,
    SERVER_START_TIMEOUT_SECONDS,
    TOOL_CALL_TIMEOUT_SECONDS,
    TRANSCRIPT_OUTPUT_CHARS,
)

CLIENT_NAME = "groundtruth-runner"
CLIENT_VERSION = "0.1.0"
TOOL_NAMES = ("list_metrics", "get_metric", "describe_table", "run_query")
SESSION_VARIABLES = ("GROUNDTRUTH_RUN_ID", "GROUNDTRUTH_QUESTION_ID", "GROUNDTRUTH_MODEL_ID")
# QueryBusy's message from groundtruth.mcp_server; the only error worth retrying.
BUSY_PREFIX = "Server busy"

# The server needs none of these. Strip configured key names plus anything
# that looks like a provider setting or a secret.
_PROVIDER_PREFIXES = ("ANTHROPIC_", "OPENAI_", "AZURE_OPENAI_", "GEMINI_", "GOOGLE_", "VERTEXAI_", "AWS_")
_SECRET_MARKERS = ("API_KEY", "APIKEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "AUTH")


class ToolServer(Protocol):
    async def list_tools(self) -> list[dict]: ...

    async def call_tool(self, name: str, arguments: dict) -> tuple[str, bool]: ...


def is_credential(name: str, configured: frozenset[str]) -> bool:
    upper = name.upper()
    return (
        name in configured
        or upper.startswith(_PROVIDER_PREFIXES)
        or any(marker in upper for marker in _SECRET_MARKERS)
    )


def server_environment(
    environ: Mapping[str, str], run_id: str, question_id: str, model_id: str, configured: frozenset[str]
) -> dict[str, str]:
    """Inherit the runner's environment minus credentials, then set the session IDs."""
    env = {
        name: value
        for name, value in environ.items()
        if name not in SESSION_VARIABLES and not is_credential(name, configured)
    }
    env.update(zip(SESSION_VARIABLES, (run_id, question_id, model_id), strict=True))
    return env


def server_parameters(env: dict[str, str]) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "groundtruth.mcp_server"],
        cwd=str(Path.cwd()),
        env=env,
    )


def leaf(error: BaseException) -> BaseException:
    """The only exception inside nested single-member groups, else the error itself."""
    while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    return error


class StdioToolServer:
    def __init__(self, session: ClientSession):
        self._session = session

    async def list_tools(self) -> list[dict]:
        tools: list[types.Tool] = []
        params = None
        while True:
            result = await self._session.list_tools(params=params)
            tools.extend(result.tools)
            cursor = getattr(result, "next_cursor", None)
            if not cursor:
                break
            params = types.PaginatedRequestParams(cursor=cursor)
        return [
            {"name": tool.name, "description": tool.description or "", "input_schema": tool.input_schema}
            for tool in tools
        ]

    async def call_tool(self, name: str, arguments: dict) -> tuple[str, bool]:
        try:
            result = await self._session.call_tool(
                name, arguments, read_timeout_seconds=TOOL_CALL_TIMEOUT_SECONDS
            )
        except Exception as error:  # noqa: BLE001 - a broken session fails this pair only
            raise ToolServerError(f"MCP call to {name} failed: {error}") from error
        text = "\n".join(
            block.text for block in result.content if getattr(block, "type", None) == "text"
        )
        return text, bool(result.is_error)


@asynccontextmanager
async def open_stdio_session(
    run_id: str, question_id: str, model_id: str, env: dict[str, str]
) -> AsyncIterator[ToolServer]:
    """Start `python -m groundtruth.mcp_server` for one question and model.

    The IDs are already in `env`; fakes use the explicit arguments.
    """
    with tempfile.TemporaryFile("w+", encoding="utf-8") as errlog:
        try:
            async with (
                stdio_client(server_parameters(env), errlog=errlog) as (read, write),
                ClientSession(
                    read,
                    write,
                    client_info=types.Implementation(name=CLIENT_NAME, version=CLIENT_VERSION),
                ) as session,
            ):
                try:
                    with anyio.fail_after(SERVER_START_TIMEOUT_SECONDS):
                        await session.initialize()
                except Exception as error:
                    errlog.flush()
                    errlog.seek(0)
                    reason = errlog.read().strip()[-2000:] or str(error) or type(error).__name__
                    raise ToolServerError(f"MCP server failed to start: {reason}", fatal=True) from error
                yield StdioToolServer(session)
        except BaseExceptionGroup as group:
            # The client runs inside a task group; surface a lone error unwrapped.
            error = leaf(group)
            if error is group:
                raise
            raise error  # keeps the error's own __cause__


def tool_step(name: str, arguments: dict, output: str, is_error: bool) -> dict:
    return {
        "type": "tool_call",
        "tool": name,
        "input": arguments,
        "status": "error" if is_error else "ok",
        "output": output[:TRANSCRIPT_OUTPUT_CHARS],
        "truncated": len(output) > TRANSCRIPT_OUTPUT_CHARS,
    }


async def call_with_retries(
    server: ToolServer,
    name: str,
    arguments: dict,
    steps: list[dict],
    sleep: Callable[[float], Awaitable[None]],
) -> tuple[str, bool]:
    """Call one tool, retrying a busy run_query; every attempt is a step and a trace line."""
    for attempt in range(BUSY_RETRIES + 1):
        output, is_error = await server.call_tool(name, arguments)
        steps.append(tool_step(name, arguments, output, is_error))
        busy = name == "run_query" and is_error and output.startswith(BUSY_PREFIX)
        if not busy or attempt == BUSY_RETRIES:
            return output, is_error
        await sleep(BUSY_RETRY_SECONDS)
    raise AssertionError("unreachable")
