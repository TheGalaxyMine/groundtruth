"""The workflow files: a thin nightly job with a cost gate and the offline pull request suite."""

import re
import shutil
import subprocess

import pytest
import yaml
from reporting_helpers import ROOT

WORKFLOWS = ROOT / ".github/workflows"
PINNED = re.compile(r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")


def load(name):
    workflow = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    # YAML 1.1 reads the key `on` as the boolean true.
    workflow["on"] = workflow.pop(True, workflow.get("on"))
    return workflow


def steps(job):
    return job["steps"]


def uses(workflow):
    return [step["uses"] for job in workflow["jobs"].values() for step in steps(job) if "uses" in step]


def scripts(workflow):
    return [step["run"] for job in workflow["jobs"].values() for step in steps(job) if "run" in step]


@pytest.fixture(scope="module")
def nightly():
    return load("nightly.yml")


def test_nightly_runs_at_09_utc_and_on_demand_with_a_break_metric_input(nightly):
    triggers = nightly["on"]
    assert triggers["schedule"] == [{"cron": "0 9 * * *"}]
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"break_metric"}
    assert inputs["break_metric"]["required"] is False
    assert inputs["break_metric"]["type"] == "string"
    assert inputs["break_metric"]["default"] == ""


def test_nightly_permissions_pins_and_concurrency(nightly):
    assert nightly.get("permissions") == {}
    run = nightly["jobs"]["nightly"]
    assert run["permissions"] == {"contents": "write", "issues": "write"}
    assert nightly["jobs"]["gate"]["permissions"] == {}
    for action in uses(nightly):
        assert PINNED.match(action), action
    tests = load("tests.yml")
    assert set(uses(nightly)) <= set(uses(tests)), "reuse the SHAs already reviewed in tests.yml"
    assert nightly["concurrency"]["cancel-in-progress"] is False
    assert run["timeout-minutes"] >= 120


def test_nightly_is_thin_and_never_interpolates_inputs_into_scripts(nightly):
    run = nightly["jobs"]["nightly"]
    commands = "\n".join(scripts(nightly))
    assert "python -m groundtruth.reporting nightly" in commands
    for script in scripts(nightly):
        assert "${{" not in script, script
    main = next(step for step in steps(run) if "groundtruth.reporting nightly" in step.get("run", ""))
    # A manual run uses only its own input; the variable reaches Python, which applies it
    # only on a scheduled run on the date it names, and warns either way.
    assert main["env"]["BREAK_METRIC"] == "${{ inputs.break_metric }}"
    assert main["env"]["NIGHTLY_BREAK_METRIC"] == "${{ vars.NIGHTLY_BREAK_METRIC }}"
    assert "vars." not in main["env"]["BREAK_METRIC"]
    assert main["env"]["GEMINI_API_KEY"] == "${{ secrets.GEMINI_API_KEY }}"
    assert main["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert main["run"].strip() == 'python -m groundtruth.reporting nightly --break-metric="$BREAK_METRIC"'
    checkout = next(step for step in steps(run) if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["persist-credentials"] is False
    # Nothing in the job commits to main; history goes to the results branch from Python.
    assert "git push" not in commands and "git commit" not in commands


def test_the_nightly_job_runs_only_after_the_key_gate(nightly):
    run = nightly["jobs"]["nightly"]
    assert run["needs"] == "gate"
    assert run["if"] == "needs.gate.outputs.enabled == 'true'"
    gate = nightly["jobs"]["gate"]
    assert gate["outputs"]["enabled"] == "${{ steps.key.outputs.enabled }}"
    (step,) = steps(gate)
    assert step["id"] == "key"
    assert step["env"] == {"GEMINI_API_KEY": "${{ secrets.GEMINI_API_KEY }}"}


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(("key", "enabled"), [("", "false"), ("AIza-test", "true")])
def test_the_gate_ends_successfully_with_a_notice_when_the_key_is_absent(nightly, tmp_path, key, enabled):
    (step,) = steps(nightly["jobs"]["gate"])
    output = tmp_path / "github_output"
    output.write_text("")
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={"PATH": "/usr/bin:/bin", "GEMINI_API_KEY": key, "GITHUB_OUTPUT": str(output)},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text().strip() == f"enabled={enabled}"
    if enabled == "false":
        assert result.stdout.startswith("::notice::")
        assert "GEMINI_API_KEY" in result.stdout
    assert key == "" or key not in result.stdout + result.stderr


def test_tests_workflow_runs_the_offline_suite_on_pull_requests():
    tests = load("tests.yml")
    assert tests["on"] == "pull_request" or "pull_request" in tests["on"]
    assert tests["permissions"] == {"contents": "read"}
    commands = "\n".join(scripts(tests))
    assert "python -m pip install '.[test]'" in commands
    assert "python -m pytest" in commands
    text = (WORKFLOWS / "tests.yml").read_text(encoding="utf-8")
    assert "secrets." not in text  # no API keys, so the suite stays offline
    for action in uses(tests):
        assert PINNED.match(action), action
    (job,) = tests["jobs"].values()
    assert job["strategy"]["matrix"]["python-version"] == ["3.11", "3.12"]
