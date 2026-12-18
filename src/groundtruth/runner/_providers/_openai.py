"""OpenAI Responses API with client-side function calling.

Responses rather than Chat Completions: it is OpenAI's recommended API for
reasoning models such as gpt-5.4-mini, and it lets the reasoning from one tool
turn carry into the next as encrypted items. `store=False` keeps no state on
OpenAI's side, so each request carries the whole conversation like the other
providers, and the encrypted reasoning never appears in a transcript.
"""

import openai

from .._errors import FAILED, TRANSIENT, ProviderError
from .._limits import MAX_OUTPUT_TOKENS, PROVIDER_TIMEOUT_SECONDS
from ._base import ToolCall, ToolResult, Turn, classify, count, error_text, parse_arguments, retry_after


def make_client(record: dict, api_key: str | None) -> openai.OpenAI:
    return openai.OpenAI(api_key=api_key, max_retries=0, timeout=PROVIDER_TIMEOUT_SECONDS)


class OpenAIConversation:
    def __init__(self, client, model: str, instructions: str, question: str, tools: list[dict]):
        self._client = client
        self._model = model
        self._instructions = instructions
        self._tools = [
            {
                "type": "function",
                "name": t["name"],
                "description": t["description"],
                "parameters": t["input_schema"],
                "strict": False,
            }
            for t in tools
        ]
        self.items: list[dict] = [{"role": "user", "content": question}]

    def request(self, tools_enabled: bool) -> Turn:
        try:
            response = self._client.responses.create(
                model=self._model,
                instructions=self._instructions,
                input=self.items,
                tools=self._tools,
                tool_choice="auto" if tools_enabled else "none",
                store=False,
                include=["reasoning.encrypted_content"],
                max_output_tokens=MAX_OUTPUT_TOKENS,
            )
        except openai.APIConnectionError as error:
            raise ProviderError(f"openai connection failed: {error}", TRANSIENT) from error
        except openai.APIStatusError as error:
            raise ProviderError(
                f"openai HTTP {error.status_code}: {error.message}",
                classify(error.status_code, error.message, error.body, error.code, error.type),
                retry_after(error.response.headers),
            ) from error
        except openai.APIResponseValidationError as error:
            raise ProviderError(f"openai returned an invalid response: {error}", FAILED) from error
        if response.status == "failed":
            raise ProviderError(f"openai response failed: {response.error}", TRANSIENT)

        texts, calls = [], []
        refused = False
        for item in response.output:
            # Send every output item back, reasoning included, in the next request.
            self.items.append(item.model_dump(mode="json", by_alias=True, exclude_unset=True, exclude_none=True))
            if item.type == "message":
                for part in item.content:
                    if part.type == "output_text" and part.text:
                        texts.append(part.text)
                    elif part.type == "refusal":
                        refused = True
                        if part.refusal:
                            texts.append(part.refusal)
            elif item.type == "function_call":
                calls.append(ToolCall(item.call_id, item.name, parse_arguments(item.arguments)))
        usage = response.usage
        reasons = ["refusal"] if refused else []
        if response.status == "incomplete":
            details = response.incomplete_details
            reasons.append(f"incomplete: {getattr(details, 'reason', None) or 'unknown reason'}")
        elif response.status not in (None, "completed"):
            reasons.append(str(response.status))
        stop = "; ".join(reasons) or None
        return Turn(
            text="\n".join(texts),
            tool_calls=tuple(calls),
            tokens_in=count(usage.input_tokens) if usage else 0,
            tokens_out=count(usage.output_tokens) if usage else 0,  # includes reasoning tokens
            model_version=response.model or None,
            stop=stop,
        )

    def add_tool_results(self, results: list[ToolResult]) -> None:
        for r in results:
            self.items.append(
                {
                    "type": "function_call_output",
                    "call_id": r.call.id,
                    "output": error_text(r.output) if r.is_error else r.output,
                }
            )

    def add_user_text(self, text: str) -> None:
        self.items.append({"role": "user", "content": text})


class OpenAIProvider:
    def __init__(self, record: dict, client):
        self.model = record["model"]
        self.client = client

    def start(self, instructions: str, question: str, tools: list[dict]) -> OpenAIConversation:
        return OpenAIConversation(self.client, self.model, instructions, question, tools)
