"""Offline stand-ins for the runner tests.

Scripted model servers sit behind the real Anthropic, OpenAI and Google SDK
clients through an HTTP mock transport, and behind the Ollama client through a
fake `urlopen`, so every test sees the exact request bodies a model would
receive. A fake MCP session writes the server trace the way the real server
does, which gives each test a controlled `tool_calls.jsonl`.
"""

import io
import json
import threading
import urllib.error
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import anthropic
import httpx2
import openai
from google import genai
from google.genai import types as genai_types

from groundtruth.runner._providers import OllamaClient
from groundtruth.runner._run import Deps, execute

HIDDEN = "HIDDEN-REASONING-SENTINEL"
OLLAMA_DIGEST = "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41"
BUSY = "Server busy: an earlier query is still stopping; retry shortly"
REJECTED = "Only one read-only SELECT statement is allowed"
VERSIONS = {
    "anthropic": "claude-sonnet-5-5-20261201",
    "openai": "gpt-5.4-mini-2026-03-17",
    "google": "gemini-3.5-flash-lite-001",
    "ollama": "qwen3:8b",
}


# --------------------------------------------------------------------------
# Scripted model behaviour, shared by every provider


@dataclass
class Tools:
    """A turn that requests tool calls. String arguments are sent raw."""

    calls: list
    text: str = ""


@dataclass
class Final:
    text: str
    stop: str | None = None  # an abnormal stop reason in the provider's own words
    refusal: bool = False  # OpenAI: send the text as a refusal content part


@dataclass
class Fail:
    status: int
    message: str = "simulated provider failure"
    retry_after: str | None = None
    code: str | None = None  # OpenAI error code
    error_type: str | None = None  # Anthropic or OpenAI error type
    reason: str | None = None  # Google ErrorInfo reason
    status_name: str | None = None  # Google status, derived from the HTTP status if omitted
    details: list | None = None  # Google error details, such as a QuotaFailure


def reply(answer: str, explanation: str) -> str:
    body = json.dumps({"final_answer": answer, "explanation": explanation})
    return f"Here is the result.\n```json\n{body}\n```"


def sql_for(question: str, tag: str) -> str:
    marker = "".join(ch for ch in question[:24] if ch.isalnum() or ch == " ")
    return f"SELECT '{marker}' AS {tag}_marker"


TABLE_ANSWER = json.dumps({"columns": ["warehouse_id", "units"], "rows": [["W01", 1200]]})
DECLINE = "I cannot answer this: the data has no carrier names."


def final_for(question: str) -> str:
    if "carrier" in question:
        return reply(DECLINE, "No table records carriers, so this cannot be computed.")
    if "table" in question:
        return reply(TABLE_ANSWER, "Grouped shipped units by warehouse.")
    return reply("9.68%", "P009 ended 3 of 31 March days at W01 with zero stock.")


def standard_plan(tag: str):
    """List the catalog, run one query, then answer."""

    def plan(question, turn, tools_enabled):
        if not tools_enabled:
            return Final(reply("forced", "tools were disabled"))
        if turn == 0:
            return Tools([("list_metrics", {})], text="Checking the shared metrics.")
        if turn == 1:
            return Tools([("run_query", {"sql": sql_for(question, tag)})])
        return Final(final_for(question))

    return plan


class Clock:
    """A monotonic clock the fakes advance instead of sleeping."""

    def __init__(self):
        self.now = 1000.0
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            return self.now

    def advance(self, seconds):
        with self._lock:
            self.now += seconds


# --------------------------------------------------------------------------
# Model servers


class ModelServer:
    REQUEST_SECONDS = 1.25

    def __init__(self, plan, clock=None, version=None):
        self.plan = plan
        self.clock = clock
        self.version = version or VERSIONS[self.provider]
        self.requests = []
        self.headers = []
        self._lock = threading.Lock()

    @staticmethod
    def usage(turn):
        return 1000 + 100 * turn, 50 + 10 * turn

    def act(self, body, headers, question, turn, tools_enabled):
        with self._lock:
            self.requests.append(body)
            self.headers.append(headers)
        if self.clock is not None:
            self.clock.advance(self.REQUEST_SECONDS)
        return self.plan(question, turn, tools_enabled)

    def http(self, request):
        """Entry point for httpx2.MockTransport."""
        body = json.loads(request.content)
        return self.respond(body, dict(request.headers))


def _error(status, payload, retry_after=None):
    headers = {"retry-after": retry_after} if retry_after else {}
    return httpx2.Response(status, json=payload, headers=headers)


class AnthropicServer(ModelServer):
    provider = "anthropic"

    def respond(self, body, headers):
        messages = body["messages"]
        turn = sum(message["role"] == "assistant" for message in messages)
        enabled = body.get("tool_choice", {}).get("type") != "none"
        action = self.act(body, headers, messages[0]["content"], turn, enabled)
        if isinstance(action, Fail):
            return _error(
                action.status,
                {"type": "error", "error": {"type": action.error_type or "api_error", "message": action.message}},
                action.retry_after,
            )
        content = [{"type": "thinking", "thinking": HIDDEN, "signature": "sig"}]
        if action.text:
            content.append({"type": "text", "text": action.text})
        stop = getattr(action, "stop", None) or "end_turn"
        if isinstance(action, Tools):
            stop = "tool_use"
            for index, (name, arguments) in enumerate(action.calls):
                content.append(
                    {"type": "tool_use", "id": f"toolu_{turn}_{index}", "name": name, "input": arguments}
                )
        tokens_in, tokens_out = self.usage(turn)
        return httpx2.Response(
            200,
            json={
                "id": f"msg_{turn}",
                "type": "message",
                "role": "assistant",
                "model": self.version,
                "content": content,
                "stop_reason": stop,
                "stop_sequence": None,
                "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out},
            },
        )


class OpenAIServer(ModelServer):
    provider = "openai"

    def respond(self, body, headers):
        items = body["input"]
        turn = sum(item.get("type") == "reasoning" for item in items)
        enabled = body.get("tool_choice") != "none"
        action = self.act(body, headers, items[0]["content"], turn, enabled)
        if isinstance(action, Fail):
            return _error(
                action.status,
                {"error": {"message": action.message, "type": action.error_type or "server_error", "code": action.code}},
                action.retry_after,
            )
        output = [{"type": "reasoning", "id": f"rs_{turn}", "summary": [], "encrypted_content": HIDDEN}]
        if action.text:
            output.append(
                {
                    "type": "message",
                    "id": f"msg_{turn}",
                    "role": "assistant",
                    "status": "completed",
                    "content": [
                        {"type": "refusal", "refusal": action.text}
                        if getattr(action, "refusal", False)
                        else {"type": "output_text", "text": action.text, "annotations": []}
                    ],
                }
            )
        if isinstance(action, Tools):
            for index, (name, arguments) in enumerate(action.calls):
                raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
                output.append(
                    {
                        "type": "function_call",
                        "id": f"fc_{turn}_{index}",
                        "call_id": f"call_{turn}_{index}",
                        "name": name,
                        "arguments": raw,
                        "status": "completed",
                    }
                )
        tokens_in, tokens_out = self.usage(turn)
        stop = getattr(action, "stop", None)
        return httpx2.Response(
            200,
            json={
                "id": f"resp_{turn}",
                "object": "response",
                "created_at": 0,
                "status": "incomplete" if stop else "completed",
                "incomplete_details": {"reason": stop} if stop else None,
                "model": self.version,
                "output": output,
                "usage": {
                    "input_tokens": tokens_in,
                    "output_tokens": tokens_out,
                    "total_tokens": tokens_in + tokens_out,
                },
                "parallel_tool_calls": True,
                "tool_choice": body.get("tool_choice", "auto"),
                "tools": [],
            },
        )


GOOGLE_STATUS = {400: "INVALID_ARGUMENT", 403: "PERMISSION_DENIED", 404: "NOT_FOUND", 429: "RESOURCE_EXHAUSTED"}


def quota_failure(quota_id, metric="generativelanguage.googleapis.com/generate_content_free_tier_requests", value="15"):
    """A Gemini QuotaFailure detail as the API sends it."""
    return {
        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
        "violations": [{"quotaMetric": metric, "quotaId": quota_id, "quotaValue": value}],
    }


class GoogleServer(ModelServer):
    provider = "google"

    def respond(self, body, headers):
        contents = body["contents"]
        turn = sum(content.get("role") == "model" for content in contents)
        mode = body.get("toolConfig", {}).get("functionCallingConfig", {}).get("mode")
        action = self.act(body, headers, contents[0]["parts"][0]["text"], turn, mode != "NONE")
        if isinstance(action, Fail):
            return _error(
                action.status,
                {
                    "error": {
                        "code": action.status,
                        "message": action.message,
                        "status": action.status_name or GOOGLE_STATUS.get(action.status, "UNAVAILABLE"),
                        "details": (action.details or [])
                        + (
                            [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": action.reason, "domain": "googleapis.com"}]
                            if action.reason
                            else []
                        ),
                    }
                },
                action.retry_after,
            )
        stop = getattr(action, "stop", None)
        if stop and stop.startswith("blocked:"):
            # The prompt itself was blocked: no candidates at all.
            return httpx2.Response(
                200,
                json={"promptFeedback": {"blockReason": stop.split(":", 1)[1]}, "modelVersion": self.version},
            )
        parts = [{"text": HIDDEN, "thought": True}]
        if stop == "MALFORMED_FUNCTION_CALL":
            parts = []  # the API returns no usable content
        if action.text:
            parts.append({"text": action.text})
        if isinstance(action, Tools):
            for index, (name, arguments) in enumerate(action.calls):
                parts.append(
                    {
                        "functionCall": {"id": f"fc_{turn}_{index}", "name": name, "args": arguments},
                        "thoughtSignature": "c2lnbmF0dXJl",
                    }
                )
        tokens_in, tokens_out = self.usage(turn)
        return httpx2.Response(
            200,
            json={
                "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": stop or "STOP"}],
                "usageMetadata": {
                    "promptTokenCount": tokens_in,
                    "candidatesTokenCount": tokens_out - 5,
                    "thoughtsTokenCount": 5,
                    "totalTokenCount": tokens_in + tokens_out,
                },
                "modelVersion": self.version,
                "responseId": f"r{turn}",
            },
        )


class _HTTPResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class OllamaServer(ModelServer):
    provider = "ollama"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.urls = []
        self.tags = [{"name": "qwen3:8b", "model": "qwen3:8b", "digest": OLLAMA_DIGEST}]
        self.tags_error = None

    def urlopen(self, request, timeout=None):
        """Stand-in for urllib.request.urlopen."""
        self.urls.append(request.full_url)
        if request.full_url.endswith("/api/tags"):
            if self.tags_error is not None:
                raise self.tags_error
            return _HTTPResponse(json.dumps({"models": self.tags}).encode())
        body = json.loads(request.data)
        messages = body["messages"]
        turn = sum(message["role"] == "assistant" for message in messages)
        action = self.act(
            body, dict(request.header_items()), messages[1]["content"], turn, "tools" in body
        )
        if isinstance(action, Fail):
            headers = {"Retry-After": action.retry_after} if action.retry_after else {}
            raise urllib.error.HTTPError(
                request.full_url,
                action.status,
                action.message,
                headers,
                io.BytesIO(json.dumps({"error": action.message}).encode()),
            )
        message = {"role": "assistant", "content": f"<think>{HIDDEN}</think>{action.text}", "thinking": HIDDEN}
        if isinstance(action, Tools):
            message["tool_calls"] = [
                {"function": {"index": index, "name": name, "arguments": arguments}}
                for index, (name, arguments) in enumerate(action.calls)
            ]
        tokens_in, tokens_out = self.usage(turn)
        payload = {
            "model": self.version,
            "created_at": "2026-12-17T00:00:00Z",
            "message": message,
            "done": True,
            "done_reason": getattr(action, "stop", None) or "stop",
            "prompt_eval_count": tokens_in,
            "eval_count": tokens_out,
        }
        return _HTTPResponse(json.dumps(payload).encode())


def mock_http(server):
    return httpx2.Client(transport=httpx2.MockTransport(server.http))


def client_factories(servers, keys_seen):
    """Build each provider's real client against its scripted server."""

    def anthropic_client(record, api_key):
        keys_seen[record["id"]] = api_key
        return anthropic.Anthropic(api_key=api_key, max_retries=0, http_client=mock_http(servers["anthropic"]))

    def openai_client(record, api_key):
        keys_seen[record["id"]] = api_key
        return openai.OpenAI(api_key=api_key, max_retries=0, http_client=mock_http(servers["openai"]))

    def google_client(record, api_key):
        keys_seen[record["id"]] = api_key
        return genai.Client(
            api_key=api_key,
            vertexai=False,
            http_options=genai_types.HttpOptions(httpx_client=mock_http(servers["google"])),
        )

    def ollama_client(record, api_key):
        keys_seen[record["id"]] = api_key
        return OllamaClient(record["base_url"], urlopen=servers["ollama"].urlopen)

    return {
        "anthropic": anthropic_client,
        "openai": openai_client,
        "google": google_client,
        "ollama": ollama_client,
    }


# --------------------------------------------------------------------------
# MCP session

TOOL_SPECS = [
    {
        "name": "list_metrics",
        "description": "List the shared business metric definitions.",
        "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    },
    {
        "name": "get_metric",
        "description": "Return one metric's complete shared definition.",
        "input_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "describe_table",
        "description": "Describe one business table.",
        "input_schema": {
            "type": "object",
            "properties": {"table": {"type": "string"}},
            "required": ["table"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_query",
        "description": "Run one read-only DuckDB SELECT.",
        "input_schema": {
            "type": "object",
            "properties": {"sql": {"type": "string"}},
            "required": ["sql"],
            "additionalProperties": False,
        },
    },
]


def default_behavior(name, arguments, state):
    """Return (status, text) for one call, like the real server."""
    if name == "list_metrics":
        return "ok", json.dumps([{"id": "stockout_rate", "name": "Stockout rate", "description": "..."}])
    if name == "get_metric":
        return "ok", json.dumps({"id": arguments.get("id"), "sql": "SELECT 1"})
    if name == "describe_table":
        return "ok", json.dumps({"table": arguments.get("table"), "columns": []})
    if name == "run_query":
        sql = arguments.get("sql", "")
        if "DROP" in sql:
            return "error", REJECTED
        if "BUSY" in sql:
            state["busy"] = state.get("busy", 0) + 1
            limit = int(sql.split("BUSY")[1].split()[0])
            if state["busy"] <= limit:
                return "error", BUSY
        if "HUGE" in sql:
            return "ok", json.dumps({"columns": ["x"], "rows": [["y" * 30_000]], "truncated": False})
        return "ok", json.dumps({"columns": ["value"], "rows": [[0.0967741935483871]], "truncated": False})
    return "error", f"Unknown tool {name!r}"


class FakeToolServer:
    CALL_SECONDS = 0.5

    def __init__(self, sessions, run_id, question_id, model_id):
        self.sessions = sessions
        self.ids = (run_id, question_id, model_id)
        self.state = {}

    async def list_tools(self):
        return json.loads(json.dumps(self.sessions.tools))

    async def call_tool(self, name, arguments):
        if self.sessions.call_error is not None:
            raise self.sessions.call_error
        status, text = self.sessions.behavior(name, arguments, self.state)
        if self.sessions.clock is not None:
            self.sessions.clock.advance(self.CALL_SECONDS)
        if self.sessions.log_calls:
            self.sessions.log(*self.ids, tool=name, arguments=arguments, status=status, error=None if status == "ok" else text)
        return text, status != "ok"


class FakeSessions:
    """Callable that opens one fake MCP session per question and model."""

    def __init__(self, behavior=default_behavior, clock=None):
        self.behavior = behavior
        self.clock = clock
        self.tools = TOOL_SPECS
        self.opened = []
        self.log_calls = True
        self.call_error = None
        self.start_error = None
        self.decoys = False

    def log(self, run_id, question_id, model_id, *, tool, arguments, status, error):
        path = Path("results/runs") / run_id / "tool_calls.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "run_id": run_id,
            "question_id": question_id,
            "model_id": model_id,
            "agent": "groundtruth-runner",
            "tool": tool,
            "input": arguments,
            "started_at": datetime.now(UTC).isoformat(),
            "elapsed_ms": 1.0,
            "status": status,
            "error": error,
        }
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record) + "\n")

    def __call__(self, run_id, question_id, model_id, env):
        return self._open(run_id, question_id, model_id, env)

    @asynccontextmanager
    async def _open(self, run_id, question_id, model_id, env):
        self.opened.append({"ids": (run_id, question_id, model_id), "env": dict(env)})
        if self.start_error is not None:
            raise self.start_error
        if self.decoys:
            # Same question, another model; and the same pair in another run.
            self.log(run_id, question_id, "decoy-model", tool="run_query", arguments={"sql": "SELECT 'decoy'"}, status="ok", error=None)
            self.log("2000-01-01", question_id, model_id, tool="run_query", arguments={"sql": "SELECT 'old run'"}, status="ok", error=None)
        yield FakeToolServer(self, run_id, question_id, model_id)


# --------------------------------------------------------------------------
# Harness


@dataclass
class Harness:
    """Everything a run needs, with fakes in place of networks and servers."""

    bank: Path
    environ: dict
    now: datetime
    clock: Clock = field(default_factory=Clock)
    sleeps: list = field(default_factory=list)
    keys_seen: dict = field(default_factory=dict)

    def __post_init__(self):
        self.servers = {
            "anthropic": AnthropicServer(standard_plan("claude"), self.clock),
            "openai": OpenAIServer(standard_plan("gpt"), self.clock),
            "google": GoogleServer(standard_plan("gemini"), self.clock),
            "ollama": OllamaServer(standard_plan("ollama"), self.clock),
        }
        self.sessions = FakeSessions(clock=self.clock)

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.clock.advance(seconds)

    def deps(self):
        return Deps(
            clients=client_factories(self.servers, self.keys_seen),
            open_session=self.sessions,
            sleep=self.sleep,
            clock=self.clock,
            now=lambda: self.now,
            environ=self.environ,
        )

    def run(self, models, *, questions=None, max_workers=1):
        return execute(models, questions or self.bank, max_workers=max_workers, deps=self.deps())

    def all_requests(self):
        return [body for server in self.servers.values() for body in server.requests]


def read_jsonl(path):
    text = Path(path).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line]


def run_dir(run_id):
    return Path("results/runs") / run_id
