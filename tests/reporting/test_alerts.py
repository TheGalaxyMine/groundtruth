"""alert_if_drop(run_id): compare each model with its previous completed clean run."""

import io
import json
import urllib.error

import pytest
from reporting_helpers import bank_of, check_report, outcomes, read_jsonl

from groundtruth.reporting import (
    Alert,
    AlertDeliveryError,
    FileDestination,
    GitHubIssueDestination,
    ReportingError,
    alert_if_drop,
    check_failure_alert,
    export,
    load_settings,
    make_destination,
)

BANK = bank_of(20)
OLD_MISSES = {f"q-{n:04d}": "Misread question" for n in range(1, 5)}  # 16 of 20 correct


def run_with(project, run_id, wrong, model_id="gemini", **write):
    rows = outcomes(run_id, BANK, model_id, wrong=wrong)
    project.write_run(run_id, rows, bank=BANK, **write)
    export(run_id)


def test_first_run_has_no_baseline_and_sends_nothing(project, destination):
    run_with(project, "2026-12-17", OLD_MISSES)
    assert alert_if_drop("2026-12-17", destination=destination) is False
    assert destination.alerts == []


def test_unchanged_accuracy_sends_nothing(project, destination):
    run_with(project, "2026-12-17", OLD_MISSES)
    run_with(project, "2026-12-18", OLD_MISSES)
    assert alert_if_drop("2026-12-18", destination=destination) is False
    assert destination.alerts == []


def test_a_drop_equal_to_the_margin_sends_nothing(project, destination):
    # 0.80 - 0.75 is 0.05000000000000004 in floating point; the comparison must be exact.
    run_with(project, "2026-12-17", OLD_MISSES)
    run_with(project, "2026-12-18", {**OLD_MISSES, "q-0005": "Wrong metric"})
    assert alert_if_drop("2026-12-18", destination=destination) is False
    assert destination.alerts == []


def test_a_greater_drop_names_the_model_drop_and_most_common_new_label(project, destination):
    run_with(project, "2026-12-17", OLD_MISSES)
    run_with(project, "2026-12-18", {**OLD_MISSES, "q-0005": "Wrong metric", "q-0006": "Wrong metric"})
    assert alert_if_drop("2026-12-18", destination=destination) is True
    (alert,) = destination.alerts
    assert alert.kind == "accuracy_drop"
    assert alert.run_id == "2026-12-18"
    assert "Accuracy drop" in alert.title and "2026-12-18" in alert.title
    (model,) = alert.details["models"]
    assert model["model_id"] == "gemini"
    assert model["previous_run_id"] == "2026-12-17"
    assert model["accuracy_before"] == pytest.approx(0.8)
    assert model["accuracy_after"] == pytest.approx(0.7)
    assert model["drop"] == pytest.approx(0.1)
    # Old misses repeat as Misread question; the new misses are Wrong metric.
    assert model["most_common_new_failure_label"] == "Wrong metric"
    assert model["new_failures"] == 2
    assert alert.details["margin"] == 0.05
    for text in ("gemini", "80.0%", "70.0%", "10.0 points", "Wrong metric", "2026-12-17"):
        assert text in alert.body


def test_only_models_that_dropped_are_named(project, destination):
    rows = outcomes("2026-12-17", BANK, "gemini", wrong=OLD_MISSES) + outcomes("2026-12-17", BANK, "claude")
    project.write_run("2026-12-17", rows, bank=BANK, models=("gemini", "claude"))
    export("2026-12-17")
    worse = {f"q-{n:04d}": "Bad query logic" for n in range(1, 4)}  # claude 100% -> 85%
    rows = outcomes("2026-12-18", BANK, "gemini", wrong=OLD_MISSES) + outcomes("2026-12-18", BANK, "claude",
                                                                                 wrong=worse)
    project.write_run("2026-12-18", rows, bank=BANK, models=("gemini", "claude"))
    export("2026-12-18")
    assert alert_if_drop("2026-12-18", destination=destination) is True
    (alert,) = destination.alerts
    assert [m["model_id"] for m in alert.details["models"]] == ["claude"]
    assert alert.details["models"][0]["most_common_new_failure_label"] == "Bad query logic"


def test_a_model_new_to_the_run_has_no_baseline(project, destination):
    run_with(project, "2026-12-17", {}, model_id="claude", models=("claude",))
    run_with(project, "2026-12-18", {f"q-{n:04d}": "Wrong metric" for n in range(1, 11)})
    assert alert_if_drop("2026-12-18", destination=destination) is False


def test_a_run_on_a_different_bank_has_no_baseline(project, destination):
    run_with(project, "2026-12-17", {})
    other = bank_of(20, metric_id="stockout_rate")
    rows = outcomes("2026-12-18", other, wrong={f"q-{n:04d}": "Wrong metric" for n in range(1, 11)})
    project.write_run("2026-12-18", rows, bank=other)
    export("2026-12-18")
    assert alert_if_drop("2026-12-18", destination=destination) is False
    assert project.scorecard("2026-12-18")["previous_run_id"] is None
    # A later run on the first bank still compares with the first run.
    run_with(project, "2026-12-19", {f"q-{n:04d}": "Wrong metric" for n in range(1, 11)})
    assert alert_if_drop("2026-12-19", destination=destination) is True
    assert destination.alerts[0].details["models"][0]["previous_run_id"] == "2026-12-17"


def test_comparison_uses_the_previous_clean_run_not_an_experiment(project, destination):
    run_with(project, "2026-12-17", OLD_MISSES)
    broken = {f"q-{n:04d}": "Wrong metric" for n in range(1, 11)}
    run_with(project, "2026-12-18", broken, experiment={"kind": "regression", "metric_id": "order_fill_rate"})
    run_with(project, "2026-12-19", broken, dataset="planted_bugs")
    # The regression demo alerts against the clean baseline and says it is an experiment.
    assert alert_if_drop("2026-12-18", destination=destination) is True
    alert = destination.alerts[-1]
    assert alert.details["run_kind"] == "regression_experiment"
    assert alert.details["broken_metric"] == "order_fill_rate"
    assert "regression experiment" in alert.title
    assert "order_fill_rate" in alert.body
    # The next clean run is compared with the last clean baseline, so it does not alert.
    run_with(project, "2026-12-20", OLD_MISSES)
    assert alert_if_drop("2026-12-20", destination=destination) is False
    assert len(destination.alerts) == 1


def test_most_common_new_label_ties_follow_the_taxonomy_order(project, destination):
    run_with(project, "2026-12-17", {})
    run_with(project, "2026-12-18", {"q-0001": "Bad data", "q-0002": "Made-up field"})
    assert alert_if_drop("2026-12-18", destination=destination) is True
    assert destination.alerts[0].details["models"][0]["most_common_new_failure_label"] == "Made-up field"


def test_margin_comes_from_the_settings_file(project, destination, monkeypatch):
    run_with(project, "2026-12-17", OLD_MISSES)
    run_with(project, "2026-12-18", {**OLD_MISSES, "q-0005": "Wrong metric", "q-0006": "Wrong metric"})
    project.write_settings("alert:\n  margin: 0.2\n")
    assert alert_if_drop("2026-12-18", destination=destination) is False
    override = project.write_settings("alert:\n  margin: 0.01\n", path="elsewhere/reporting.yaml")
    monkeypatch.setenv("GROUNDTRUTH_REPORTING_CONFIG", str(override))
    assert alert_if_drop("2026-12-18", destination=destination) is True


def test_an_unexported_run_is_an_error(project, destination):
    with pytest.raises(ReportingError, match="export"):
        alert_if_drop("2026-12-18", destination=destination)
    run_with(project, "2026-12-17", {})
    with pytest.raises(ReportingError, match="export"):
        alert_if_drop("2026-12-18", destination=destination)


def test_default_destination_writes_the_alert_file_outside_github(project, capsys):
    run_with(project, "2026-12-17", {})
    run_with(project, "2026-12-18", {f"q-{n:04d}": "Wrong metric" for n in range(1, 5)})
    assert alert_if_drop("2026-12-18") is True
    (record,) = read_jsonl(project.root / "results/alerts.jsonl")
    assert record["kind"] == "accuracy_drop"
    assert record["run_id"] == "2026-12-18"
    assert record["details"]["models"][0]["model_id"] == "gemini"
    assert "GitHub" in capsys.readouterr().err


# Settings


def test_settings_defaults_without_a_file(project):
    settings = load_settings()
    assert settings.margin == 0.05
    assert settings.destination == "github_issue"
    assert str(settings.alert_file) == "results/alerts.jsonl"
    assert settings.nightly_models == ("gemini",)
    assert settings.results_branch == "nightly-results"


def test_settings_file_overrides_part_of_the_defaults(project):
    project.write_settings(
        "alert:\n  destination: file\n  file: results/other.jsonl\n"
        "nightly:\n  models: [gemini, claude]\n  results_branch: history\n"
    )
    settings = load_settings()
    assert settings.margin == 0.05
    assert settings.destination == "file"
    assert str(settings.alert_file) == "results/other.jsonl"
    assert settings.nightly_models == ("gemini", "claude")
    assert settings.results_branch == "history"


@pytest.mark.parametrize(
    "text",
    [
        "alert:\n  margin: -0.1\n",
        "alert:\n  margin: true\n",
        "alert:\n  margin: 1.5\n",
        "alert:\n  destination: slack\n",
        "alert:\n  file: ''\n",
        "nightly:\n  models: []\n",
        "nightly:\n  models: gemini\n",
        "nightly:\n  results_branch: 'bad branch'\n",
        "nightly:\n  results_branch: main\n",
        "alert: [1, 2]\n",
        "unknown: 1\n",
    ],
)
def test_invalid_settings_are_refused(project, text):
    project.write_settings(text)
    with pytest.raises(ReportingError, match="reporting.yaml"):
        load_settings()


# Destinations


def make_alert(body="Model gemini dropped 10.0 points."):
    return Alert(kind="accuracy_drop", run_id="2026-12-18", title="Accuracy drop: run 2026-12-18", body=body,
                 details={"models": [{"model_id": "gemini"}]})


def test_file_destination_appends_one_json_line_per_alert(project):
    path = project.root / "results/nested/alerts.jsonl"
    destination = FileDestination(path)
    assert destination.send(make_alert()) == str(path)
    destination.send(make_alert("Second."))
    records = read_jsonl(path)
    assert [r["body"] for r in records] == ["Model gemini dropped 10.0 points.", "Second."]
    assert set(records[0]) == {"kind", "run_id", "title", "body", "details", "created_at"}
    assert records[0]["created_at"].endswith("+00:00")


class FakeOpener:
    def __init__(self, response=None, error=None):
        self.requests = []
        self.response = response or {"html_url": "https://github.com/owner/repo/issues/7", "number": 7}
        self.error = error

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        if self.error:
            raise self.error
        return io.BytesIO(json.dumps(self.response).encode())


TOKEN = "ghs_FAKE_TOKEN_123456"


def test_github_destination_opens_one_issue_through_the_rest_api(project):
    opener = FakeOpener()
    destination = GitHubIssueDestination(
        "owner/repo", TOKEN, fallback=FileDestination(project.root / "results/alerts.jsonl"), opener=opener
    )
    assert destination.send(make_alert()) == "https://github.com/owner/repo/issues/7"
    ((request, timeout),) = opener.requests
    assert request.full_url == "https://api.github.com/repos/owner/repo/issues"
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == f"Bearer {TOKEN}"
    assert request.get_header("Accept") == "application/vnd.github+json"
    assert timeout > 0
    payload = json.loads(request.data)
    assert payload == {"title": "Accuracy drop: run 2026-12-18", "body": "Model gemini dropped 10.0 points."}
    assert not (project.root / "results/alerts.jsonl").exists()


def test_github_failure_falls_back_to_the_file_and_is_reported(project):
    error = urllib.error.HTTPError("https://api.github.com/repos/owner/repo/issues", 403, "Forbidden", {}, None)
    destination = GitHubIssueDestination(
        "owner/repo", TOKEN, fallback=FileDestination(project.root / "results/alerts.jsonl"),
        opener=FakeOpener(error=error),
    )
    with pytest.raises(AlertDeliveryError, match="403") as raised:
        destination.send(make_alert())
    assert TOKEN not in str(raised.value)
    (record,) = read_jsonl(project.root / "results/alerts.jsonl")
    assert record["title"] == "Accuracy drop: run 2026-12-18"


def test_credentials_never_reach_an_alert(project, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-SECRET-GEMINI")
    environ = {"GITHUB_ACTIONS": "true", "GITHUB_TOKEN": TOKEN, "GITHUB_REPOSITORY": "owner/repo",
               "GEMINI_API_KEY": "AIza-SECRET-GEMINI"}
    opener = FakeOpener()
    destination = make_destination(load_settings(), environ, opener=opener, err=io.StringIO())
    leaky = make_alert(body=f"Error: key AIza-SECRET-GEMINI and token {TOKEN} were in a message.")
    destination.send(leaky)
    payload = json.loads(opener.requests[0][0].data)
    assert "AIza-SECRET-GEMINI" not in json.dumps(payload) and TOKEN not in json.dumps(payload)
    assert "[redacted]" in payload["body"]

    file_destination = make_destination(load_settings(), {**environ, "GITHUB_ACTIONS": ""}, err=io.StringIO())
    file_destination.send(leaky)
    text = (project.root / "results/alerts.jsonl").read_text()
    assert "AIza-SECRET-GEMINI" not in text and TOKEN not in text


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "owner/repo"},
        {"GITHUB_ACTIONS": "true", "GITHUB_TOKEN": TOKEN},
        {"GITHUB_TOKEN": TOKEN, "GITHUB_REPOSITORY": "owner/repo"},
    ],
)
def test_github_destination_falls_back_to_the_file_outside_actions_or_without_a_token(project, environ):
    err = io.StringIO()
    destination = make_destination(load_settings(), environ, err=err)
    assert isinstance(destination, FileDestination)
    assert destination.path == project.root / "results/alerts.jsonl"
    assert "results/alerts.jsonl" in err.getvalue()
    assert TOKEN not in err.getvalue()


def test_destination_choice_follows_the_settings(project):
    environ = {"GITHUB_ACTIONS": "true", "GITHUB_TOKEN": TOKEN, "GITHUB_REPOSITORY": "owner/repo",
               "GITHUB_API_URL": "https://ghe.example.invalid/api/v3"}
    destination = make_destination(load_settings(), environ, err=io.StringIO())
    assert isinstance(destination, GitHubIssueDestination)
    assert destination.api_url == "https://ghe.example.invalid/api/v3"
    project.write_settings("alert:\n  destination: file\n")
    assert isinstance(make_destination(load_settings(), environ, err=io.StringIO()), FileDestination)


def test_alerts_link_to_the_workflow_run_inside_actions(project):
    environ = {"GITHUB_ACTIONS": "true", "GITHUB_TOKEN": TOKEN, "GITHUB_REPOSITORY": "owner/repo",
               "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "99"}
    opener = FakeOpener()
    make_destination(load_settings(), environ, opener=opener, err=io.StringIO()).send(make_alert())
    body = json.loads(opener.requests[0][0].data)["body"]
    assert "https://github.com/owner/repo/actions/runs/99" in body


def test_check_failure_alert_lists_the_failing_checks():
    report = check_report({
        "duplicate_order_lines": ("order_lines", ["L1", "L2"]),
        "negative_on_hand": ("inventory_daily", ["2025-04-09|W01|P026"]),
    })
    alert = check_failure_alert(report, day="2026-12-19")
    assert alert.kind == "check_failure"
    assert alert.run_id is None
    assert "Data check failed" in alert.title and "2026-12-19" in alert.title
    assert "duplicate_order_lines" in alert.body and "negative_on_hand" in alert.body
    assert "missing_product_id" not in alert.body
    assert [c["check"] for c in alert.details["failed_checks"]] == ["duplicate_order_lines", "negative_on_hand"]
    assert alert.details["failed_checks"][0] == {"check": "duplicate_order_lines", "table": "order_lines",
                                                 "count": 2}
