"""python -m groundtruth.grader RUN_ID and --agreement RUN_ID."""

import json
import os
import subprocess
import sys

import pytest

from groundtruth.grader import __main__ as cli
from groundtruth.grader import _grade

from grader_helpers import ROOT, RUN_ID, STOCKOUT, StubJudge, answer, write_jsonl


@pytest.fixture
def stub_default_judge(monkeypatch):
    judge = StubJudge()
    monkeypatch.setattr(_grade, "ProviderJudge", lambda: judge)
    return judge


def test_cli_grades_and_prints_the_path(project, stub_default_judge, capsys):
    project.write_run([STOCKOUT], [answer()])
    assert cli.main([RUN_ID]) == 0
    out = capsys.readouterr().out.strip()
    assert out == str(project.run_dir() / "graded.jsonl")
    assert stub_default_judge.requests


def test_cli_agreement_prints_the_path(project, stub_default_judge, capsys):
    project.write_run([STOCKOUT], [answer()])
    cli.main([RUN_ID])
    capsys.readouterr()
    write_jsonl(project.run_dir() / "hand_labels.jsonl", [
        {"question_id": "q-0001", "model_id": "claude", "is_correct": True, "failure_label": None, "notes": ""},
    ])
    assert cli.main(["--agreement", RUN_ID]) == 0
    out = capsys.readouterr().out.strip()
    assert out == str(project.run_dir() / "agreement.json")
    assert json.loads((project.run_dir() / "agreement.json").read_text())["labeled"] == 1


def test_cli_reports_failures_on_stderr(project, stub_default_judge, capsys):
    project.write_run([STOCKOUT], [answer()], status="incomplete")
    assert cli.main([RUN_ID]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "complete" in captured.err


def test_module_entry_point(project):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        env.pop(name, None)
    done = subprocess.run(
        [sys.executable, "-m", "groundtruth.grader", "--help"],
        capture_output=True, text=True, env=env, cwd=project.root, check=False,
    )
    assert done.returncode == 0
    assert "--agreement" in done.stdout
    failed = subprocess.run(
        [sys.executable, "-m", "groundtruth.grader", "../escape"],
        capture_output=True, text=True, env=env, cwd=project.root, check=False,
    )
    assert failed.returncode == 1
    assert "run_id" in failed.stderr
