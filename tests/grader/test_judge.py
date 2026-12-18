"""Provider judge clients exercised against fake SDK clients. No network calls."""

import io
import json
from types import SimpleNamespace

import pytest

from groundtruth.grader import JudgeError, JudgeRequest, ProviderJudge, grade

from grader_helpers import RUN_ID, STOCKOUT, answer, verdict

FAKE_KEY = "test-key-not-a-secret"
SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "enum": [0, 1, 2, 3, 4]},
        "reason": {"type": "string"},
        "failure_label": {"type": "null"},
    },
    "required": ["score", "reason", "failure_label"],
    "additionalProperties": False,
}


def request_for(judge_id, provider, model, **extra):
    record = {"id": judge_id, "provider": provider, "model": model,
              "api_key_env": extra.pop("api_key_env", None), **extra}
    return JudgeRequest(
        judge_id=judge_id, judge_model=record, question_id="q-0001", model_id="other",
        system="You grade explanations.", prompt="Evidence here.", schema=SCHEMA, allowed_labels=(),
    )


class Recorder:
    def __init__(self):
        self.clients = []
        self.calls = []


@pytest.fixture
def fake_anthropic(monkeypatch):
    import anthropic

    recorder = Recorder()
    recorder.reply = SimpleNamespace(
        stop_reason="end_turn",
        content=[SimpleNamespace(type="thinking", thinking=""),
                 SimpleNamespace(type="text", text=json.dumps(verdict()))],
    )
    recorder.error = None

    class FakeAnthropic:
        def __init__(self, **kwargs):
            recorder.clients.append(kwargs)
            self.messages = SimpleNamespace(create=self.create)

        def create(self, **kwargs):
            recorder.calls.append(kwargs)
            if recorder.error:
                raise recorder.error
            return recorder.reply

    monkeypatch.setattr(anthropic, "Anthropic", FakeAnthropic)
    return recorder


@pytest.fixture
def fake_openai(monkeypatch):
    import openai

    recorder = Recorder()
    recorder.reply = SimpleNamespace(status="completed", output_text=json.dumps(verdict()))
    recorder.error = None

    class FakeOpenAI:
        def __init__(self, **kwargs):
            recorder.clients.append(kwargs)
            self.responses = SimpleNamespace(create=self.create)

        def create(self, **kwargs):
            recorder.calls.append(kwargs)
            if recorder.error:
                raise recorder.error
            return recorder.reply

    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    return recorder


def test_anthropic_judge_call_shape(monkeypatch, fake_anthropic):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    judge = ProviderJudge()
    reply = judge(request_for("claude", "anthropic", "claude-sonnet-5-5", api_key_env="ANTHROPIC_API_KEY"))
    assert json.loads(reply) == verdict()
    [client] = fake_anthropic.clients
    assert client["api_key"] == FAKE_KEY
    [call] = fake_anthropic.calls
    assert call["model"] == "claude-sonnet-5-5"
    assert call["system"] == "You grade explanations."
    assert call["messages"] == [{"role": "user", "content": "Evidence here."}]
    assert call["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}}
    assert call["max_tokens"] >= 4096
    for unsupported in ("temperature", "top_p", "top_k", "thinking"):
        assert unsupported not in call


def test_anthropic_client_is_reused(monkeypatch, fake_anthropic):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    judge = ProviderJudge()
    request = request_for("claude", "anthropic", "claude-sonnet-5-5", api_key_env="ANTHROPIC_API_KEY")
    judge(request)
    judge(request)
    assert len(fake_anthropic.clients) == 1
    assert len(fake_anthropic.calls) == 2


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_anthropic_incomplete_reply_is_a_judge_error(monkeypatch, fake_anthropic, stop_reason):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    fake_anthropic.reply.stop_reason = stop_reason
    with pytest.raises(JudgeError, match=stop_reason):
        ProviderJudge()(request_for("claude", "anthropic", "claude-sonnet-5-5", api_key_env="ANTHROPIC_API_KEY"))


def test_sdk_errors_become_judge_errors(monkeypatch, fake_anthropic):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    fake_anthropic.error = ConnectionError("network down")
    with pytest.raises(JudgeError, match="network down"):
        ProviderJudge()(request_for("claude", "anthropic", "claude-sonnet-5-5", api_key_env="ANTHROPIC_API_KEY"))


def test_missing_credentials_name_the_variable_only(monkeypatch, fake_anthropic):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(JudgeError, match="ANTHROPIC_API_KEY") as error:
        ProviderJudge()(request_for("claude", "anthropic", "claude-sonnet-5-5", api_key_env="ANTHROPIC_API_KEY"))
    assert fake_anthropic.clients == []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    with pytest.raises(JudgeError, match="ANTHROPIC_API_KEY"):
        ProviderJudge()(request_for("claude", "anthropic", "claude-sonnet-5-5", api_key_env="ANTHROPIC_API_KEY"))
    assert FAKE_KEY not in str(error.value)


def test_openai_judge_call_shape(monkeypatch, fake_openai):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    reply = ProviderJudge()(request_for("gpt", "openai", "gpt-5.4-mini-2026-03-17", api_key_env="OPENAI_API_KEY"))
    assert json.loads(reply) == verdict()
    assert fake_openai.clients[0]["api_key"] == FAKE_KEY
    [call] = fake_openai.calls
    assert call["model"] == "gpt-5.4-mini-2026-03-17"
    assert call["instructions"] == "You grade explanations."
    assert call["input"] == "Evidence here."
    assert call["text"] == {"format": {"type": "json_schema", "name": "verdict", "schema": SCHEMA, "strict": True}}
    assert "temperature" not in call


def test_openai_incomplete_reply_is_a_judge_error(monkeypatch, fake_openai):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    fake_openai.reply = SimpleNamespace(status="incomplete", output_text="")
    with pytest.raises(JudgeError, match="incomplete"):
        ProviderJudge()(request_for("gpt", "openai", "gpt-5.4-mini-2026-03-17", api_key_env="OPENAI_API_KEY"))


def test_google_judge_call_shape(monkeypatch):
    from google import genai

    calls = []

    class FakeClient:
        def __init__(self, **kwargs):
            calls.append(("client", kwargs))
            self.models = SimpleNamespace(generate_content=self.generate_content)

        def generate_content(self, **kwargs):
            calls.append(("call", kwargs))
            return SimpleNamespace(text=json.dumps(verdict()))

    monkeypatch.setattr(genai, "Client", FakeClient)
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    reply = ProviderJudge()(request_for("gemini", "google", "gemini-3.5-flash-lite", api_key_env="GEMINI_API_KEY"))
    assert json.loads(reply) == verdict()
    (_, client), (_, call) = calls
    assert client["api_key"] == FAKE_KEY
    assert call["model"] == "gemini-3.5-flash-lite"
    assert call["contents"] == "Evidence here."
    assert client["http_options"].timeout == 300_000  # milliseconds
    config = call["config"]
    assert config.system_instruction == "You grade explanations."
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == SCHEMA


def test_google_empty_reply_is_a_judge_error(monkeypatch):
    from google import genai

    class FakeClient:
        def __init__(self, **kwargs):
            self.models = SimpleNamespace(generate_content=lambda **kw: SimpleNamespace(text=None))

    monkeypatch.setattr(genai, "Client", FakeClient)
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    with pytest.raises(JudgeError, match="empty"):
        ProviderJudge()(request_for("gemini", "google", "gemini-3.5-flash-lite", api_key_env="GEMINI_API_KEY"))


def test_ollama_judge_needs_no_key(monkeypatch):
    import urllib.request

    sent = []

    def fake_urlopen(request, timeout):
        sent.append((request, timeout))
        body = json.dumps({"message": {"role": "assistant", "content": json.dumps(verdict())}, "done": True})
        return io.BytesIO(body.encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    reply = ProviderJudge()(request_for("ollama", "ollama", "qwen3:8b", base_url="http://localhost:11434/"))
    assert json.loads(reply) == verdict()
    [(request, _)] = sent
    assert request.full_url == "http://localhost:11434/api/chat"
    payload = json.loads(request.data)
    assert payload["model"] == "qwen3:8b"
    assert payload["stream"] is False
    assert payload["format"] == SCHEMA
    assert [m["role"] for m in payload["messages"]] == ["system", "user"]


def test_unsupported_provider_is_a_judge_error():
    with pytest.raises(JudgeError, match="provider"):
        ProviderJudge()(request_for("x", "mystery", "m"))


def test_grade_uses_provider_clients_by_default(project, monkeypatch, fake_openai):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    project.write_run([STOCKOUT], [answer()])
    grade(RUN_ID)
    [row] = project.graded()
    assert row["judge_id"] == "gpt" and row["is_correct"] is True
    [call] = fake_openai.calls
    schema = call["text"]["format"]["schema"]
    assert schema["properties"]["failure_label"] == {"type": "null"}
    assert schema["additionalProperties"] is False


def test_default_judge_outage_leaves_no_graded_file(project, monkeypatch, fake_openai):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    fake_openai.error = TimeoutError("judge timed out")
    project.write_run([STOCKOUT], [answer()])
    with pytest.raises(JudgeError, match="timed out"):
        grade(RUN_ID)
    assert not (project.run_dir() / "graded.jsonl").exists()


def test_default_judge_without_credentials_fails_grading(project):
    project.write_run([STOCKOUT], [answer()])
    with pytest.raises(JudgeError, match="OPENAI_API_KEY"):
        grade(RUN_ID)
    assert not (project.run_dir() / "graded.jsonl").exists()
