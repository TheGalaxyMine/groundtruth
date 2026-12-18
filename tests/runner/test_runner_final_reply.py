"""A final turn without text after the tool budget gets one plain reminder, on every provider."""

import json

import pytest
from runner_fakes import Final, ModelServer, Tools, read_jsonl, reply, run_dir
from runner_fixtures import QUESTIONS, write_bank

REMINDER = "You have used your tool budget. Do not call any tools. Reply now with only the final JSON object."
ASKED = {"type": "error", "message": "final reply missing; asked once more"}
PROVIDERS = {"anthropic": "claude", "openai": "gpt", "google": "gemini", "ollama": "ollama"}


def one_question(harness, project):
    harness.bank = write_bank(project.root / "bank/one.jsonl", QUESTIONS[:1])


def budget_then(*finals):
    """Use all 20 calls, then answer each tools-disabled request with the next scripted reply."""
    disabled = []

    def plan(question, turn, tools_enabled):
        if tools_enabled:
            return Tools([("run_query", {"sql": f"SELECT {turn}"})])
        disabled.append(turn)
        return finals[min(len(disabled), len(finals)) - 1]

    plan.disabled = disabled
    return plan


def answer_of(run_id):
    [answer] = read_jsonl(run_dir(run_id) / "answers.jsonl")
    [transcript] = read_jsonl(run_dir(run_id) / "transcripts.jsonl")
    return answer, transcript["steps"]


def gemini_history_is_valid(contents):
    """Roles alternate, every function call is answered in the next turn, signatures are kept."""
    roles = [content["role"] for content in contents]
    assert all(a != b for a, b in zip(roles, roles[1:])), roles
    for index, content in enumerate(contents):
        calls = [part for part in content["parts"] if "functionCall" in part]
        if content["role"] == "model" and calls:
            assert all(part.get("thoughtSignature") or part.get("thought_signature") for part in calls)
            answers = [part for part in contents[index + 1]["parts"] if "functionResponse" in part]
            assert [a["functionResponse"]["name"] for a in answers] == [c["functionCall"]["name"] for c in calls]


def anthropic_history_is_valid(messages):
    roles = [message["role"] for message in messages]
    assert all(a != b for a, b in zip(roles, roles[1:])), roles
    for index, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        uses = [block["id"] for block in message["content"] if block["type"] == "tool_use"]
        if uses:
            following = messages[index + 1]["content"]
            kinds = [block["type"] for block in following]
            # tool_result blocks first, any text after them
            assert kinds == sorted(kinds, key=lambda kind: kind != "tool_result")
            assert [b["tool_use_id"] for b in following if b["type"] == "tool_result"] == uses


def openai_history_is_valid(items):
    calls = [item["call_id"] for item in items if item.get("type") == "function_call"]
    outputs = [item["call_id"] for item in items if item.get("type") == "function_call_output"]
    assert calls == outputs


@pytest.mark.parametrize("provider", list(PROVIDERS))
def test_a_function_call_instead_of_a_final_reply_gets_one_reminder(harness, project, provider):
    one_question(harness, project)
    plan = budget_then(Tools([("run_query", {"sql": "SELECT 'one more'"})]), Final(reply("9.68%", "3 of 31 days")))
    harness.servers[provider].plan = plan

    run_id = harness.run([PROVIDERS[provider]])

    answer, steps = answer_of(run_id)
    assert (answer["final_answer"], answer["explanation"]) == ("9.68%", "3 of 31 days")
    assert answer["tool_calls"] == 20  # neither ignored call reached the server
    assert len(plan.disabled) == 2
    # 20 tool turns and two final requests, all counted.
    assert answer["tokens_in"] == sum(ModelServer.usage(turn)[0] for turn in range(20)) + sum(
        ModelServer.usage(turn)[0] for turn in plan.disabled
    )
    tail = steps[-3:]
    assert tail[0] == {"type": "error", "message": "Ignored 1 tool call(s) requested with tools disabled"}
    assert tail[1] == ASKED
    assert tail[2]["type"] == "assistant"
    assert read_jsonl(run_dir(run_id) / "errors.jsonl") == []

    last = harness.servers[provider].requests[-1]
    if provider == "anthropic":
        assert last["tool_choice"] == {"type": "none"}
        anthropic_history_is_valid(last["messages"])
        assert last["messages"][-1]["content"][-1] == {"type": "text", "text": REMINDER}
        assert last["messages"][-1]["content"][0]["is_error"] is True
    elif provider == "openai":
        assert last["tool_choice"] == "none"
        openai_history_is_valid(last["input"])
        assert last["input"][-1] == {"role": "user", "content": REMINDER}
    elif provider == "google":
        assert last["toolConfig"]["functionCallingConfig"]["mode"] == "NONE"
        gemini_history_is_valid(last["contents"])
        final_user = last["contents"][-1]
        assert final_user["role"] == "user"
        assert [list(part) for part in final_user["parts"]] == [["functionResponse"], ["text"]]
        assert final_user["parts"][0]["functionResponse"]["response"]["error"].startswith("Not run")
        assert final_user["parts"][1]["text"] == REMINDER
    else:
        assert "tools" not in last
        assert last["messages"][-2]["role"] == "tool" and last["messages"][-2]["content"].startswith("Error: Not run")
        assert last["messages"][-1] == {"role": "user", "content": REMINDER}


@pytest.mark.parametrize("provider", list(PROVIDERS))
def test_an_empty_final_reply_gets_one_reminder(harness, project, provider):
    one_question(harness, project)
    plan = budget_then(Final(""), Final(reply("9.68%", "3 of 31 days")))
    harness.servers[provider].plan = plan

    run_id = harness.run([PROVIDERS[provider]])

    answer, steps = answer_of(run_id)
    assert answer["final_answer"] == "9.68%"
    assert steps[-2:] == [ASKED, steps[-1]] and steps[-1]["type"] == "assistant"
    last = harness.servers[provider].requests[-1]
    if provider == "anthropic":
        anthropic_history_is_valid(last["messages"])
        assert REMINDER in json.dumps(last["messages"][-1])
    elif provider == "google":
        gemini_history_is_valid(last["contents"])
        assert last["contents"][-1]["parts"][-1] == {"text": REMINDER}
    elif provider == "openai":
        openai_history_is_valid(last["input"])
        assert last["input"][-1] == {"role": "user", "content": REMINDER}
    else:
        assert last["messages"][-1] == {"role": "user", "content": REMINDER}


@pytest.mark.parametrize("provider", list(PROVIDERS))
def test_a_second_empty_reply_keeps_the_empty_answer(harness, project, provider):
    one_question(harness, project)
    plan = budget_then(Tools([("run_query", {"sql": "SELECT 'again'"})]))
    harness.servers[provider].plan = plan

    run_id = harness.run([PROVIDERS[provider]])

    answer, steps = answer_of(run_id)
    assert (answer["final_answer"], answer["explanation"]) == ("", "")
    assert len(plan.disabled) == 2  # asked once more, never a third time
    assert len(harness.servers[provider].requests) == 22
    assert steps.count(ASKED) == 1
    assert steps[-1] == {"type": "error", "message": "Ignored 1 tool call(s) requested with tools disabled"}
    assert answer["tokens_out"] == sum(ModelServer.usage(turn)[1] for turn in range(20)) + sum(
        ModelServer.usage(turn)[1] for turn in plan.disabled
    )
    assert read_jsonl(run_dir(run_id) / "errors.jsonl") == []


def test_a_final_reply_with_text_is_not_asked_again(harness, project):
    one_question(harness, project)
    plan = budget_then(Final(reply("9.68%", "3 of 31 days")))
    harness.servers["google"].plan = plan

    run_id = harness.run(["gemini"])

    _, steps = answer_of(run_id)
    assert len(plan.disabled) == 1
    assert ASKED not in steps


def test_an_empty_reply_while_tools_are_enabled_is_not_asked_again(harness, project):
    one_question(harness, project)
    harness.servers["google"].plan = lambda question, turn, enabled: Final("")

    run_id = harness.run(["gemini"])

    answer, steps = answer_of(run_id)
    assert answer["final_answer"] == "" and ASKED not in steps
    assert len(harness.servers["google"].requests) == 1
