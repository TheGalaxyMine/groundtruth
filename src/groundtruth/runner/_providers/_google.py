"""Gemini through the google-genai SDK with manual function calling."""

import json
import re

from google import genai
from google.genai import errors
from google.genai import types

from .._errors import FATAL, TRANSIENT, ProviderError
from .._limits import MAX_OUTPUT_TOKENS, PROVIDER_TIMEOUT_SECONDS
from ._base import ToolCall, ToolResult, Turn, classify, count, parse_arguments, retry_after

# httpx-family transport failures reach callers unwrapped. Match them by name
# so the runner does not import the SDK's undeclared HTTP dependency.
_TRANSPORT_NAMES = {"TransportError", "TimeoutException", "NetworkError"}
# Any other finish reason (MAX_TOKENS, SAFETY, RECITATION, ...) is reported.
_NORMAL_FINISH = {None, "STOP"}
# A function call the API could not parse; the reply is unusable but asking again often works.
_MALFORMED = "MALFORMED_FUNCTION_CALL"


def _name(value: object) -> str | None:
    """An SDK enum's wire name, or the raw value the SDK did not recognise."""
    value = getattr(value, "value", value)
    return None if value is None else str(value)


# RESOURCE_EXHAUSTED covers both the per-minute rate limit, which clears on its
# own, and spent daily, monthly or zero quotas, which no retry fixes. Both
# messages mention "quota" and "billing", so look for the quota's window.
_LONG_QUOTA = re.compile(
    r"per ?day|per_day|daily|per ?month|per_month|monthly|spend(ing)? cap"
    r'|limit: 0\b|"quotavalue": "0"'
)


def _kind(error: errors.APIError) -> str:
    """Google account problems are fatal; anything else is classified as usual."""
    status = (error.status or "").upper()
    text = " ".join([error.message or "", json.dumps(error.details, default=str)]).lower()
    if (status == "RESOURCE_EXHAUSTED" or error.code == 429) and _LONG_QUOTA.search(text):
        return FATAL
    if status == "FAILED_PRECONDITION" and "billing" in text:
        return FATAL
    return classify(error.code or 0, error.message, error.status, error.details)


def make_client(record: dict, api_key: str | None) -> genai.Client:
    # The SDK makes one attempt unless retry options are set; the runner retries.
    return genai.Client(
        api_key=api_key,
        vertexai=False,
        http_options=types.HttpOptions(timeout=int(PROVIDER_TIMEOUT_SECONDS * 1000)),
    )


def _is_transport_error(error: BaseException) -> bool:
    if isinstance(error, (TimeoutError, ConnectionError)):
        return True
    return any(
        cls.__name__ in _TRANSPORT_NAMES and cls.__module__.split(".")[0] in {"httpx", "httpx2", "httpcore", "httpcore2", "google"}
        for cls in type(error).__mro__
    )


class GoogleConversation:
    def __init__(self, client, model: str, instructions: str, question: str, tools: list[dict]):
        self._client = client
        self._model = model
        self._instructions = instructions
        self._tool = types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name=t["name"], description=t["description"], parameters_json_schema=t["input_schema"]
                )
                for t in tools
            ]
        )
        self.contents: list[types.Content] = [types.Content(role="user", parts=[types.Part(text=question)])]

    def _config(self, tools_enabled: bool) -> types.GenerateContentConfig:
        mode = types.FunctionCallingConfigMode.AUTO if tools_enabled else types.FunctionCallingConfigMode.NONE
        return types.GenerateContentConfig(
            system_instruction=self._instructions,
            tools=[self._tool],
            tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode=mode)),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )

    def request(self, tools_enabled: bool) -> Turn:
        try:
            response = self._client.models.generate_content(
                model=self._model, contents=list(self.contents), config=self._config(tools_enabled)
            )
        except errors.APIError as error:
            headers = getattr(getattr(error, "response", None), "headers", None)
            raise ProviderError(
                f"google HTTP {error.code}: {error.message or error.status}",
                _kind(error),
                retry_after(headers),
            ) from error
        except Exception as error:
            if _is_transport_error(error):
                raise ProviderError(f"google connection failed: {error}", TRANSIENT) from error
            raise

        candidate = response.candidates[0] if response.candidates else None
        if candidate is None:
            feedback = response.prompt_feedback
            blocked = _name(getattr(feedback, "block_reason", None))
            stop = f"prompt blocked: {blocked}" if blocked else "no candidates returned"
        else:
            finish = _name(candidate.finish_reason)
            stop = None if finish in _NORMAL_FINISH else finish
        malformed = stop == _MALFORMED
        content = candidate.content if candidate is not None else None
        parts = (content.parts or []) if content is not None and not malformed else []
        texts, calls = [], []
        for part in parts:
            if part.function_call is not None:
                call = part.function_call
                calls.append(ToolCall(call.id or "", call.name or "", parse_arguments(call.args)))
            elif part.text and not part.thought:
                texts.append(part.text)
        if parts:
            # Keep thought signatures so the model can continue its reasoning.
            self.contents.append(content)
        usage = response.usage_metadata
        return Turn(
            text="".join(texts),
            tool_calls=tuple(calls),
            tokens_in=(count(usage.prompt_token_count) + count(usage.tool_use_prompt_token_count)) if usage else 0,
            # Thinking tokens are billed as output.
            tokens_out=(count(usage.candidates_token_count) + count(usage.thoughts_token_count)) if usage else 0,
            model_version=response.model_version or None,
            stop=stop,
            retry=malformed,
        )

    def add_tool_results(self, results: list[ToolResult]) -> None:
        parts = [
            types.Part(
                function_response=types.FunctionResponse(
                    id=r.call.id or None,
                    name=r.call.name,
                    response={"error": r.output} if r.is_error else {"output": r.output},
                )
            )
            for r in results
        ]
        self.contents.append(types.Content(role="user", parts=parts))

    def add_user_text(self, text: str) -> None:
        last = self.contents[-1]
        if last.role != "user":
            self.contents.append(types.Content(role="user", parts=[types.Part(text=text)]))
            return
        # Keep roles alternating: the text joins the function-response turn after its
        # responses, so every call in the model turn before it, which keeps its thought
        # signature, is still answered.
        self.contents[-1] = types.Content(role="user", parts=[*(last.parts or []), types.Part(text=text)])


class GoogleProvider:
    def __init__(self, record: dict, client):
        self.model = record["model"]
        self.client = client

    def start(self, instructions: str, question: str, tools: list[dict]) -> GoogleConversation:
        return GoogleConversation(self.client, self.model, instructions, question, tools)
