"""Each provider adapter: tool calls, a table answer, a decline, usage, versions and errors."""

import io
import json
import socket
import urllib.error

import anthropic
import httpx2
import openai
import pytest
from runner_fixtures import MODELS
from runner_fakes import (
    DECLINE,
    HIDDEN,
    OLLAMA_DIGEST,
    TABLE_ANSWER,
    TOOL_SPECS,
    AnthropicServer,
    Fail,
    Final,
    GoogleServer,
    OllamaServer,
    OpenAIServer,
    Tools,
    client_factories,
    quota_failure,
    reply,
)
from google import genai

from groundtruth.runner._errors import ModelUnavailableError, ProviderError
from groundtruth.runner._providers import CLIENT_FACTORIES, OllamaClient, ToolResult, make_provider

RECORDS = {m["provider"]: m for m in MODELS["models"]}
SERVERS = {"anthropic": AnthropicServer, "openai": OpenAIServer, "google": GoogleServer, "ollama": OllamaServer}
QUESTION = "Show shipped units by warehouse for P001 in 2025 as a table."
SQL = "SELECT warehouse_id, SUM(units_shipped) FROM order_lines GROUP BY 1"


def conversation(provider, plan):
    server = SERVERS[provider](plan)
    factory = client_factories({provider: server}, {})[provider]
    record = RECORDS[provider]
    adapter = make_provider(record, factory(record, "test-key" if record["api_key_env"] else None))
    return server, adapter.start("Instructions.", QUESTION, TOOL_SPECS)


def table_plan(question, turn, tools_enabled):
    if turn == 0:
        return Tools([("describe_table", {"table": "order_lines"}), ("run_query", {"sql": SQL})], text="Let me check.")
    return Final(reply(TABLE_ANSWER, "Grouped by warehouse."))


@pytest.mark.parametrize("provider", list(SERVERS))
def test_tool_calls_then_a_table_answer(provider):
    server, chat = conversation(provider, table_plan)

    first = chat.request(tools_enabled=True)
    assert first.text == "Let me check."
    assert [(c.name, c.arguments) for c in first.tool_calls] == [
        ("describe_table", {"table": "order_lines"}),
        ("run_query", {"sql": SQL}),
    ]
    assert (first.tokens_in, first.tokens_out) == server.usage(0)
    assert first.model_version == server.version

    chat.add_tool_results(
        [
            ToolResult(first.tool_calls[0], '{"table": "order_lines", "columns": []}', False),
            ToolResult(first.tool_calls[1], "Query rejected", True),
        ]
    )
    second = chat.request(tools_enabled=True)
    assert second.tool_calls == ()
    assert json.loads(second.text.split("```json\n")[1].split("\n```")[0])["final_answer"] == TABLE_ANSWER
    assert HIDDEN not in first.text + second.text

    body = server.requests[1]
    assert HIDDEN not in json.dumps(server.requests[0])
    if provider == "anthropic":
        assistant, results = body["messages"][1], body["messages"][2]
        assert assistant["content"][0] == {"type": "thinking", "thinking": HIDDEN, "signature": "sig"}
        assert results == {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "toolu_0_0", "content": '{"table": "order_lines", "columns": []}', "is_error": False},
                {"type": "tool_result", "tool_use_id": "toolu_0_1", "content": "Query rejected", "is_error": True},
            ],
        }
        assert [t["name"] for t in body["tools"]] == [t["name"] for t in TOOL_SPECS]
        assert body["tools"][3]["input_schema"] == TOOL_SPECS[3]["input_schema"]
        assert body["max_tokens"] == 16384
    elif provider == "openai":
        assert body["store"] is False
        assert body["include"] == ["reasoning.encrypted_content"]
        assert body["input"][1]["type"] == "reasoning" and body["input"][1]["encrypted_content"] == HIDDEN
        outputs = [item for item in body["input"] if item.get("type") == "function_call_output"]
        assert outputs == [
            {"type": "function_call_output", "call_id": "call_0_0", "output": '{"table": "order_lines", "columns": []}'},
            {"type": "function_call_output", "call_id": "call_0_1", "output": "Error: Query rejected"},
        ]
        assert body["tools"][3] == {
            "type": "function",
            "name": "run_query",
            "description": TOOL_SPECS[3]["description"],
            "parameters": TOOL_SPECS[3]["input_schema"],
            "strict": False,
        }
    elif provider == "google":
        model_turn, results = body["contents"][1], body["contents"][2]
        assert model_turn["role"] == "model"
        assert any(part.get("thoughtSignature") or part.get("thought_signature") for part in model_turn["parts"])
        responses = [part["functionResponse"] for part in results["parts"]]
        assert responses == [
            {"id": "fc_0_0", "name": "describe_table", "response": {"output": '{"table": "order_lines", "columns": []}'}},
            {"id": "fc_0_1", "name": "run_query", "response": {"error": "Query rejected"}},
        ]
        assert body["toolConfig"]["functionCallingConfig"]["mode"] == "AUTO"
    else:
        assert body["stream"] is False
        assistant = body["messages"][2]
        assert (assistant["role"], assistant["content"]) == ("assistant", "Let me check.")
        assert [c["function"]["name"] for c in assistant["tool_calls"]] == ["describe_table", "run_query"]
        assert HIDDEN not in json.dumps(assistant)
        assert body["messages"][3:] == [
            {"role": "tool", "tool_name": "describe_table", "content": '{"table": "order_lines", "columns": []}'},
            {"role": "tool", "tool_name": "run_query", "content": "Error: Query rejected"},
        ]
        assert body["options"]["num_ctx"] == 32768 and body["options"]["num_predict"] == 16384


@pytest.mark.parametrize("provider", list(SERVERS))
def test_an_explicit_decline_comes_back_as_text(provider):
    _, chat = conversation(provider, lambda q, t, e: Final(reply(DECLINE, "No carrier column.")))

    turn = chat.request(tools_enabled=True)

    assert turn.tool_calls == ()
    assert DECLINE in turn.text and HIDDEN not in turn.text


@pytest.mark.parametrize("provider", list(SERVERS))
def test_tools_can_be_disabled_for_the_final_request(provider):
    server, chat = conversation(provider, lambda q, t, e: Final("done"))

    chat.request(tools_enabled=False)

    body = server.requests[0]
    if provider == "anthropic":
        assert body["tool_choice"] == {"type": "none"} and body["tools"]
    elif provider == "openai":
        assert body["tool_choice"] == "none" and body["tools"]
    elif provider == "google":
        assert body["toolConfig"]["functionCallingConfig"]["mode"] == "NONE"
    else:
        assert "tools" not in body


STATUS_KINDS = [
    (429, "transient"), (500, "transient"), (503, "transient"), (529, "transient"), (408, "transient"),
    (401, "fatal"), (403, "fatal"), (404, "fatal"), (400, "failed"), (422, "failed"),
]
# Account problems arrive as ordinary 400 or 429 responses; only the body tells them apart.
ACCOUNT_BODIES = [
    pytest.param(
        "google",
        Fail(400, "API key not valid. Please pass a valid API key.", reason="API_KEY_INVALID"),
        "fatal",
        id="google-API_KEY_INVALID",
    ),
    pytest.param("google", Fail(400, "API key not valid. Please pass a valid API key."), "fatal", id="google-message-only"),
    pytest.param(
        "anthropic",
        Fail(
            400,
            "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing to upgrade or purchase credits.",
            error_type="invalid_request_error",
        ),
        "fatal",
        id="anthropic-credit-balance",
    ),
    pytest.param(
        "openai",
        Fail(
            429,
            "You exceeded your current quota, please check your plan and billing details.",
            code="insufficient_quota",
            error_type="insufficient_quota",
        ),
        "fatal",
        id="openai-insufficient_quota",
    ),
    # Near misses keep their status class.
    pytest.param(
        "openai",
        Fail(429, "Rate limit reached for requests per min.", code="rate_limit_exceeded", error_type="requests"),
        "transient",
        id="openai-rate-limit",
    ),
    pytest.param(
        "anthropic",
        Fail(400, "messages: text content blocks must be non-empty", error_type="invalid_request_error"),
        "failed",
        id="anthropic-bad-request",
    ),
    pytest.param("google", Fail(400, "Request contains an invalid argument.", reason="BAD_REQUEST"), "failed", id="google-bad-argument"),
    # Google quota and billing: a daily or zero quota and disabled billing stop the run.
    pytest.param(
        "google",
        Fail(
            429,
            "You exceeded your current quota, please check your plan and billing details.",
            details=[quota_failure("GenerateRequestsPerDayPerProjectPerModel-FreeTier", value="50")],
        ),
        "fatal",
        id="google-daily-quota",
    ),
    pytest.param(
        "google",
        Fail(429, "Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 0, model: gemini-3.5-pro"),
        "fatal",
        id="google-zero-quota",
    ),
    pytest.param(
        "google",
        Fail(
            400,
            "Gemini API free tier is not available in your country. Please enable billing on your project in Google AI Studio.",
            status_name="FAILED_PRECONDITION",
        ),
        "fatal",
        id="google-billing-disabled",
    ),
    # The per-minute limit says "quota" and "billing" too, yet clears within a minute.
    pytest.param(
        "google",
        Fail(
            429,
            "You exceeded your current quota, please check your plan and billing details.",
            details=[
                quota_failure("GenerateRequestsPerMinutePerProjectPerModel-FreeTier"),
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "34s"},
            ],
        ),
        "transient",
        id="google-per-minute-quota",
    ),
    pytest.param("google", Fail(429, "Resource has been exhausted (e.g. check quota)."), "transient", id="google-resource-exhausted"),
    pytest.param(
        "google",
        Fail(400, "User location is not supported for the API use.", status_name="FAILED_PRECONDITION"),
        "failed",
        id="google-precondition-without-billing",
    ),
]


@pytest.mark.parametrize(
    "provider,failure,kind",
    [
        pytest.param(provider, Fail(status, "boom", retry_after="3"), kind, id=f"{provider}-{status}")
        for provider in SERVERS
        for status, kind in STATUS_KINDS
    ]
    + ACCOUNT_BODIES,
)
def test_http_errors_are_classified(provider, failure, kind):
    _, chat = conversation(provider, lambda q, t, e: failure)

    with pytest.raises(ProviderError) as raised:
        chat.request(tools_enabled=True)

    assert raised.value.kind == kind
    assert str(failure.status) in str(raised.value)
    assert raised.value.retry_after == (3 if failure.retry_after else None)


ABNORMAL = [
    ("anthropic", "max_tokens", "max_tokens"),
    ("anthropic", "refusal", "refusal"),
    ("openai", "max_output_tokens", "incomplete: max_output_tokens"),
    ("openai", "content_filter", "incomplete: content_filter"),
    ("google", "MAX_TOKENS", "MAX_TOKENS"),
    ("google", "SAFETY", "SAFETY"),
    ("google", "blocked:PROHIBITED_CONTENT", "prompt blocked: PROHIBITED_CONTENT"),
    ("ollama", "length", "length"),
]


@pytest.mark.parametrize("provider,stop,reason", ABNORMAL)
def test_abnormal_stops_are_reported(provider, stop, reason):
    _, chat = conversation(provider, lambda q, t, e: Final("partial answer" if not stop.startswith("blocked") else "", stop=stop))

    turn = chat.request(tools_enabled=True)

    assert turn.stop == reason
    assert turn.retry is False


def test_an_openai_refusal_part_is_a_stop():
    refusal = "I can't help with that request."
    _, chat = conversation("openai", lambda q, t, e: Final(refusal, refusal=True))

    turn = chat.request(tools_enabled=True)

    assert (turn.text, turn.stop) == (refusal, "refusal")


def test_an_openai_refusal_in_an_incomplete_response_reports_both():
    _, chat = conversation("openai", lambda q, t, e: Final("I can't", stop="content_filter", refusal=True))
    assert chat.request(tools_enabled=True).stop == "refusal; incomplete: content_filter"


@pytest.mark.parametrize("provider", list(SERVERS))
def test_normal_ends_and_tool_calls_report_no_stop(provider):
    _, chat = conversation(provider, table_plan)
    first = chat.request(tools_enabled=True)
    chat.add_tool_results([ToolResult(call, "{}", False) for call in first.tool_calls])
    second = chat.request(tools_enabled=True)
    assert (first.stop, second.stop) == (None, None)


def test_a_malformed_gemini_function_call_asks_for_one_retry_and_is_not_kept():
    server, chat = conversation("google", lambda q, t, e: Final("", stop="MALFORMED_FUNCTION_CALL"))

    turn = chat.request(tools_enabled=True)
    chat.request(tools_enabled=True)

    assert (turn.stop, turn.retry, turn.tool_calls, turn.text) == ("MALFORMED_FUNCTION_CALL", True, (), "")
    assert turn.tokens_in == server.usage(0)[0]
    # Nothing from the malformed reply enters the history.
    assert len(server.requests[1]["contents"]) == len(server.requests[0]["contents"]) == 1


def ollama_with_tags(tags=None, error=None, base_url="http://localhost:11434"):
    server = OllamaServer(lambda q, t, e: Final("ok"))
    if tags is not None:
        server.tags = tags
    server.tags_error = error
    record = dict(RECORDS["ollama"], base_url=base_url)
    return server, make_provider(record, OllamaClient(base_url, urlopen=server.urlopen))


def test_ollama_preflight_records_the_digest_as_the_resolved_version():
    server, provider = ollama_with_tags()

    provider.preflight()
    turn = provider.start("i", "q", TOOL_SPECS).request(tools_enabled=True)

    assert server.urls[0] == "http://localhost:11434/api/tags"
    assert turn.model_version == f"qwen3:8b@sha256:{OLLAMA_DIGEST}"


def test_ollama_preflight_matches_an_implicit_latest_tag():
    server, provider = ollama_with_tags(tags=[{"name": "llama3:latest", "model": "llama3:latest", "digest": "sha256:abc"}])
    provider.model = "llama3"
    provider.preflight()
    assert provider.start("i", "q", TOOL_SPECS).request(tools_enabled=True).model_version == "llama3@sha256:abc"


def test_ollama_preflight_fails_fast_for_a_missing_tag():
    _, provider = ollama_with_tags(tags=[{"name": "mistral:7b", "model": "mistral:7b", "digest": "d"}])
    with pytest.raises(ModelUnavailableError, match=r"qwen3:8b.*ollama pull qwen3:8b.*mistral:7b"):
        provider.preflight()


@pytest.mark.parametrize(
    "error",
    [urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")), TimeoutError("timed out")],
)
def test_ollama_preflight_fails_fast_when_unreachable(error):
    _, provider = ollama_with_tags(error=error, base_url="http://gpu-box:11434")
    with pytest.raises(ModelUnavailableError, match="not reachable at http://gpu-box:11434"):
        provider.preflight()


def test_ollama_preflight_reports_a_bad_reply():
    _, provider = ollama_with_tags(error=urllib.error.HTTPError("u", 500, "boom", {}, io.BytesIO(b"oops")))
    with pytest.raises(ModelUnavailableError, match="500"):
        provider.preflight()


def raising_transport(error):
    def handler(request):
        raise error

    return httpx2.Client(transport=httpx2.MockTransport(handler))


def test_network_failures_are_transient():
    record = RECORDS["anthropic"]
    client = anthropic.Anthropic(api_key="k", max_retries=0, http_client=raising_transport(httpx2.ConnectError("refused")))
    with pytest.raises(ProviderError) as raised:
        make_provider(record, client).start("i", "q", TOOL_SPECS).request(tools_enabled=True)
    assert raised.value.kind == "transient"

    record = RECORDS["openai"]
    client = openai.OpenAI(api_key="k", max_retries=0, http_client=raising_transport(httpx2.ReadTimeout("slow")))
    with pytest.raises(ProviderError) as raised:
        make_provider(record, client).start("i", "q", TOOL_SPECS).request(tools_enabled=True)
    assert raised.value.kind == "transient"

    record = RECORDS["google"]
    from google.genai import types

    client = genai.Client(
        api_key="k", vertexai=False, http_options=types.HttpOptions(httpx_client=raising_transport(httpx2.ConnectError("refused")))
    )
    with pytest.raises(ProviderError) as raised:
        make_provider(record, client).start("i", "q", TOOL_SPECS).request(tools_enabled=True)
    assert raised.value.kind == "transient"


@pytest.mark.parametrize("error", [urllib.error.URLError(ConnectionRefusedError(61, "refused")), socket.timeout("timed out"), TimeoutError()])
def test_ollama_connection_failures_are_transient(error):
    def urlopen(request, timeout=None):
        raise error

    chat = make_provider(RECORDS["ollama"], OllamaClient("http://localhost:11434", urlopen=urlopen)).start("i", "q", TOOL_SPECS)
    with pytest.raises(ProviderError) as raised:
        chat.request(tools_enabled=True)
    assert raised.value.kind == "transient"


def test_ollama_needs_no_key_and_posts_to_the_configured_url():
    seen = []

    def urlopen(request, timeout=None):
        seen.append((request.full_url, dict(request.header_items()), timeout, json.loads(request.data)))
        payload = {"model": "qwen3:8b", "message": {"role": "assistant", "content": "ok"}, "done": True}
        return io.BytesIO(json.dumps(payload).encode())

    client = OllamaClient("http://gpu-box:11434/", urlopen=urlopen)
    turn = make_provider(RECORDS["ollama"], client).start("i", "q", TOOL_SPECS).request(tools_enabled=True)

    [(url, headers, timeout, body)] = seen
    assert url == "http://gpu-box:11434/api/chat"
    assert not any(name.lower() == "authorization" for name in headers)
    assert timeout == 300
    assert body["model"] == "qwen3:8b"
    # Missing counts mean zero tokens, and zero tokens cost nothing.
    assert (turn.text, turn.tokens_in, turn.tokens_out) == ("ok", 0, 0)


def test_ollama_string_arguments_and_think_tags():
    def urlopen(request, timeout=None):
        message = {
            "role": "assistant",
            "content": "<think>private plan</think>\nRunning it.",
            "tool_calls": [{"id": "call_7", "function": {"name": "run_query", "arguments": '{"sql": "SELECT 1"}'}}],
        }
        return io.BytesIO(json.dumps({"model": "qwen3:8b", "message": message, "prompt_eval_count": 9, "eval_count": 4}).encode())

    chat = make_provider(RECORDS["ollama"], OllamaClient("http://x", urlopen=urlopen)).start("i", "q", TOOL_SPECS)
    turn = chat.request(tools_enabled=True)

    assert turn.text == "Running it."
    [call] = turn.tool_calls
    assert (call.id, call.name, call.arguments) == ("call_7", "run_query", {"sql": "SELECT 1"})
    chat.add_tool_results([ToolResult(call, "[]", False)])
    assert chat.messages[-1] == {"role": "tool", "tool_name": "run_query", "tool_call_id": "call_7", "content": "[]"}


def test_anthropic_cache_tokens_count_as_input():
    def handler(request):
        return httpx2.Response(
            200,
            json={
                "id": "m", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
                "content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 10, "cache_creation_input_tokens": 20, "cache_read_input_tokens": 30, "output_tokens": 5},
            },
        )

    client = anthropic.Anthropic(api_key="k", max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    turn = make_provider(RECORDS["anthropic"], client).start("i", "q", TOOL_SPECS).request(tools_enabled=True)
    assert (turn.tokens_in, turn.tokens_out) == (60, 5)


def test_gemini_thought_tokens_count_as_output():
    server, chat = conversation("google", lambda q, t, e: Final("x"))
    turn = chat.request(tools_enabled=True)
    assert turn.tokens_out == server.usage(0)[1]  # candidates (45) + thoughts (5)


def test_default_client_factories_build_offline_without_sdk_retries():
    clients = {provider: CLIENT_FACTORIES[provider](RECORDS[provider], "test-key") for provider in ("anthropic", "openai")}
    assert clients["anthropic"].max_retries == 0
    assert clients["openai"].max_retries == 0
    assert clients["anthropic"].timeout == 300
    assert isinstance(CLIENT_FACTORIES["google"](RECORDS["google"], "test-key"), genai.Client)
    ollama = CLIENT_FACTORIES["ollama"](RECORDS["ollama"], None)
    assert ollama.url == "http://localhost:11434/api/chat"
    assert ollama.timeout == 300


def test_unknown_provider_is_rejected():
    with pytest.raises(ValueError, match="provider"):
        make_provider(dict(RECORDS["ollama"], provider="mystery"), object())
