"""`python -m groundtruth.runner --models claude [--questions PATH]` prints the run ID."""

import os
import signal
import subprocess
import sys
import threading


import pytest
from runner_fixtures import ROOT
from runner_fakes import Fail, Final, read_jsonl, run_dir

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
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "--models" in result.stdout and "--questions" in result.stdout


def test_ctrl_c_exits_130_naming_the_run(wired, capsys):
    release = threading.Event()

    def claude(question, turn, enabled):
        os.kill(os.getpid(), signal.SIGINT)  # what Ctrl-C delivers
        release.wait(5)
        return Final("late")

    wired.servers["anthropic"].plan = claude
    try:
        code = cli.main(["--models", "claude", "--questions", str(wired.bank)])
    finally:
        release.set()

    assert code == 130
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "groundtruth.runner: Run 2026-12-17 interrupted\n"


def test_a_keyboard_interrupt_inside_a_question_exits_130(wired, capsys):
    def claude(question, turn, enabled):
        raise KeyboardInterrupt

    wired.servers["anthropic"].plan = claude

    assert cli.main(["--models", "claude", "--questions", str(wired.bank)]) == 130
    assert capsys.readouterr().err == "groundtruth.runner: Run 2026-12-17 interrupted\n"


def test_ctrl_c_before_a_run_starts_exits_130(wired, capsys, monkeypatch):
    def interrupted(path):
        raise KeyboardInterrupt

    monkeypatch.setattr(_run, "read_bank", interrupted)

    assert cli.main(["--models", "claude", "--questions", str(wired.bank)]) == 130
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "groundtruth.runner: interrupted before a run started\n"
    assert not (wired.bank.parent.parent / "results").exists()


def test_ctrl_c_in_a_real_process_prints_no_traceback(tmp_path):
    # A real SIGINT in a separate process, delivered during the first setup step,
    # must end with a one-line message and exit 130 rather than a traceback.
    script = (
        "import os, signal, sys, threading\n"
        "from groundtruth.runner import __main__ as cli\n"
        "from groundtruth.runner import _run\n"
        "def slow(*args, **kwargs):\n"
        "    os.kill(os.getpid(), signal.SIGINT)\n"
        "    threading.Event().wait(5)\n"
        "_run.load_models = slow\n"
        "sys.exit(cli.main(['--models', 'claude']))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
        timeout=60,
    )
    assert result.returncode == 130
    assert result.stdout == ""
    assert result.stderr == "groundtruth.runner: interrupted before a run started\n"
