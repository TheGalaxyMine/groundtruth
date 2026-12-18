"""Anthropic Messages API with client-side tool use."""

import anthropic

from .._errors import FAILED, TRANSIENT, ProviderError
from .._limits import MAX_OUTPUT_TOKENS, PROVIDER_TIMEOUT_SECONDS
from ._base import ToolCall, ToolResult, Turn, classify, count, parse_arguments, retry_after

# Every other stop_reason (max_tokens, refusal, context window exceeded, ...) is reported.
_NORMAL_STOPS = {None, "end_turn", "tool_use", "stop_sequence"}


def make_client(record: dict, api_key: str | None) -> anthropic.Anthropic:
    # Retries are the runner's job so every attempt is visible in the transcript.
    return anthropic.Anthropic(api_key=api_key, max_retries=0, timeout=PROVIDER_TIMEOUT_SECONDS)


def _block(block) -> dict | None:
    """The assistant content block to send back unchanged, including any signed thinking."""
    if block.type == "text":
        return {"type": "text", "text": block.text} if block.text else None
    if block.type == "tool_use":
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
    if block.type == "thinking":
        return {"type": "thinking", "thinking": block.thinking, "signature": block.signature}
    if block.type == "redacted_thinking":
        return {"type": "redacted_thinking", "data": block.data}
    return block.model_dump(mode="json", exclude_none=True)


class AnthropicConversation:
    def __init__(self, client, model: str, instructions: str, question: str, tools: list[dict]):
        self._client = client
        self._model = model
        self._system = instructions
        self._tools = [
            {"name": t["name"], "description": t["description"], "input_schema": t["input_schema"]}
            for t in tools
        ]
        self.messages: list[dict] = [{"role": "user", "content": question}]

    def request(self, tools_enabled: bool) -> Turn:
        options = {}
        if not tools_enabled:
            # The history holds tool_use blocks, so tools stay declared but unusable.
            options["tool_choice"] = {"type": "none"}
        try:
            response = self._client.messages.create(
                model=self._model,
                max_tokens=MAX_OUTPUT_TOKENS,
                system=self._system,
                messages=self.messages,
                tools=self._tools,
                **options,
            )
        except anthropic.APIConnectionError as error:
            raise ProviderError(f"anthropic connection failed: {error}", TRANSIENT) from error
        except anthropic.APIStatusError as error:
            raise ProviderError(
                f"anthropic HTTP {error.status_code}: {error.message}",
                classify(error.status_code, error.message, error.body),
                retry_after(error.response.headers),
            ) from error
        except anthropic.APIResponseValidationError as error:
            raise ProviderError(f"anthropic returned an invalid response: {error}", FAILED) from error

        texts, calls, blocks = [], [], []
        for block in response.content:
            if block.type == "text" and block.text:
                texts.append(block.text)
            elif block.type == "tool_use":
                calls.append(ToolCall(block.id, block.name, parse_arguments(block.input)))
            if (kept := _block(block)) is not None:
                blocks.append(kept)
        if blocks:
            self.messages.append({"role": "assistant", "content": blocks})
        usage = response.usage
        return Turn(
            text="\n".join(texts),
            tool_calls=tuple(calls),
            # Cache reads and writes are input at the standard rate for comparable costs.
            tokens_in=count(usage.input_tokens)
            + count(getattr(usage, "cache_creation_input_tokens", 0))
            + count(getattr(usage, "cache_read_input_tokens", 0)),
            tokens_out=count(usage.output_tokens),
            model_version=response.model or None,
            stop=None if response.stop_reason in _NORMAL_STOPS else str(response.stop_reason),
        )

    def add_tool_results(self, results: list[ToolResult]) -> None:
        self.messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": r.call.id, "content": r.output, "is_error": r.is_error}
                    for r in results
                ],
            }
        )

    def add_user_text(self, text: str) -> None:
        last = self.messages[-1]
        if last["role"] != "user":
            self.messages.append({"role": "user", "content": text})
            return
        # Roles must alternate; text may follow tool_result blocks in the same user turn.
        content = last["content"]
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
        self.messages[-1] = {"role": "user", "content": [*blocks, {"type": "text", "text": text}]}


class AnthropicProvider:
    def __init__(self, record: dict, client):
        self.model = record["model"]
        self.client = client

    def start(self, instructions: str, question: str, tools: list[dict]) -> AnthropicConversation:
        return AnthropicConversation(self.client, self.model, instructions, question, tools)
