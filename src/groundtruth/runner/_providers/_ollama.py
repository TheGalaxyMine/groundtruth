"""A local Ollama model through its HTTP chat API. No API key is used.

Token counts come from Ollama's `prompt_eval_count` and `eval_count`.
`prompt_eval_count` leaves out prompt tokens served from Ollama's cache of an
earlier request's prefix, so later turns can report fewer input tokens than
the conversation holds. Local inference costs nothing, so only token
comparisons, not cost, are affected.
"""

import json
import re
import urllib.error
import urllib.request

from .._config import DEFAULT_OLLAMA_URL
from .._errors import FAILED, TRANSIENT, ModelUnavailableError, ProviderError
from .._limits import (
    MAX_OUTPUT_TOKENS,
    OLLAMA_CONTEXT_TOKENS,
    OLLAMA_PREFLIGHT_TIMEOUT_SECONDS,
    PROVIDER_TIMEOUT_SECONDS,
)
from ._base import ToolCall, ToolResult, Turn, classify, count, error_text, parse_arguments, retry_after

# Older Ollama builds leave a thinking model's reasoning inline in the content.
_THINK = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


class OllamaClient:
    """POST {base_url}/api/chat with the standard library; `urlopen` is swappable for tests."""

    def __init__(self, base_url: str | None, *, timeout: float = PROVIDER_TIMEOUT_SECONDS, urlopen=None):
        self.base_url = (base_url or DEFAULT_OLLAMA_URL).rstrip("/")
        self.url = self.base_url + "/api/chat"
        self.timeout = timeout
        self._urlopen = urlopen or urllib.request.urlopen

    def tags(self) -> list[dict]:
        """The locally available models from GET /api/tags; fail fast if Ollama is down."""
        request = urllib.request.Request(
            self.base_url + "/api/tags", headers={"Accept": "application/json"}, method="GET"
        )
        try:
            with self._urlopen(request, timeout=OLLAMA_PREFLIGHT_TIMEOUT_SECONDS) as response:
                payload = response.read()
        except urllib.error.HTTPError as error:
            raise ModelUnavailableError(
                f"Ollama at {self.base_url} answered HTTP {error.code} when listing models"
            ) from error
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            reason = getattr(error, "reason", None) or error
            raise ModelUnavailableError(
                f"Ollama is not reachable at {self.base_url} ({reason}). Start it with `ollama serve`."
            ) from error
        try:
            models = json.loads(payload).get("models")
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError) as error:
            raise ModelUnavailableError(f"Ollama at {self.base_url} sent an unreadable model list") from error
        if not isinstance(models, list):
            raise ModelUnavailableError(f"Ollama at {self.base_url} sent an unreadable model list")
        return [entry for entry in models if isinstance(entry, dict)]

    def chat(self, body: dict) -> dict:
        request = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with self._urlopen(request, timeout=self.timeout) as response:
                payload = response.read()
        except urllib.error.HTTPError as error:
            try:
                detail = json.loads(error.read() or b"{}").get("error") or error.reason
            except (ValueError, AttributeError, OSError):
                detail = error.reason
            raise ProviderError(
                f"ollama HTTP {error.code}: {detail}", classify(error.code, detail), retry_after(error.headers)
            ) from error
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            reason = getattr(error, "reason", None) or error
            raise ProviderError(f"ollama connection to {self.url} failed: {reason}", TRANSIENT) from error
        try:
            data = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ProviderError("ollama returned invalid JSON", FAILED) from error
        if not isinstance(data, dict):
            raise ProviderError("ollama returned an unexpected response", FAILED)
        if data.get("error"):
            raise ProviderError(f"ollama error: {data['error']}", FAILED)
        return data


def make_client(record: dict, api_key: str | None) -> OllamaClient:
    return OllamaClient(record.get("base_url"))


class OllamaConversation:
    def __init__(
        self,
        client: OllamaClient,
        model: str,
        instructions: str,
        question: str,
        tools: list[dict],
        version: str | None = None,
    ):
        self._client = client
        self._model = model
        self._version = version
        self._tools = [
            {
                "type": "function",
                "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]},
            }
            for t in tools
        ]
        self.messages: list[dict] = [
            {"role": "system", "content": instructions},
            {"role": "user", "content": question},
        ]

    def request(self, tools_enabled: bool) -> Turn:
        body = {
            "model": self._model,
            "messages": self.messages,
            "stream": False,
            "options": {"num_predict": MAX_OUTPUT_TOKENS, "num_ctx": OLLAMA_CONTEXT_TOKENS},
        }
        if tools_enabled:
            body["tools"] = self._tools  # Ollama has no tool_choice; omitting tools disables them
        data = self._client.chat(body)
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        text = _THINK.sub("", message.get("content") or "")
        raw_calls = message.get("tool_calls") or []
        calls = []
        for index, raw in enumerate(raw_calls):
            function = raw.get("function") or {}
            calls.append(
                ToolCall(str(raw.get("id") or ""), str(function.get("name") or ""), parse_arguments(function.get("arguments")))
            )
        assistant = {"role": "assistant", "content": text}  # thinking stays out of the history
        if raw_calls:
            assistant["tool_calls"] = raw_calls
        self.messages.append(assistant)
        done = data.get("done_reason")
        return Turn(
            text=text,
            tool_calls=tuple(calls),
            tokens_in=count(data.get("prompt_eval_count")),  # excludes cached prefix tokens
            tokens_out=count(data.get("eval_count")),
            # The tag alone is not a version; the preflight's digest pins the weights.
            model_version=self._version or data.get("model") or None,
            stop=None if done in (None, "", "stop") else str(done),  # "length" when num_predict ran out
        )

    def add_tool_results(self, results: list[ToolResult]) -> None:
        for r in results:
            message = {"role": "tool", "tool_name": r.call.name}
            if r.call.id:
                message["tool_call_id"] = r.call.id
            message["content"] = error_text(r.output) if r.is_error else r.output
            self.messages.append(message)

    def add_user_text(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})


class OllamaProvider:
    def __init__(self, record: dict, client: OllamaClient):
        self.model = record["model"]
        self.client = client
        self.version: str | None = None

    def preflight(self) -> None:
        """Before a run: require the configured tag locally and record its digest."""
        wanted = {self.model} if ":" in self.model else {self.model, f"{self.model}:latest"}
        models = self.client.tags()
        for entry in models:
            if wanted & {entry.get("name"), entry.get("model")}:
                digest = entry.get("digest")
                if isinstance(digest, str) and digest:
                    self.version = f"{self.model}@{digest if ':' in digest else 'sha256:' + digest}"
                return
        available = ", ".join(sorted({str(e.get("name") or e.get("model")) for e in models})) or "none"
        raise ModelUnavailableError(
            f"Ollama at {self.client.base_url} has no model {self.model!r}."
            f" Pull it with `ollama pull {self.model}`. Available: {available}"
        )

    def start(self, instructions: str, question: str, tools: list[dict]) -> OllamaConversation:
        return OllamaConversation(self.client, self.model, instructions, question, tools, self.version)
