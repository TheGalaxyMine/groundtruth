"""Ask one model one question, running its tool calls through one MCP session."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import anyio

from ._errors import TRANSIENT, ProviderError
from ._limits import MAX_TOOL_CALLS, PROVIDER_ATTEMPTS, backoff
from ._mcp import ToolServer, call_with_retries
from ._providers import ToolResult, Turn

LIMIT_MESSAGE = (
    f"Not run: the limit of {MAX_TOOL_CALLS} tool calls for this question is reached."
    " Give your final answer now."
)
# Sent once when the tools-disabled final request still brings no text, as some
# models answer with a function call despite tools being disabled.
FINAL_REMINDER = "You have used your tool budget. Do not call any tools. Reply now with only the final JSON object."


@dataclass
class Outcome:
    final_text: str
    tokens_in: int
    tokens_out: int
    seconds: float
    versions: list[str] = field(default_factory=list)


async def _request(conversation, tools_enabled: bool, steps: list[dict], sleep, redact) -> Turn:
    """One model turn, retrying transient failures; each failed attempt becomes an error step."""
    for attempt in range(1, PROVIDER_ATTEMPTS + 1):
        try:
            return await anyio.to_thread.run_sync(conversation.request, tools_enabled, abandon_on_cancel=True)
        except ProviderError as error:
            steps.append(
                {"type": "error", "message": f"{redact(str(error))} (attempt {attempt} of {PROVIDER_ATTEMPTS})"}
            )
            if error.kind != TRANSIENT or attempt == PROVIDER_ATTEMPTS:
                raise
            await sleep(backoff(attempt, error.retry_after))
    raise AssertionError("unreachable")


async def converse(
    conversation,
    server: ToolServer,
    steps: list[dict],
    *,
    sleep: Callable[[float], Awaitable[None]],
    clock: Callable[[], float],
    redact: Callable[[str], str],
) -> Outcome:
    """Loop until the model answers without tools, or the tool budget forces a final turn."""
    tokens_in = tokens_out = requested = 0
    versions: list[str] = []
    tools_enabled = True
    retried = reminded = False
    started = clock()
    while True:
        turn = await _request(conversation, tools_enabled, steps, sleep, redact)
        tokens_in += turn.tokens_in
        tokens_out += turn.tokens_out
        if turn.model_version and turn.model_version not in versions:
            versions.append(turn.model_version)
        if turn.text.strip():
            steps.append({"type": "assistant", "text": turn.text})
        if turn.retry and not retried:
            # The adapter kept the unusable reply out of the history; ask the same again once.
            steps.append({"type": "error", "message": f"model stopped: {turn.stop} (retrying once)"})
            retried = True
            continue
        retried = False
        if turn.stop:
            # Truncation, refusal, safety and similar stops; the reply still counts as an answer.
            steps.append({"type": "error", "message": f"model stopped: {turn.stop}"})
        if not turn.tool_calls or not tools_enabled:
            if turn.tool_calls:
                steps.append(
                    {"type": "error", "message": f"Ignored {len(turn.tool_calls)} tool call(s) requested with tools disabled"}
                )
            if not tools_enabled and not turn.text.strip() and not reminded:
                # Answer the ignored calls so the history stays valid, then ask once in plain words.
                if turn.tool_calls:
                    conversation.add_tool_results([ToolResult(call, LIMIT_MESSAGE, True) for call in turn.tool_calls])
                conversation.add_user_text(FINAL_REMINDER)
                steps.append({"type": "error", "message": "final reply missing; asked once more"})
                reminded = True
                continue
            return Outcome(turn.text, tokens_in, tokens_out, clock() - started, versions)

        results, skipped = [], 0
        for call in turn.tool_calls:
            if requested >= MAX_TOOL_CALLS:
                skipped += 1
                results.append(ToolResult(call, LIMIT_MESSAGE, True))
                continue
            requested += 1
            if call.arguments is None:
                # Never forward malformed input; the server only accepts a JSON object.
                message = f"Arguments for {call.name!r} were not a JSON object, so the call was not run."
                steps.append({"type": "error", "message": message})
                results.append(ToolResult(call, message, True))
                continue
            output, is_error = await call_with_retries(server, call.name, call.arguments, steps, sleep)
            results.append(ToolResult(call, output, is_error))
        if skipped:
            steps.append(
                {
                    "type": "error",
                    "message": f"Tool limit reached: {skipped} requested tool call(s) beyond the"
                    f" {MAX_TOOL_CALLS}-call budget were not run",
                }
            )
        conversation.add_tool_results(results)
        if requested >= MAX_TOOL_CALLS:
            tools_enabled = False
