"""Tool use: traces, retries on a busy server, the call budget, time, tokens and cost."""

import json

import pytest
from runner_fixtures import MODELS, QUESTIONS, write_bank
from runner_fakes import BUSY, REJECTED, Final, FakeToolServer, ModelServer, Tools, read_jsonl, reply, run_dir

RATES = {m["id"]: (m["input_usd_per_million"], m["output_usd_per_million"]) for m in MODELS["models"]}
GOOD = "SELECT AVG(CASE WHEN on_hand_units = 0 THEN 1 ELSE 0 END) FROM inventory_daily"


def one_question(harness, project):
    harness.bank = write_bank(project.root / "bank/one.jsonl", QUESTIONS[:1])


def multi_turn_plan(question, turn, tools_enabled):
    """Several turns, a repeated query and a rejected one."""
    script = [
        Tools([("list_metrics", {}), ("get_metric", {"id": "stockout_rate"})], text="Looking up the metric."),
        Tools([("run_query", {"sql": GOOD})]),
        Tools([("run_query", {"sql": "DROP TABLE products"})], text="Trying a shortcut."),
        Tools([("describe_table", {"table": "inventory_daily"}), ("run_query", {"sql": GOOD})]),
        Final(reply("9.68%", "3 of 31 days")),
    ]
    return script[turn]


@pytest.mark.parametrize("model", ["claude", "gpt", "gemini", "ollama"])
def test_multiple_turns_repeated_sql_and_a_rejected_call(harness, project, model):
    one_question(harness, project)
    provider = {"claude": "anthropic", "gpt": "openai", "gemini": "google", "ollama": "ollama"}[model]
    harness.servers[provider].plan = multi_turn_plan

    run_id = harness.run([model])

    [answer] = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert answer["queries_run"] == [GOOD, "DROP TABLE products", GOOD]
    assert answer["tool_calls"] == 6
    assert answer["final_answer"] == "9.68%"

    # Five model turns at 1.25 s each and six tool calls at 0.5 s each.
    assert answer["seconds"] == pytest.approx(5 * ModelServer.REQUEST_SECONDS + 6 * FakeToolServer.CALL_SECONDS)
    tokens_in = sum(ModelServer.usage(turn)[0] for turn in range(5))
    tokens_out = sum(ModelServer.usage(turn)[1] for turn in range(5))
    assert (answer["tokens_in"], answer["tokens_out"]) == (tokens_in, tokens_out)
    run = json.loads((run_dir(run_id) / "run.json").read_text())
    [saved] = run["models"]
    expected = (tokens_in * saved["input_usd_per_million"] + tokens_out * saved["output_usd_per_million"]) / 1e6
    assert answer["cost_usd"] == pytest.approx(expected, rel=1e-12)
    if model == "ollama":
        assert answer["cost_usd"] == 0

    [transcript] = read_jsonl(run_dir(run_id) / "transcripts.jsonl")
    calls = [s for s in transcript["steps"] if s["type"] == "tool_call"]
    assert [(c["tool"], c["status"]) for c in calls] == [
        ("list_metrics", "ok"),
        ("get_metric", "ok"),
        ("run_query", "ok"),
        ("run_query", "error"),
        ("describe_table", "ok"),
        ("run_query", "ok"),
    ]
    assert calls[3]["output"] == REJECTED
    trace = read_jsonl(run_dir(run_id) / "tool_calls.jsonl")
    assert [(t["tool"], t["input"]) for t in trace] == [(c["tool"], c["input"]) for c in calls]


def test_the_rejection_reaches_the_model_as_an_error(harness, project):
    one_question(harness, project)
    harness.servers["anthropic"].plan = multi_turn_plan

    harness.run(["claude"])

    fourth = harness.servers["anthropic"].requests[3]["messages"][-1]
    assert fourth["role"] == "user"
    assert fourth["content"] == [
        {"type": "tool_result", "tool_use_id": "toolu_2_0", "content": REJECTED, "is_error": True}
    ]


def test_cost_uses_the_saved_rates(harness, project):
    one_question(harness, project)
    run_id = harness.run(["claude", "gpt", "ollama"])

    for answer in read_jsonl(run_dir(run_id) / "answers.jsonl"):
        rate_in, rate_out = RATES[answer["model_id"]]
        assert answer["cost_usd"] == (answer["tokens_in"] * rate_in + answer["tokens_out"] * rate_out) / 1_000_000
    costs = {a["model_id"]: a["cost_usd"] for a in read_jsonl(run_dir(run_id) / "answers.jsonl")}
    assert costs["ollama"] == 0 and costs["claude"] > costs["gpt"] > 0


def test_a_busy_server_is_retried_and_each_attempt_is_traced(harness, project):
    one_question(harness, project)
    busy = "SELECT 1 /* BUSY 2 */"

    def plan(question, turn, tools_enabled):
        return Tools([("run_query", {"sql": busy})]) if turn == 0 else Final(reply("1", "one"))

    harness.servers["anthropic"].plan = plan
    run_id = harness.run(["claude"])

    assert harness.sleeps == [2, 2]
    [answer] = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert answer["tool_calls"] == 3
    assert answer["queries_run"] == [busy] * 3
    [transcript] = read_jsonl(run_dir(run_id) / "transcripts.jsonl")
    statuses = [(s["status"], s["output"] == BUSY) for s in transcript["steps"] if s["type"] == "tool_call"]
    assert statuses == [("error", True), ("error", True), ("ok", False)]
    # The model only sees the final attempt.
    result = harness.servers["anthropic"].requests[1]["messages"][-1]["content"][0]
    assert result["is_error"] is False and BUSY not in result["content"]


def test_a_server_still_busy_after_three_retries_returns_the_error(harness, project):
    one_question(harness, project)
    busy = "SELECT 1 /* BUSY 9 */"

    def plan(question, turn, tools_enabled):
        return Tools([("run_query", {"sql": busy})]) if turn == 0 else Final(reply("unknown", "server busy"))

    harness.servers["anthropic"].plan = plan
    run_id = harness.run(["claude"])

    assert harness.sleeps == [2, 2, 2]
    [answer] = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert answer["tool_calls"] == 4
    result = harness.servers["anthropic"].requests[1]["messages"][-1]["content"][0]
    assert result == {"type": "tool_result", "tool_use_id": "toolu_0_0", "content": BUSY, "is_error": True}


def test_busy_errors_from_other_tools_are_not_retried(harness, project):
    one_question(harness, project)
    harness.sessions.behavior = lambda name, arguments, state: ("error", BUSY)

    def plan(question, turn, tools_enabled):
        return Tools([("list_metrics", {})]) if turn == 0 else Final(reply("?", "busy"))

    harness.servers["anthropic"].plan = plan
    run_id = harness.run(["claude"])

    assert harness.sleeps == []
    assert read_jsonl(run_dir(run_id) / "answers.jsonl")[0]["tool_calls"] == 1


@pytest.mark.parametrize("provider,model", [("anthropic", "claude"), ("openai", "gpt"), ("google", "gemini"), ("ollama", "ollama")])
def test_twenty_tool_calls_then_one_request_without_tools(harness, project, provider, model):
    one_question(harness, project)
    flags = []

    def plan(question, turn, tools_enabled):
        flags.append(tools_enabled)
        if not tools_enabled:
            return Final(reply("best effort", "budget reached"))
        return Tools([("run_query", {"sql": f"SELECT {turn}"})])

    harness.servers[provider].plan = plan
    run_id = harness.run([model])

    assert flags == [True] * 20 + [False]
    [answer] = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert answer["tool_calls"] == 20
    assert answer["final_answer"] == "best effort"
    assert answer["tokens_in"] == sum(ModelServer.usage(turn)[0] for turn in range(21))
    last = harness.servers[provider].requests[-1]
    if provider == "anthropic":
        assert last["tool_choice"] == {"type": "none"}
    elif provider == "openai":
        assert last["tool_choice"] == "none"
    elif provider == "google":
        assert last["toolConfig"]["functionCallingConfig"]["mode"] == "NONE"
    else:
        assert "tools" not in last


def test_calls_beyond_the_budget_in_one_turn_are_not_run(harness, project):
    one_question(harness, project)

    def plan(question, turn, tools_enabled):
        if not tools_enabled:
            return Final(reply("done", "budget"))
        if turn < 19:
            return Tools([("run_query", {"sql": f"SELECT {turn}"})])
        return Tools([("run_query", {"sql": f"SELECT {n}"}) for n in (19, 20, 21)])

    harness.servers["anthropic"].plan = plan
    run_id = harness.run(["claude"])

    [answer] = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert answer["tool_calls"] == 20
    assert answer["queries_run"][-1] == "SELECT 19"
    results = harness.servers["anthropic"].requests[-1]["messages"][-1]["content"]
    assert [r["is_error"] for r in results] == [False, True, True]
    assert "limit" in results[1]["content"]
    [transcript] = read_jsonl(run_dir(run_id) / "transcripts.jsonl")
    errors = [s for s in transcript["steps"] if s["type"] == "error"]
    assert len(errors) == 1 and "2 requested tool call" in errors[0]["message"]


def test_tool_output_is_cut_to_twenty_thousand_characters_in_the_transcript(harness, project):
    one_question(harness, project)

    def plan(question, turn, tools_enabled):
        return Tools([("run_query", {"sql": "SELECT HUGE"})]) if turn == 0 else Final(reply("y", "long"))

    harness.servers["anthropic"].plan = plan
    run_id = harness.run(["claude"])

    [transcript] = read_jsonl(run_dir(run_id) / "transcripts.jsonl")
    [call] = [s for s in transcript["steps"] if s["type"] == "tool_call"]
    assert call["truncated"] is True and len(call["output"]) == 20_000
    # The model still receives the whole result.
    sent = harness.servers["anthropic"].requests[1]["messages"][-1]["content"][0]["content"]
    assert len(sent) > 30_000


def test_arguments_that_are_not_an_object_never_reach_the_server(harness, project):
    one_question(harness, project)

    def plan(question, turn, tools_enabled):
        if turn == 0:
            return Tools([("run_query", '{"sql": "SELECT 1"')])  # truncated JSON
        return Final(reply("1", "retry not needed"))

    harness.servers["openai"].plan = plan
    run_id = harness.run(["gpt"])

    [answer] = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert answer["tool_calls"] == 0 and answer["queries_run"] == []
    [transcript] = read_jsonl(run_dir(run_id) / "transcripts.jsonl")
    assert [s["type"] for s in transcript["steps"]] == ["error", "assistant"]
    output = harness.servers["openai"].requests[1]["input"][-1]
    assert output["type"] == "function_call_output" and output["output"].startswith("Error:")


def test_a_trace_that_disagrees_with_the_transcript_leaves_the_pair_incomplete(harness, project):
    from groundtruth.runner import RunError

    one_question(harness, project)
    harness.sessions.log_calls = False

    with pytest.raises(RunError, match="2026-12-17"):
        harness.run(["claude"])

    directory = run_dir("2026-12-17")
    assert read_jsonl(directory / "answers.jsonl") == []
    [error] = read_jsonl(directory / "errors.jsonl")
    assert "trace" in error["error"]
    [transcript] = read_jsonl(directory / "transcripts.jsonl")
    assert transcript["steps"][-1]["type"] == "error"
