"""`python -m groundtruth.runner --models claude [--questions PATH]` prints the run ID."""

import subprocess
import sys

import pytest
from runner_fixtures import ROOT
from runner_fakes import Fail, read_jsonl, run_dir

from groundtruth.runner import __main__ as cli
from groundtruth.runner import _run


@pytest.fixture
def wired(harness, monkeypatch):
    monkeypatch.setattr(_run, "default_deps", harness.deps)
    return harness


def test_prints_the_run_id(wired, capsys):
    assert cli.main(["--models", "claude", "--questions", str(wired.bank)]) == 0
    assert capsys.readouterr().out == "2026-12-17\n"


def test_accepts_several_models_and_comma_lists(wired, capsys):
    assert cli.main(["--models", "claude,gpt", "ollama", "--questions", str(wired.bank), "--max-workers", "2"]) == 0
    run_id = capsys.readouterr().out.strip()
    answers = read_jsonl(run_dir(run_id) / "answers.jsonl")
    assert {a["model_id"] for a in answers} == {"claude", "gpt", "ollama"}


def test_default_bank_is_the_generated_one(wired, capsys, project):
    target = project.root / "questions/generated/questions.jsonl"
    target.parent.mkdir(parents=True)
    target.write_bytes(wired.bank.read_bytes())

    assert cli.main(["--models", "claude"]) == 0
    assert capsys.readouterr().out == "2026-12-17\n"


def test_refusals_exit_2_without_a_run(wired, capsys):
    assert cli.main(["--models", "mystery", "--questions", str(wired.bank)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "mystery" in captured.err


def test_incomplete_runs_exit_1_and_name_the_run(wired, capsys):
    wired.servers["anthropic"].plan = lambda question, turn, enabled: Fail(401)

    assert cli.main(["--models", "claude", "--questions", str(wired.bank)]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "2026-12-17" in captured.err


def test_help_runs_as_a_module():
    result = subprocess.run(
        [sys.executable, "-m", "groundtruth.runner", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "src")},
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "--models" in result.stdout and "--questions" in result.stdout
