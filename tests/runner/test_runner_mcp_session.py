"""The MCP session: server environment, and a real stdio server over a checked database."""

import dataclasses
import json
import os
import shutil
import sys
from contextlib import chdir
from pathlib import Path

import anyio
import pytest
from runner_fixtures import KEYS, QUESTIONS, ROOT, write_bank
from runner_fakes import Final, Tools, read_jsonl, reply, run_dir

from groundtruth.data import load_dataset
from groundtruth.runner._errors import ToolServerError
from groundtruth.runner._mcp import CLIENT_NAME, open_stdio_session, server_environment

STOCKOUT = (
    "SELECT AVG(CASE WHEN on_hand_units = 0 THEN 1 ELSE 0 END) AS stockout_rate FROM inventory_daily"
    " WHERE product_id = 'P009' AND warehouse_id = 'W01'"
    " AND date >= DATE '2025-03-01' AND date < DATE '2025-04-01'"
)


def test_server_environment_drops_credentials_and_sets_the_session():
    environ = {
        "PATH": "/bin",
        "HOME": "/home/me",
        "PYTHONPATH": "/src",
        "ANTHROPIC_API_KEY": "a",
        "OPENAI_API_KEY": "b",
        "OPENAI_ORG_ID": "org",
        "GEMINI_API_KEY": "c",
        "GOOGLE_APPLICATION_CREDENTIALS": "/creds.json",
        "CUSTOM_PROVIDER_VAR": "d",
        "SOME_SERVICE_TOKEN": "e",
        "DB_PASSWORD": "f",
        "GROUNDTRUTH_RUN_ID": "1999-01-01",
        "GROUNDTRUTH_MODEL_ID": "stale",
    }

    env = server_environment(environ, "2026-12-17-02", "q-0001", "claude", frozenset({"CUSTOM_PROVIDER_VAR"}))

    assert env == {
        "PATH": "/bin",
        "HOME": "/home/me",
        "PYTHONPATH": "/src",
        "GROUNDTRUTH_RUN_ID": "2026-12-17-02",
        "GROUNDTRUTH_QUESTION_ID": "q-0001",
        "GROUNDTRUTH_MODEL_ID": "claude",
    }


@pytest.fixture(scope="session")
def checked_data(tmp_path_factory):
    """Build `raw` once through the data layer and require a passing report."""
    root = tmp_path_factory.mktemp("runner-checked")
    (root / "config").mkdir()
    shutil.copy2(ROOT / "config/datasets.yaml", root / "config")
    shutil.copytree(ROOT / "data/raw", root / "data/raw")
    with chdir(root):
        load_dataset("raw")
    assert json.loads((root / "data/checks.json").read_text())["passed"] is True
    return root / "data"


@pytest.fixture
def live(harness, project, checked_data):
    """Point the fixture project at the checked database and real config."""
    shutil.rmtree(project.root / "data")
    (project.root / "data").symlink_to(checked_data)
    shutil.copy2(ROOT / "config/datasets.yaml", project.root / "config/datasets.yaml")
    harness.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT / "src"), os.environ.get("PYTHONPATH")]))
    harness.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    return harness


def live_plan(question, turn, tools_enabled):
    if "stockout" in question:
        script = [
            Tools([("list_metrics", {}), ("get_metric", {"id": "stockout_rate"})]),
            Tools([("describe_table", {"table": "inventory_daily"}), ("run_query", {"sql": STOCKOUT})]),
            Tools([("run_query", {"sql": "DROP TABLE products"})]),
            Tools([("run_query", {"sql": STOCKOUT})]),
            Final(reply("9.68%", "P009 ended 3 of 31 March days at W01 with zero stock.")),
        ]
        return script[turn]
    if turn == 0:
        return Tools([("get_metric", {"id": "carrier_volume"})])
    return Final(reply("I cannot answer: the data has no carrier names.", "No carrier metric or column."))


def test_a_real_stdio_server_serves_every_question_and_model(live, project):
    live.bank = write_bank(project.root / "bank/live.jsonl", [QUESTIONS[0], QUESTIONS[2]])
    live.servers["anthropic"].plan = live_plan
    environments = []

    def capture(run_id, question_id, model_id, env):
        environments.append(env)
        return open_stdio_session(run_id, question_id, model_id, env)

    deps = dataclasses.replace(live.deps(), open_session=capture)
    from groundtruth.runner._run import execute

    run_id = execute(["claude"], live.bank, deps=deps)

    directory = run_dir(run_id)
    answers = {a["question_id"]: a for a in read_jsonl(directory / "answers.jsonl")}
    stockout = answers["q-sentinel-001"]
    assert stockout["queries_run"] == [STOCKOUT, "DROP TABLE products", STOCKOUT]
    assert stockout["tool_calls"] == 6
    assert stockout["final_answer"] == "9.68%"
    decline = answers["q-sentinel-003"]
    assert decline["queries_run"] == [] and decline["tool_calls"] == 1

    transcripts = {t["question_id"]: t for t in read_jsonl(directory / "transcripts.jsonl")}
    calls = [s for s in transcripts["q-sentinel-001"]["steps"] if s["type"] == "tool_call"]
    assert [(c["tool"], c["status"]) for c in calls] == [
        ("list_metrics", "ok"),
        ("get_metric", "ok"),
        ("describe_table", "ok"),
        ("run_query", "ok"),
        ("run_query", "error"),
        ("run_query", "ok"),
    ]
    result = json.loads(calls[3]["output"])
    assert result["columns"] == ["stockout_rate"]
    assert result["rows"][0][0] == pytest.approx(3 / 31)
    [unknown] = [s for s in transcripts["q-sentinel-003"]["steps"] if s["type"] == "tool_call"]
    assert unknown["status"] == "error" and "carrier_volume" in unknown["output"]

    trace = read_jsonl(directory / "tool_calls.jsonl")
    assert len(trace) == 7
    assert {t["agent"] for t in trace} == {CLIENT_NAME}
    assert {(t["run_id"], t["model_id"]) for t in trace} == {(run_id, "claude")}
    assert [t["question_id"] for t in trace] == ["q-sentinel-001"] * 6 + ["q-sentinel-003"]

    # The model saw exactly the server's four tools.
    tools = live.servers["anthropic"].requests[0]["tools"]
    assert [t["name"] for t in tools] == ["list_metrics", "get_metric", "describe_table", "run_query"]

    assert len(environments) == 2
    for env in environments:
        assert not set(KEYS) & set(env)
        assert env["GROUNDTRUTH_RUN_ID"] == run_id
    assert not Path(project.root / "results/mcp_calls.jsonl").exists()


def test_a_server_that_exits_at_startup_is_reported_with_its_reason(live, project):
    env = server_environment(live.environ, "not-a-date", "q", "m", frozenset())

    async def scenario():
        async with open_stdio_session("not-a-date", "q", "m", env):
            pytest.fail("the session should not open")

    with pytest.raises(ToolServerError, match="GROUNDTRUTH_RUN_ID") as raised:
        anyio.run(scenario)
    assert raised.value.fatal is True


def test_the_server_runs_with_the_current_interpreter(monkeypatch):
    from groundtruth.runner import _mcp

    parameters = _mcp.server_parameters({"PATH": "/bin"})
    assert parameters.command == sys.executable
    assert parameters.args == ["-m", "groundtruth.mcp_server"]
    assert parameters.cwd == str(Path.cwd())
    assert parameters.env == {"PATH": "/bin"}


def test_several_workers_share_real_servers_without_mixing_traces(live):
    from runner_fakes import sql_for

    deps = dataclasses.replace(live.deps(), open_session=open_stdio_session)
    from groundtruth.runner._run import execute

    run_id = execute(["claude", "gpt", "gemini", "ollama"], live.bank, deps=deps, max_workers=6)

    directory = run_dir(run_id)
    answers = read_jsonl(directory / "answers.jsonl")
    text = {q["question_id"]: q["text"] for q in QUESTIONS}
    assert len(answers) == 12
    for answer in answers:
        assert answer["queries_run"] == [sql_for(text[answer["question_id"]], answer["model_id"])]
        assert answer["tool_calls"] == 2
    assert read_jsonl(directory / "errors.jsonl") == []
    trace = read_jsonl(directory / "tool_calls.jsonl")
    assert len(trace) == 24
    assert {(t["question_id"], t["model_id"]) for t in trace} == {(a["question_id"], a["model_id"]) for a in answers}


def test_a_provider_failure_inside_a_real_session_keeps_its_trace(live, project):
    from groundtruth.runner import RunError
    from groundtruth.runner._run import execute
    from runner_fakes import Fail

    live.bank = write_bank(project.root / "bank/live.jsonl", [QUESTIONS[0], QUESTIONS[2]])

    def plan(question, turn, enabled):
        if "stockout" in question:
            return Tools([("run_query", {"sql": STOCKOUT})]) if turn == 0 else Fail(503, "unavailable")
        return Final(reply("I cannot answer: no carrier data.", "No carrier column."))

    live.servers["anthropic"].plan = plan
    deps = dataclasses.replace(live.deps(), open_session=open_stdio_session)

    with pytest.raises(RunError, match="1 of 2"):
        execute(["claude"], live.bank, deps=deps)

    directory = run_dir("2026-12-17")
    assert [a["question_id"] for a in read_jsonl(directory / "answers.jsonl")] == ["q-sentinel-003"]
    [error] = read_jsonl(directory / "errors.jsonl")
    assert error["question_id"] == "q-sentinel-001" and "503" in error["error"]
    [logged] = read_jsonl(directory / "tool_calls.jsonl")
    assert (logged["question_id"], logged["input"]) == ("q-sentinel-001", {"sql": STOCKOUT})
