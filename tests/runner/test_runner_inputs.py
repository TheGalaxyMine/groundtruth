"""Refuse to start on bad inputs, before any run directory or model call."""

import json
from pathlib import Path

import pytest
import yaml
from runner_fixtures import KEYS, QUESTIONS, write_bank, write_report
from runner_fakes import read_jsonl, run_dir

from groundtruth.runner import DataCheckError, MissingCredentialsError, ModelUnavailableError, UnknownModelError


def assert_nothing_started(harness):
    assert not Path("results").exists()
    assert harness.all_requests() == []
    assert harness.sessions.opened == []


def test_unknown_model_ids_fail_clearly(harness):
    with pytest.raises(UnknownModelError, match="mystery") as raised:
        harness.run(["claude", "mystery"])
    assert "claude, gpt, gemini, ollama" in str(raised.value)
    assert_nothing_started(harness)


@pytest.mark.parametrize("models", ["claude", [], ["claude", "claude"], [1]])
def test_model_selection_must_be_a_list_of_distinct_ids(harness, models):
    with pytest.raises((TypeError, ValueError)):
        harness.run(models)
    assert_nothing_started(harness)


def test_missing_credentials_fail_before_the_run(harness):
    del harness.environ["OPENAI_API_KEY"]
    harness.environ["GEMINI_API_KEY"] = "  "

    with pytest.raises(MissingCredentialsError) as raised:
        harness.run(["claude", "gpt", "gemini"])
    message = str(raised.value)
    assert "OPENAI_API_KEY" in message and "GEMINI_API_KEY" in message
    assert "ANTHROPIC_API_KEY" not in message
    assert KEYS["ANTHROPIC_API_KEY"] not in message
    assert_nothing_started(harness)


def test_only_selected_models_need_credentials_and_ollama_needs_none(harness):
    for name in KEYS:
        del harness.environ[name]

    run_id = harness.run(["ollama"])

    assert len(read_jsonl(run_dir(run_id) / "answers.jsonl")) == 3
    assert harness.keys_seen == {"ollama": None}
    # One preflight, then three turns for each of three questions.
    assert harness.servers["ollama"].urls == ["http://localhost:11434/api/tags"] + ["http://localhost:11434/api/chat"] * 9


def test_a_failed_check_report_stops_a_normal_run(harness, project):
    write_report(project.root, passed=False)

    with pytest.raises(DataCheckError, match="duplicate_order_lines"):
        harness.run(["claude"])
    assert_nothing_started(harness)


def test_a_missing_check_report_stops_the_run(harness, project):
    (project.root / "data/checks.json").unlink()

    with pytest.raises(DataCheckError, match="No check report"):
        harness.run(["claude"])
    assert_nothing_started(harness)


def test_the_report_is_found_through_datasets_yaml(harness, project):
    config = yaml.safe_load(Path("config/datasets.yaml").read_text())
    config["check_report"] = "reports/quality.json"
    Path("config/datasets.yaml").write_text(yaml.safe_dump(config))
    Path("reports").mkdir()
    (project.root / "data/checks.json").rename("reports/quality.json")

    run_id = harness.run(["claude"])

    assert (run_dir(run_id) / "checks.json").read_bytes() == Path("reports/quality.json").read_bytes()


def test_a_report_for_another_version_is_stale(harness, project):
    write_report(project.root, version="older-build")

    with pytest.raises(DataCheckError, match="older-build"):
        harness.run(["claude"])
    assert_nothing_started(harness)


def test_a_missing_database_stops_the_run(harness, project):
    (project.root / "data/groundtruth.duckdb").unlink()

    with pytest.raises(DataCheckError, match="database"):
        harness.run(["claude"])
    assert_nothing_started(harness)


def test_planted_experiment_keeps_the_clean_bank_and_the_damaged_report_apart(harness, project):
    write_report(project.root, dataset="planted_bugs", version="fixture-planted-v1", passed=False)
    planted_report = (project.root / "data/checks.json").read_bytes()

    run_id = harness.run(["claude"])

    directory = run_dir(run_id)
    run = json.loads((directory / "run.json").read_text())
    assert (run["dataset"], run["dataset_version"]) == ("planted_bugs", "fixture-planted-v1")
    assert run["status"] == "complete"
    assert (directory / "checks.json").read_bytes() == planted_report
    assert json.loads((directory / "checks.json").read_text())["passed"] is False
    assert (directory / "questions.jsonl").read_bytes() == project.bank.read_bytes()
    assert len(read_jsonl(directory / "answers.jsonl")) == 3


def test_missing_prompt_stops_the_run(harness, project):
    (project.root / "config/prompt.md").unlink()

    with pytest.raises(FileNotFoundError, match="prompt.md"):
        harness.run(["claude"])
    assert_nothing_started(harness)


def test_prompt_path_can_be_overridden(harness, project, monkeypatch):
    from groundtruth.runner import _config

    alternate = project.root / "fixtures/prompt-v2.md"
    alternate.parent.mkdir()
    alternate.write_text("Alternate instructions.\n")
    monkeypatch.setattr(_config, "PROMPT_PATH", alternate)

    run_id = harness.run(["claude"])

    assert {b["system"] for b in harness.servers["anthropic"].requests} == {"Alternate instructions.\n"}
    assert (run_dir(run_id) / "prompt.md").read_bytes() == alternate.read_bytes()


@pytest.mark.parametrize(
    "lines,message",
    [
        ([], "no questions"),
        (["not json"], "line 1"),
        (["[1, 2]"], "line 1"),
        ([json.dumps({"question_id": "a", "text": "x"}), ""], "line 2"),
        ([json.dumps({"question_id": "a", "text": "x"}), json.dumps({"question_id": "a", "text": "y"})], "Duplicate"),
        ([json.dumps({"question_id": "a\nb", "text": "x"})], "question_id"),
        ([json.dumps({"question_id": "a", "text": "  "})], "text"),
    ],
)
def test_bank_must_be_one_question_object_per_line(harness, project, lines, message):
    bank = project.root / "bank/bad.jsonl"
    bank.write_text("".join(line + "\n" for line in lines))

    with pytest.raises(ValueError, match=message):
        harness.run(["claude"], questions=bank)
    assert_nothing_started(harness)


def test_missing_bank_file_fails_before_the_run(harness, project):
    with pytest.raises(FileNotFoundError):
        harness.run(["claude"], questions=project.root / "bank/absent.jsonl")
    assert_nothing_started(harness)


@pytest.mark.parametrize("workers", [0, -1, 1.5, True])
def test_max_workers_must_be_a_positive_integer(harness, workers):
    with pytest.raises(ValueError):
        harness.run(["claude"], max_workers=workers)
    assert_nothing_started(harness)


def test_bank_without_trailing_newline_is_accepted(harness, project):
    bank = project.root / "bank/no-newline.jsonl"
    write_bank(bank, QUESTIONS[:1])
    bank.write_bytes(bank.read_bytes().rstrip(b"\n"))

    run_id = harness.run(["claude"], questions=bank)

    assert (run_dir(run_id) / "questions.jsonl").read_bytes() == bank.read_bytes()


def test_an_unreachable_ollama_stops_the_run_before_it_starts(harness):
    import urllib.error

    harness.servers["ollama"].tags_error = urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))

    with pytest.raises(ModelUnavailableError, match="not reachable"):
        harness.run(["claude", "ollama"])
    assert not Path("results").exists()
    assert harness.servers["anthropic"].requests == [] and harness.sessions.opened == []


def test_a_missing_ollama_tag_stops_the_run_before_it_starts(harness):
    harness.servers["ollama"].tags = []

    with pytest.raises(ModelUnavailableError, match="ollama pull qwen3:8b"):
        harness.run(["ollama"])
    assert_nothing_started(harness)


def test_hosted_only_runs_skip_the_ollama_preflight(harness):
    harness.run(["claude"])
    assert harness.servers["ollama"].urls == []
