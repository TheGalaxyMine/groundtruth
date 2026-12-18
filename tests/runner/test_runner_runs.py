"""Full runs over fake models: answers, privacy, saved evidence and run IDs."""

import hashlib
import json
from pathlib import Path

import pytest
from runner_fixtures import KEYS, NOW, PROMPT, QUESTIONS, SENTINELS, write_bank
from runner_fakes import DECLINE, HIDDEN, OLLAMA_DIGEST, TABLE_ANSWER, read_jsonl, run_dir

from groundtruth import runner

ANSWER_FIELDS = [
    "run_id",
    "question_id",
    "model_id",
    "final_answer",
    "explanation",
    "queries_run",
    "tool_calls",
    "tokens_in",
    "tokens_out",
    "seconds",
    "cost_usd",
]


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_two_models_three_questions_give_six_answers(harness):
    run_id = harness.run(["claude", "gpt"])

    assert run_id == "2026-12-17"
    answers = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert len(answers) == 6
    keys = {(a["run_id"], a["question_id"], a["model_id"]) for a in answers}
    assert keys == {(run_id, q["question_id"], m) for q in QUESTIONS for m in ("claude", "gpt")}
    for answer in answers:
        assert list(answer) == ANSWER_FIELDS
        assert answer["tool_calls"] == 2
        assert isinstance(answer["tokens_in"], int) and isinstance(answer["tokens_out"], int)

    by_key = {(a["question_id"], a["model_id"]): a for a in answers}
    assert by_key["q-sentinel-001", "claude"]["final_answer"] == "9.68%"
    assert by_key["q-sentinel-002", "gpt"]["final_answer"] == TABLE_ANSWER
    assert by_key["q-sentinel-003", "claude"]["final_answer"] == DECLINE

    run = json.loads((run_dir(run_id) / "run.json").read_text())
    assert run["status"] == "complete"
    assert run["completed_at"] is not None
    assert (run_dir(run_id) / "errors.jsonl").read_text() == ""


def test_every_model_sees_the_same_instructions_and_only_the_question_text(harness):
    harness.run(["claude", "gpt", "gemini", "ollama"])

    seen = {}
    for body in harness.servers["anthropic"].requests:
        seen.setdefault("claude", set()).add((body["system"], json.dumps(body["messages"][0])))
    for body in harness.servers["openai"].requests:
        seen.setdefault("gpt", set()).add((body["instructions"], json.dumps(body["input"][0])))
    for body in harness.servers["google"].requests:
        system = body["systemInstruction"]["parts"]
        seen.setdefault("gemini", set()).add((json.dumps(system), json.dumps(body["contents"][0])))
    for body in harness.servers["ollama"].requests:
        seen.setdefault("ollama", set()).add((json.dumps(body["messages"][0]), json.dumps(body["messages"][1])))

    texts = {q["text"] for q in QUESTIONS}
    for model, pairs in seen.items():
        instructions = {pair[0] for pair in pairs}
        assert len(instructions) == 1, model
        users = {pair[1] for pair in pairs}
        assert len(users) == len(QUESTIONS), model

    assert {b["system"] for b in harness.servers["anthropic"].requests} == {PROMPT}
    assert {b["instructions"] for b in harness.servers["openai"].requests} == {PROMPT}
    assert {b["systemInstruction"]["parts"][0]["text"] for b in harness.servers["google"].requests} == {PROMPT}
    assert {json.dumps(b["messages"][0]) for b in harness.servers["ollama"].requests} == {
        json.dumps({"role": "system", "content": PROMPT})
    }
    # The question text is the only user content.
    assert {b["messages"][0]["content"] for b in harness.servers["anthropic"].requests} == texts
    assert {b["input"][0]["content"] for b in harness.servers["openai"].requests} == texts
    assert {b["contents"][0]["parts"][0]["text"] for b in harness.servers["google"].requests} == texts
    assert {b["messages"][1]["content"] for b in harness.servers["ollama"].requests} == texts
    for body in harness.servers["anthropic"].requests:
        users = [m for m in body["messages"] if m["role"] == "user"]
        assert users[0] == {"role": "user", "content": body["messages"][0]["content"]}
        assert all(block["type"] == "tool_result" for m in users[1:] for block in m["content"])


def test_no_private_bank_field_or_key_reaches_any_model(harness):
    harness.run(["claude", "gpt", "gemini", "ollama"])

    payload = json.dumps(harness.all_requests(), ensure_ascii=False)
    assert payload  # sanity: the fakes saw traffic
    for sentinel in SENTINELS:
        assert sentinel not in payload, sentinel
    # Keys reach the client constructors and the auth headers only.
    assert harness.keys_seen == {
        "claude": KEYS["ANTHROPIC_API_KEY"],
        "gpt": KEYS["OPENAI_API_KEY"],
        "gemini": KEYS["GEMINI_API_KEY"],
        "ollama": None,
    }
    for header in harness.servers["ollama"].headers:
        assert not any(name.lower() == "authorization" for name in header)


def test_mcp_servers_get_session_ids_but_no_credentials(harness):
    run_id = harness.run(["claude", "ollama"])

    assert len(harness.sessions.opened) == 6
    for opened in harness.sessions.opened:
        env = opened["env"]
        run, question, model = opened["ids"]
        assert (env["GROUNDTRUTH_RUN_ID"], env["GROUNDTRUTH_QUESTION_ID"], env["GROUNDTRUTH_MODEL_ID"]) == (
            run_id,
            question,
            model,
        )
        assert env["PATH"] == "/usr/bin:/bin"
        for name in [*KEYS, "UNRELATED_SERVICE_TOKEN"]:
            assert name not in env
        assert not any(value in json.dumps(env) for value in KEYS.values())


def test_run_json_records_versions_hashes_and_limits(harness, project):
    run_id = harness.run(["claude", "gpt", "ollama"])

    directory = run_dir(run_id)
    run = json.loads((directory / "run.json").read_text())
    assert run["run_id"] == run_id
    assert run["started_at"] == NOW.isoformat()
    assert run["status"] == "complete" and run["completed_at"] == NOW.isoformat()
    assert run["dataset"] == "raw" and run["dataset_version"] == "fixture-raw-v1"
    assert run["prompt_version"] == sha256(project.root / "config/prompt.md")
    assert run["metrics_version"] == sha256(project.root / "config/metrics.yaml")
    assert run["questions_sha256"] == sha256(project.bank)
    assert run["limits"]["max_tool_calls"] == 20
    assert run["limits"]["busy_retries"] == 3 and run["limits"]["busy_retry_seconds"] == 2
    assert run["limits"]["provider_attempts"] == 5

    models = {m["id"]: m for m in run["models"]}
    assert list(models) == ["claude", "gpt", "ollama"]
    assert models["claude"]["model"] == "claude-sonnet-5-5"
    assert models["claude"]["input_usd_per_million"] == 3.0
    assert models["claude"]["resolved_versions"] == ["claude-sonnet-5-5-20261201"]
    assert models["gpt"]["resolved_versions"] == ["gpt-5.4-mini-2026-03-17"]
    assert models["ollama"]["resolved_versions"] == [f"qwen3:8b@sha256:{OLLAMA_DIGEST}"]
    assert "sk-" not in json.dumps(run)

    # Exact copies of the evidence.
    assert (directory / "questions.jsonl").read_bytes() == project.bank.read_bytes()
    assert (directory / "checks.json").read_bytes() == (project.root / "data/checks.json").read_bytes()
    assert (directory / "prompt.md").read_bytes() == (project.root / "config/prompt.md").read_bytes()


def test_transcripts_keep_visible_steps_and_drop_hidden_reasoning(harness):
    run_id = harness.run(["claude", "gpt", "gemini", "ollama"])

    transcripts = read_jsonl(run_dir(run_id) / "transcripts.jsonl")
    assert len(transcripts) == 12
    assert HIDDEN not in json.dumps(transcripts)
    record = next(t for t in transcripts if (t["question_id"], t["model_id"]) == ("q-sentinel-001", "claude"))
    assert list(record) == ["run_id", "question_id", "model_id", "steps"]
    kinds = [step["type"] for step in record["steps"]]
    assert kinds == ["assistant", "tool_call", "tool_call", "assistant"]
    first_call = record["steps"][1]
    assert first_call == {
        "type": "tool_call",
        "tool": "list_metrics",
        "input": {},
        "status": "ok",
        "output": first_call["output"],
        "truncated": False,
    }
    assert record["steps"][0] == {"type": "assistant", "text": "Checking the shared metrics."}


def test_repeat_runs_on_one_day_get_suffixes_and_never_overwrite(harness):
    first = harness.run(["claude"])
    before = {p.name: p.read_bytes() for p in run_dir(first).iterdir()}
    second = harness.run(["claude"])
    third = harness.run(["claude"])

    assert (first, second, third) == ("2026-12-17", "2026-12-17-02", "2026-12-17-03")
    assert {p.name: p.read_bytes() for p in run_dir(first).iterdir()} == before
    for run_id in (first, second, third):
        answers = read_jsonl(run_dir(run_id) / "answers.jsonl")
        assert {a["run_id"] for a in answers} == {run_id}
        assert len(answers) == 3
        assert (run_dir(run_id) / "questions.jsonl").read_bytes() == harness.bank.read_bytes()


def test_a_gap_in_the_suffixes_is_skipped_not_reused(harness):
    Path("results/runs/2026-12-17").mkdir(parents=True)
    Path("results/runs/2026-12-17-02").mkdir()
    (Path("results/runs/2026-12-17-02") / "keep.txt").write_text("prior evidence")

    assert harness.run(["claude"]) == "2026-12-17-03"
    assert (Path("results/runs/2026-12-17-02") / "keep.txt").read_text() == "prior evidence"


def test_answers_follow_bank_then_model_order_with_one_worker(harness):
    run_id = harness.run(["gpt", "claude"])

    answers = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert [(a["question_id"], a["model_id"]) for a in answers] == [
        (q["question_id"], m) for q in QUESTIONS for m in ("gpt", "claude")
    ]


def test_public_run_uses_the_default_dependencies(harness, monkeypatch):
    from groundtruth.runner import _run

    monkeypatch.setattr(_run, "default_deps", harness.deps)
    assert runner.run(["claude"], harness.bank) == "2026-12-17"
    with pytest.raises(TypeError):
        runner.run(["claude"], harness.bank, 2)  # max_workers is keyword-only


def test_parallel_workers_still_match_each_trace(harness):
    harness.sessions.decoys = True
    run_id = harness.run(["claude", "gpt", "ollama"], max_workers=4)

    answers = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert len(answers) == 9
    from runner_fakes import sql_for

    tags = {"claude": "claude", "gpt": "gpt", "ollama": "ollama"}
    text = {q["question_id"]: q["text"] for q in QUESTIONS}
    for answer in answers:
        assert answer["queries_run"] == [sql_for(text[answer["question_id"]], tags[answer["model_id"]])]
        assert answer["tool_calls"] == 2


def test_bank_with_a_unicode_line_separator_is_saved_exactly(harness, project):
    questions = [dict(QUESTIONS[0], text="Stockout rate for P009 at W01 in March 2025?")]
    bank = write_bank(project.root / "bank/unicode.jsonl", questions)

    run_id = harness.run(["claude"], questions=bank)

    assert (run_dir(run_id) / "questions.jsonl").read_bytes() == bank.read_bytes()
    assert harness.servers["anthropic"].requests[0]["messages"][0]["content"] == questions[0]["text"]
