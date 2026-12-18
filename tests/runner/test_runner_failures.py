"""Provider and server failures leave identifiable incomplete work, never invented answers."""

import json
import os
import signal
import threading

import pytest
from runner_fixtures import KEYS, QUESTIONS
from runner_fakes import Fail, Final, Tools, quota_failure, read_jsonl, run_dir, standard_plan

from groundtruth.runner import RunError, RunInterrupted


def failing_on(question_text, failure, then=None):
    """Fail every request for one question; others follow the standard plan."""
    normal = then or standard_plan("claude")

    def plan(question, turn, tools_enabled):
        if question == question_text:
            return failure(turn) if callable(failure) else failure
        return normal(question, turn, tools_enabled)

    return plan


def manifest(run_id):
    return json.loads((run_dir(run_id) / "run.json").read_text())


def test_transient_errors_are_retried_with_backoff(harness):
    attempts = []

    def plan(question, turn, tools_enabled):
        attempts.append(turn)
        if len(attempts) <= 2:
            return Fail(429, "rate limited")
        if len(attempts) == 3:
            return Fail(529, "overloaded", retry_after="7")
        return standard_plan("claude")(question, turn, tools_enabled)

    harness.servers["anthropic"].plan = plan
    run_id = harness.run(["claude"])

    # 2 s then 4 s, then 8 s because the backoff exceeds the 7 s Retry-After.
    assert harness.sleeps == [2, 4, 8]
    assert len(read_jsonl(run_dir(run_id) / "answers.jsonl")) == 3
    transcript = read_jsonl(run_dir(run_id) / "transcripts.jsonl")[0]
    errors = [s["message"] for s in transcript["steps"] if s["type"] == "error"]
    assert len(errors) == 3
    assert "429" in errors[0] and "attempt 1 of 5" in errors[0]
    # Failed attempts add no tokens.
    first = read_jsonl(run_dir(run_id) / "answers.jsonl")[0]
    assert first["tokens_in"] == 1000 + 1100 + 1200


def test_retry_after_longer_than_the_backoff_is_honoured(harness):
    calls = []

    def plan(question, turn, tools_enabled):
        calls.append(1)
        if len(calls) == 1:
            return Fail(503, "unavailable", retry_after="7")
        return standard_plan("claude")(question, turn, tools_enabled)

    harness.servers["anthropic"].plan = plan
    harness.run(["claude"])

    assert harness.sleeps == [7]


@pytest.mark.parametrize("status", [500, 503, 429])
def test_persistent_failure_leaves_that_pair_incomplete_and_continues(harness, status):
    harness.servers["anthropic"].plan = failing_on(QUESTIONS[1]["text"], Fail(status))

    with pytest.raises(RunError) as raised:
        harness.run(["claude", "gpt"])

    run_id = "2026-12-17"
    assert run_id in str(raised.value) and raised.value.run_id == run_id
    assert harness.sleeps == [2, 4, 8, 16]
    answers = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert {(a["question_id"], a["model_id"]) for a in answers} == {
        (q["question_id"], m) for q in QUESTIONS for m in ("claude", "gpt")
    } - {("q-sentinel-002", "claude")}

    [error] = read_jsonl(run_dir(run_id) / "errors.jsonl")
    assert list(error) == ["run_id", "question_id", "model_id", "error", "failed_at"]
    assert (error["run_id"], error["question_id"], error["model_id"]) == (run_id, "q-sentinel-002", "claude")
    assert str(status) in error["error"]

    transcripts = read_jsonl(run_dir(run_id) / "transcripts.jsonl")
    assert len(transcripts) == 6
    failed = next(t for t in transcripts if (t["question_id"], t["model_id"]) == ("q-sentinel-002", "claude"))
    assert [s["type"] for s in failed["steps"]] == ["error"] * 6
    assert "attempt 5 of 5" in failed["steps"][4]["message"]

    run = manifest(run_id)
    assert run["status"] == "incomplete" and run["completed_at"] is None


def test_a_failure_after_tool_calls_keeps_the_trace_and_no_answer(harness):
    def failure(turn):
        return Tools([("run_query", {"sql": "SELECT 1"})]) if turn == 0 else Fail(500)

    harness.servers["anthropic"].plan = failing_on(QUESTIONS[0]["text"], failure)

    with pytest.raises(RunError):
        harness.run(["claude"])

    directory = run_dir("2026-12-17")
    assert "q-sentinel-001" not in {a["question_id"] for a in read_jsonl(directory / "answers.jsonl")}
    failed = read_jsonl(directory / "transcripts.jsonl")[0]
    assert [s["type"] for s in failed["steps"]][:1] == ["tool_call"]
    trace = read_jsonl(directory / "tool_calls.jsonl")
    assert trace[0]["question_id"] == "q-sentinel-001" and trace[0]["input"] == {"sql": "SELECT 1"}


def test_bad_requests_are_not_retried(harness):
    harness.servers["anthropic"].plan = failing_on(QUESTIONS[0]["text"], Fail(400, "prompt is too long"))

    with pytest.raises(RunError):
        harness.run(["claude"])

    assert harness.sleeps == []
    assert len(read_jsonl(run_dir("2026-12-17") / "answers.jsonl")) == 2


@pytest.mark.parametrize("status,model,provider", [(401, "claude", "anthropic"), (403, "gpt", "openai"), (404, "gemini", "google"), (404, "ollama", "ollama")])
def test_auth_permission_and_unknown_model_errors_stop_the_run(harness, status, model, provider):
    harness.servers[provider].plan = lambda question, turn, enabled: Fail(status, "no access")

    with pytest.raises(RunError) as raised:
        harness.run([model, "claude"] if model != "claude" else ["claude", "gpt"])

    run_id = "2026-12-17"
    assert run_id in str(raised.value)
    assert str(status) in str(raised.value)
    assert harness.sleeps == []
    assert read_jsonl(run_dir(run_id) / "answers.jsonl") == []
    [error] = read_jsonl(run_dir(run_id) / "errors.jsonl")
    assert error["model_id"] == model and error["question_id"] == "q-sentinel-001"
    assert len(read_jsonl(run_dir(run_id) / "transcripts.jsonl")) == 1
    assert manifest(run_id)["status"] == "incomplete"


def test_errors_never_leak_credentials(harness):
    key = KEYS["ANTHROPIC_API_KEY"]
    harness.servers["anthropic"].plan = lambda question, turn, enabled: Fail(401, f"invalid x-api-key {key}")

    with pytest.raises(RunError) as raised:
        harness.run(["claude"])

    assert key not in str(raised.value)
    for name in ("errors.jsonl", "transcripts.jsonl", "run.json"):
        assert key not in (run_dir("2026-12-17") / name).read_text()


def test_mcp_server_that_cannot_start_stops_the_run(harness):
    from groundtruth.runner._errors import ToolServerError

    harness.sessions.start_error = ToolServerError("MCP server failed to start: no database", fatal=True)

    with pytest.raises(RunError, match="failed to start"):
        harness.run(["claude", "gpt"])

    assert harness.all_requests() == []
    assert len(harness.sessions.opened) == 1
    assert manifest("2026-12-17")["status"] == "incomplete"


def test_a_lost_mcp_connection_fails_only_that_pair(harness):
    from groundtruth.runner._errors import ToolServerError

    harness.sessions.call_error = ToolServerError("connection closed")

    with pytest.raises(RunError):
        harness.run(["claude"])

    errors = read_jsonl(run_dir("2026-12-17") / "errors.jsonl")
    assert len(errors) == 3 and all("connection closed" in e["error"] for e in errors)


def test_an_unexpected_bug_marks_the_run_incomplete(harness, monkeypatch):
    from groundtruth.runner import _run

    def explode(*args, **kwargs):
        raise ZeroDivisionError("bug")

    monkeypatch.setattr(_run, "parse_final_reply", explode)

    with pytest.raises(RunError, match="ZeroDivisionError"):
        harness.run(["claude"])

    assert manifest("2026-12-17")["status"] == "incomplete"


def test_a_final_reply_without_text_is_a_completed_empty_answer(harness):
    harness.servers["anthropic"].plan = lambda question, turn, enabled: Final("")

    run_id = harness.run(["claude"])

    answers = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert [(a["final_answer"], a["explanation"]) for a in answers] == [("", "")] * 3
    assert read_jsonl(run_dir(run_id) / "errors.jsonl") == []


def test_prose_without_the_object_is_kept_in_both_fields(harness):
    harness.servers["anthropic"].plan = lambda question, turn, enabled: Final("Roughly 9.68 percent.")

    run_id = harness.run(["claude"])

    answer = read_jsonl(run_dir(run_id) / "answers.jsonl")[0]
    assert answer["final_answer"] == answer["explanation"] == "Roughly 9.68 percent."


def test_a_fatal_error_cancels_pairs_already_in_flight(harness):
    gpt_started, release = threading.Event(), threading.Event()

    def claude(question, turn, enabled):
        gpt_started.wait(5)
        return Fail(401, "bad key")

    def gpt(question, turn, enabled):
        gpt_started.set()
        release.wait(5)  # still waiting when the run stops
        return Final("too late")

    harness.servers["anthropic"].plan = claude
    harness.servers["openai"].plan = gpt
    try:
        with pytest.raises(RunError, match="401"):
            harness.run(["claude", "gpt"], max_workers=2)
    finally:
        release.set()

    directory = run_dir("2026-12-17")
    assert read_jsonl(directory / "answers.jsonl") == []
    errors = {e["model_id"]: e["error"] for e in read_jsonl(directory / "errors.jsonl")}
    assert set(errors) == {"claude", "gpt"}
    assert "401" in errors["claude"] and "cancelled" in errors["gpt"]
    assert {t["model_id"] for t in read_jsonl(directory / "transcripts.jsonl")} == {"claude", "gpt"}
    assert manifest("2026-12-17")["status"] == "incomplete"


def test_run_json_says_running_while_models_answer(harness):
    seen = []

    def plan(question, turn, enabled):
        seen.append(manifest("2026-12-17")["status"])
        return Final("ok")

    harness.servers["anthropic"].plan = plan
    harness.run(["claude"])

    assert set(seen) == {"running"}
    assert manifest("2026-12-17")["status"] == "complete"


@pytest.mark.parametrize(
    "provider,model,failure",
    [
        ("google", "gemini", Fail(400, "API key not valid. Please pass a valid API key.", reason="API_KEY_INVALID")),
        ("anthropic", "claude", Fail(400, "Your credit balance is too low to access the Anthropic API.", error_type="invalid_request_error")),
        ("openai", "gpt", Fail(429, "You exceeded your current quota.", code="insufficient_quota", error_type="insufficient_quota")),
        (
            "google",
            "gemini",
            Fail(429, "You exceeded your current quota.", details=[quota_failure("GenerateRequestsPerDayPerProjectPerModel-FreeTier")]),
        ),
        (
            "google",
            "gemini",
            Fail(400, "Please enable billing on your project in Google AI Studio.", status_name="FAILED_PRECONDITION"),
        ),
    ],
)
def test_account_errors_stop_the_run_at_once(harness, provider, model, failure):
    harness.servers[provider].plan = lambda question, turn, enabled: failure

    with pytest.raises(RunError, match="stopped after a fatal error"):
        harness.run([model])

    assert harness.sleeps == []
    assert len(harness.servers[provider].requests) == 1
    assert len(harness.sessions.opened) == 1
    [error] = read_jsonl(run_dir("2026-12-17") / "errors.jsonl")
    assert str(failure.status) in error["error"]


@pytest.mark.parametrize(
    "provider,model,stop,reason",
    [
        ("anthropic", "claude", "max_tokens", "max_tokens"),
        ("anthropic", "claude", "refusal", "refusal"),
        ("openai", "gpt", "max_output_tokens", "incomplete: max_output_tokens"),
        ("google", "gemini", "SAFETY", "SAFETY"),
        ("ollama", "ollama", "length", "length"),
    ],
)
def test_an_abnormal_stop_is_a_step_and_still_an_answer(harness, provider, model, stop, reason):
    def plan(question, turn, enabled):
        return Final('{"final_answer": "9.6', stop=stop)  # cut off mid-reply

    harness.servers[provider].plan = plan
    run_id = harness.run([model])

    answers = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert len(answers) == 3
    assert answers[0]["final_answer"] == answers[0]["explanation"] == '{"final_answer": "9.6'
    [transcript, *_] = read_jsonl(run_dir(run_id) / "transcripts.jsonl")
    assert transcript["steps"][-1] == {"type": "error", "message": f"model stopped: {reason}"}
    assert read_jsonl(run_dir(run_id) / "errors.jsonl") == []
    assert manifest(run_id)["status"] == "complete"


def test_a_malformed_gemini_function_call_is_retried_once(harness):
    malformed = {"seen": 0}
    normal = standard_plan("gemini")

    def plan(question, turn, enabled):
        if turn == 1 and malformed["seen"] < 1:
            malformed["seen"] += 1
            return Final("", stop="MALFORMED_FUNCTION_CALL")
        return normal(question, turn, enabled)

    harness.servers["google"].plan = plan
    run_id = harness.run(["gemini"])

    first = read_jsonl(run_dir(run_id) / "answers.jsonl")[0]
    assert first["final_answer"] == "9.68%"
    assert first["tool_calls"] == 2
    # Four requests: turn 0, the malformed turn 1, its retry, turn 2.
    assert first["tokens_in"] == 1000 + 1100 + 1100 + 1200
    steps = read_jsonl(run_dir(run_id) / "transcripts.jsonl")[0]["steps"]
    assert [s["type"] for s in steps] == ["assistant", "tool_call", "error", "tool_call", "assistant"]
    assert steps[2] == {"type": "error", "message": "model stopped: MALFORMED_FUNCTION_CALL (retrying once)"}


def test_a_second_malformed_gemini_call_ends_with_an_empty_answer(harness):
    harness.servers["google"].plan = lambda question, turn, enabled: Final("", stop="MALFORMED_FUNCTION_CALL")

    run_id = harness.run(["gemini"])

    answers = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert [(a["final_answer"], a["explanation"], a["tool_calls"]) for a in answers] == [("", "", 0)] * 3
    steps = read_jsonl(run_dir(run_id) / "transcripts.jsonl")[0]["steps"]
    assert steps == [
        {"type": "error", "message": "model stopped: MALFORMED_FUNCTION_CALL (retrying once)"},
        {"type": "error", "message": "model stopped: MALFORMED_FUNCTION_CALL"},
    ]
    assert len(harness.servers["google"].requests) == 6


def test_keys_with_surrounding_whitespace_are_redacted_in_both_forms(harness):
    key = KEYS["ANTHROPIC_API_KEY"]
    harness.environ["ANTHROPIC_API_KEY"] = f"  {key}\n"
    harness.servers["anthropic"].plan = lambda question, turn, enabled: Fail(401, f"invalid x-api-key {key}")

    with pytest.raises(RunError) as raised:
        harness.run(["claude"])

    assert harness.keys_seen["claude"] == key
    assert key not in str(raised.value) and "[redacted]" in str(raised.value)
    for name in ("errors.jsonl", "transcripts.jsonl"):
        text = (run_dir("2026-12-17") / name).read_text()
        assert key not in text and "[redacted]" in text


def interrupted_errors():
    errors = {e["model_id"]: e["error"] for e in read_jsonl(run_dir("2026-12-17") / "errors.jsonl")}
    assert set(errors) == {"claude", "gpt"}
    for message in errors.values():
        assert "interrupted" in message and "fatal" not in message
    assert manifest("2026-12-17")["status"] == "incomplete"


def test_a_sigint_marks_pairs_as_interrupted_not_fatal(harness):
    gpt_started, release = threading.Event(), threading.Event()

    def claude(question, turn, enabled):
        gpt_started.wait(5)
        os.kill(os.getpid(), signal.SIGINT)  # what Ctrl-C delivers
        release.wait(5)
        return Final("late")

    def gpt(question, turn, enabled):
        gpt_started.set()
        release.wait(5)
        return Final("late")

    harness.servers["anthropic"].plan = claude
    harness.servers["openai"].plan = gpt
    try:
        with pytest.raises(KeyboardInterrupt):
            harness.run(["claude", "gpt"], max_workers=2)
    finally:
        release.set()
    interrupted_errors()


def test_ctrl_c_marks_pairs_as_interrupted_not_fatal(harness, caplog):
    gpt_started = threading.Event()

    def claude(question, turn, enabled):
        gpt_started.wait(5)
        raise KeyboardInterrupt

    def gpt(question, turn, enabled):
        gpt_started.set()
        threading.Event().wait(1)  # still in flight when Ctrl-C lands
        return Final("late")

    harness.servers["anthropic"].plan = claude
    harness.servers["openai"].plan = gpt

    with pytest.raises(KeyboardInterrupt):
        harness.run(["claude", "gpt"], max_workers=2)

    interrupted_errors()
    assert not [r for r in caplog.records if r.levelname == "ERROR"]  # the event loop shut down cleanly


def test_a_per_minute_gemini_quota_is_retried(harness):
    per_minute = Fail(
        429,
        "You exceeded your current quota, please check your plan and billing details.",
        details=[quota_failure("GenerateRequestsPerMinutePerProjectPerModel-FreeTier")],
    )
    calls = []

    def plan(question, turn, enabled):
        calls.append(turn)
        return per_minute if len(calls) == 1 else standard_plan("gemini")(question, turn, enabled)

    harness.servers["google"].plan = plan
    run_id = harness.run(["gemini"])

    assert harness.sleeps == [2]
    assert len(read_jsonl(run_dir(run_id) / "answers.jsonl")) == 3


def test_an_openai_refusal_is_a_step_and_still_an_answer(harness):
    refusal = "I can't help with that request."
    harness.servers["openai"].plan = lambda question, turn, enabled: Final(refusal, refusal=True)

    run_id = harness.run(["gpt"])

    answers = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert [(a["final_answer"], a["explanation"]) for a in answers] == [(refusal, refusal)] * 3
    steps = read_jsonl(run_dir(run_id) / "transcripts.jsonl")[0]["steps"]
    assert steps == [
        {"type": "assistant", "text": refusal},
        {"type": "error", "message": "model stopped: refusal"},
    ]
    assert read_jsonl(run_dir(run_id) / "errors.jsonl") == []


def test_an_interrupted_run_names_its_id(harness):
    def claude(question, turn, enabled):
        raise KeyboardInterrupt

    harness.servers["anthropic"].plan = claude

    with pytest.raises(RunInterrupted) as raised:
        harness.run(["claude"])

    assert isinstance(raised.value, KeyboardInterrupt)
    assert raised.value.run_id == "2026-12-17"
    assert str(raised.value) == "Run 2026-12-17 interrupted"
