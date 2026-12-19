"""python -m groundtruth.reporting export | alert | nightly."""

import os
import subprocess
import sys

import pytest
from reporting_helpers import ROOT, bank_of, outcomes, read_jsonl

from groundtruth.reporting import __main__ as cli


def run_cli(project, *args, env=None):
    environ = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": str(ROOT / "src"),
        **(env or {}),
    }
    return subprocess.run(
        [sys.executable, "-m", "groundtruth.reporting", *args],
        cwd=project.root, env=environ, capture_output=True, text=True,
    )


def test_export_and_alert_commands(project):
    bank = bank_of(10)
    project.write_run("2026-12-17", outcomes("2026-12-17", bank), bank=bank)
    project.write_run("2026-12-18", outcomes("2026-12-18", bank, wrong={"q-0001": "Wrong metric",
                                                                         "q-0002": "Wrong metric"}), bank=bank)
    result = run_cli(project, "export", "2026-12-17")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(project.root / "results/exports")
    assert run_cli(project, "export", "2026-12-18").returncode == 0

    result = run_cli(project, "alert", "2026-12-17")
    assert result.returncode == 0
    assert "No drop alert" in result.stdout
    result = run_cli(project, "alert", "2026-12-18")
    assert result.returncode == 0, result.stderr
    assert "Sent a drop alert" in result.stdout
    assert "results/alerts.jsonl" in result.stderr  # outside GitHub Actions the file is used
    (alert,) = read_jsonl(project.root / "results/alerts.jsonl")
    assert alert["details"]["models"][0]["most_common_new_failure_label"] == "Wrong metric"


def test_errors_exit_nonzero_with_a_message(project):
    result = run_cli(project, "export", "2026-12-17")
    assert result.returncode == 1
    assert "error:" in result.stderr
    result = run_cli(project, "alert", "not-a-run")
    assert result.returncode == 1
    assert "run_id" in result.stderr


class Recorder:
    def __init__(self, code=0):
        self.code = code
        self.calls = []

    def __call__(self, *, break_metric, local, environ):
        self.calls.append({"break_metric": break_metric, "local": local, "environ": dict(environ),
                           "os_token": os.environ.get("GITHUB_TOKEN")})
        return self.code


def test_nightly_command_hides_the_token_from_child_processes(project, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_SECRET")
    recorder = Recorder()
    assert cli.main(["nightly", "--break-metric", ""], nightly_job=recorder) == 0
    (call,) = recorder.calls
    assert call["break_metric"] is None
    assert call["local"] is False
    # The token reaches git and the issue destination, never the runner or MCP server environment.
    assert call["environ"]["GITHUB_TOKEN"] == "ghs_SECRET"
    assert call["os_token"] is None
    assert os.environ["GITHUB_TOKEN"] == "ghs_SECRET"


@pytest.mark.parametrize("code", [0, 1])
def test_nightly_command_returns_the_job_status(project, code):
    recorder = Recorder(code)
    assert cli.main(["nightly", "--break-metric", "order_fill_rate", "--local"], nightly_job=recorder) == code
    assert recorder.calls[0]["break_metric"] == "order_fill_rate"
    assert recorder.calls[0]["local"] is True


def test_help_lists_the_three_commands(project):
    result = run_cli(project, "--help")
    assert result.returncode == 0
    for command in ("export", "alert", "nightly"):
        assert command in result.stdout


def test_archive_command_writes_a_complete_run_archive(project):
    project.write_run("2026-12-18-04", outcomes("2026-12-18-04", bank_of(3), judge_id="gemini-judge"),
                      bank=bank_of(3))
    result = run_cli(project, "archive", "2026-12-18-04")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(project.root / "results/runs/2026-12-18-04.tar.gz")
    project.write_run("2026-12-19", status="incomplete")
    result = run_cli(project, "archive", "2026-12-19")
    assert result.returncode == 1
    assert "not complete" in result.stderr
    assert not (project.root / "results/runs/2026-12-19.tar.gz").exists()


def test_an_interrupted_nightly_exits_130(project, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_SECRET")

    def interrupted(**_):
        raise KeyboardInterrupt("stopped by signal 15")

    assert cli.main(["nightly"], nightly_job=interrupted) == 130
    assert os.environ["GITHUB_TOKEN"] == "ghs_SECRET"
