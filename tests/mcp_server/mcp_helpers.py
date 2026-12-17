"""Start the stdio server and decode its results with the official SDK client."""

import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[2]
CLIENT_NAME = "groundtruth-tests"
SESSION_VARIABLES = (
    "GROUNDTRUTH_RUN_ID",
    "GROUNDTRUTH_QUESTION_ID",
    "GROUNDTRUTH_MODEL_ID",
)


def server_environment(**session):
    """Run the source tree without inheriting session identifiers."""
    env = {
        key: value for key, value in os.environ.items() if key not in SESSION_VARIABLES
    }
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(session)
    return env


@asynccontextmanager
async def mcp_session(cwd, **session):
    """Start `python -m groundtruth.mcp_server` and connect a real SDK client."""
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "groundtruth.mcp_server"],
        cwd=str(cwd),
        env=server_environment(**session),
    )
    stray = []

    async def on_message(message):
        if isinstance(message, Exception):
            stray.append(message)

    async with (
        stdio_client(parameters) as (read, write),
        ClientSession(
            read,
            write,
            message_handler=on_message,
            client_info=types.Implementation(name=CLIENT_NAME, version="1"),
        ) as client,
    ):
        await client.initialize()
        yield client
    # Anything on stdout that is not protocol JSON reaches the handler.
    assert stray == []


def payload(result):
    """Decode a successful tool result and check text and structure agree."""
    assert not result.is_error, result.content
    [content] = result.content
    value = json.loads(content.text)
    structured = result.structured_content
    assert structured == (value if isinstance(value, dict) else {"result": value})
    return value


def error_text(result):
    assert result.is_error
    [content] = result.content
    assert content.text
    return content.text


def read_log(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines()]
