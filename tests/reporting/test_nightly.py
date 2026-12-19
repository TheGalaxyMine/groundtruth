"""The nightly job: load and check, fixed bank, run, grade, export, compare and keep history."""

import csv
import io
import json
import os
import signal
import subprocess
import urllib.error
from datetime import date
from pathlib import Path

import pytest
from nightly_fakes import (
    CLEAN_SQL,
    NIGHTLY_BANK,
    Calls,
    FakeBank,
    FakeLoad,
    FakeRunner,
    clone_job,
    git,
    make_remote,
    sha256,
    stub_judge,
)
from reporting_helpers import BANK, ROOT, Project, outcomes, read_jsonl

from groundtruth import metrics
from groundtruth.grader import grade
from groundtruth.reporting import (
    FileDestination,
    GitHubIssueDestination,
    GitResultsBranch,
    LocalResults,
    NightlyDeps,
    ReportingError,
    _archive,
    _catalog,
    alert_if_drop,
    export,
    load_settings,
    nightly,
)
from groundtruth.reporting._export import rebuild_history

CATALOG = (ROOT / "config/metrics.yaml").read_bytes()


class RecordingResults:
    """A results store that remembers what would have been restored and published."""

    archived = True

    def __init__(self, restore_error=None):
        self.restored = 0
        self.published = []
        self.restore_error = restore_error

    def restore(self, root):
        self.restored += 1
        if self.restore_error:
            raise self.restore_error
        return False

    def publish(self, root, paths, message):
        self.published.append((list(paths), message))


def real_grade(run_id):
    return grade(run_id, judge=stub_judge, workers=1)


def make_deps(destination, results, *, calls=None, runner=None, load=None, bank=None, grader=None,
              day="2026-12-19", environ=None, committed=None):
    calls = Calls() if calls is None else calls
    out = io.StringIO()

    def graded(run_id):
        calls.append(("grade", run_id))
        return (grader or real_grade)(run_id)

    def exported(run_id):
        calls.append(("export", run_id))
        return export(run_id)

    def compared(run_id, *, destination):
        calls.append(("alert_if_drop", run_id))
        return alert_if_drop(run_id, destination=destination)

    def rebuilt(run_ids):
        calls.append(("rebuild", tuple(run_ids)))
        return rebuild_history(run_ids)

    deps = NightlyDeps(
        settings=load_settings(),
        destination=destination,
        results=results,
        load_dataset=load or FakeLoad(calls),
        build_testbank=bank or FakeBank(calls),
        run=runner or FakeRunner(calls, day),
        grade=graded,
        export=exported,
        alert_if_drop=compared,
        rebuild=rebuilt,
        committed_catalog=committed or (lambda: CATALOG),
        out=out,
        environ=environ or {},
        today=lambda: date.fromisoformat(day),
    )
    return deps, calls, out


def dim_run(text):
    return [(row["run_id"], row["kind"]) for row in csv.DictReader(io.StringIO(text))]


# Without git: the order of steps and the stops.


def test_a_clean_night_runs_every_step_in_order(project, destination):
    results = RecordingResults()
    deps, calls, out = make_deps(destination, results)
    assert nightly(deps=deps) == 0
    assert calls == [
        ("load_dataset", "raw"),
        ("rebuild", ()),
        ("build_testbank",),
        ("run", ("gemini",)),
        ("grade", "2026-12-19"),
        ("export", "2026-12-19"),
        ("alert_if_drop", "2026-12-19"),
    ]
    assert results.restored == 1
    ((paths, message),) = results.published
    # The database is rebuilt every night, so it is never published.
    assert set(paths) == {"results/exports", "results/scoreboard.csv", "results/runs/2026-12-19.tar.gz",
                          "results/runs/manifest.json", "results/bank"}
    assert "2026-12-19" in message
    assert destination.alerts == []
    assert "2026-12-19" in out.getvalue()


def test_a_failed_check_names_the_checks_and_stops_before_the_runner(project, destination):
    calls = Calls()
    load = FakeLoad(calls, failures={"duplicate_order_lines": ("order_lines", ["L1", "L2"]),
                                     "negative_on_hand": ("inventory_daily", ["2025-04-09|W01|P026"])})
    results = RecordingResults()
    deps, calls, _ = make_deps(destination, results, calls=calls, load=load)
    assert nightly(deps=deps) == 1
    assert calls == [("load_dataset", "raw")]
    (alert,) = destination.alerts
    assert alert.kind == "check_failure"
    assert "duplicate_order_lines" in alert.body and "negative_on_hand" in alert.body
    assert results.published == []
    assert not Path("results/runs").exists()


def test_every_configured_model_answers_the_same_fixed_bank(project, destination):
    project.write_settings("nightly:\n  models: [gemini, claude]\n")
    runner = FakeRunner(Calls(), "2026-12-19")
    deps, calls, _ = make_deps(destination, RecordingResults(), runner=runner)
    assert nightly(deps=deps) == 0
    (seen,) = runner.seen
    assert seen["models"] == ["gemini", "claude"]
    assert seen["questions"] == (project.root / "results/bank/questions.jsonl").resolve()
    meta = json.loads((project.root / "results/bank/bank.json").read_text())
    assert meta["questions_sha256"] == seen["bank_sha"] == sha256(Path(seen["questions"]).read_bytes())
    assert meta["metrics_version"] == sha256(CATALOG)
    assert meta["dataset_version"] == "mesquite-2025-v1"
    graded = read_jsonl(project.run_dir("2026-12-19") / "graded.jsonl")
    assert {(r["model_id"]) for r in graded} == {"gemini", "claude"}
    assert len(graded) == 2 * len(NIGHTLY_BANK)


def test_a_saved_bank_is_reused_and_never_follows_the_catalog(project, destination):
    deps, calls, _ = make_deps(destination, RecordingResults())
    assert nightly(deps=deps) == 0
    saved = (project.root / "results/bank/questions.jsonl").read_bytes()
    # The owner edits the catalog later; the key stays the one already verified.
    runner = FakeRunner(Calls(), "2026-12-20")
    deps, calls, _ = make_deps(destination, RecordingResults(), runner=runner, day="2026-12-20")
    assert nightly(deps=deps) == 0
    assert ("build_testbank",) not in calls
    assert ("rebuild", ("2026-12-19",)) in calls
    assert runner.seen[0]["bank_sha"] == sha256(saved)


def test_a_tampered_bank_stops_before_the_runner(project, destination):
    deps, _, _ = make_deps(destination, RecordingResults())
    assert nightly(deps=deps) == 0
    bank = project.root / "results/bank/questions.jsonl"
    bank.write_text(bank.read_text().replace("0.91", "0.99"), encoding="utf-8")
    deps, calls, _ = make_deps(destination, RecordingResults(), day="2026-12-20")
    assert nightly(deps=deps) == 1
    assert not any(step[0] == "run" for step in calls)
    assert destination.alerts[-1].kind == "nightly_failed"
    assert "bank" in destination.alerts[-1].body


def test_a_saved_bank_without_its_checksum_is_refused(project, destination):
    deps, _, _ = make_deps(destination, RecordingResults())
    assert nightly(deps=deps) == 0
    (project.root / "results/bank/bank.json").unlink()
    deps, calls, _ = make_deps(destination, RecordingResults(), day="2026-12-20")
    assert nightly(deps=deps) == 1
    assert not any(step[0] in ("run", "build_testbank") for step in calls)
    assert "has no results/bank/bank.json recording its SHA-256" in destination.alerts[-1].body


def test_a_new_bank_is_built_only_from_the_committed_catalog(project, destination):
    edited = CATALOG.replace(b"Share of product-warehouse-days", b"Portion of product-warehouse-days")
    (project.root / "config/metrics.yaml").write_bytes(edited)
    deps, calls, _ = make_deps(destination, RecordingResults())
    assert nightly(deps=deps) == 1
    assert not any(step[0] in ("build_testbank", "run") for step in calls)
    assert not (project.root / "results/bank").exists()
    assert "committed catalog" in destination.alerts[0].body


def test_the_committed_catalog_comes_from_git_head(tmp_path, git_env, monkeypatch):
    git(["init", "--initial-branch=main", tmp_path], git_env)
    (tmp_path / "config").mkdir()
    (tmp_path / "config/metrics.yaml").write_bytes(CATALOG)
    git(["-C", tmp_path, "add", "config/metrics.yaml"], git_env)
    git(["-C", tmp_path, "commit", "-m", "catalog"], git_env)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config/metrics.yaml").write_bytes(b"edited\n")
    assert _catalog.committed_catalog(git_env) == CATALOG
    monkeypatch.chdir(tmp_path.parent)
    with pytest.raises(ReportingError, match="committed"):
        _catalog.committed_catalog(git_env)


def test_a_restore_failure_stops_before_any_model_call(project, destination):
    results = RecordingResults(restore_error=ReportingError("could not reach origin"))
    deps, calls, _ = make_deps(destination, results)
    assert nightly(deps=deps) == 1
    assert calls == []
    (alert,) = destination.alerts
    assert alert.kind == "nightly_failed"
    assert "could not reach origin" in alert.body
    assert results.published == []


def test_a_damaged_history_stops_before_any_model_call(project, destination):
    deps, _, _ = make_deps(destination, RecordingResults())
    assert nightly(deps=deps) == 0
    (project.root / "results/runs/2026-12-19.tar.gz").write_bytes(b"not an archive")
    deps, calls, _ = make_deps(destination, RecordingResults(), day="2026-12-20")
    assert nightly(deps=deps) == 1
    assert calls == []
    assert "2026-12-19.tar.gz does not match its SHA-256" in destination.alerts[-1].body


def test_a_damaged_archive_listed_in_the_manifest_still_stops_before_any_model_call(project, destination):
    deps, _, _ = make_deps(destination, RecordingResults())
    assert nightly(deps=deps) == 0
    path = project.root / "results/runs/2026-12-19.tar.gz"
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0x10
    path.write_bytes(bytes(data))
    _archive._record(path.parent, path.name, bytes(data))
    deps, calls, _ = make_deps(destination, RecordingResults(), day="2026-12-20")
    assert nightly(deps=deps) == 1
    assert calls == []
    assert "2026-12-19.tar.gz" in destination.alerts[-1].body


# Size limits: never pay for a run that cannot be saved.


def test_the_job_stops_before_any_model_call_when_the_next_exports_would_be_too_large(project, monkeypatch):
    alerts = FileDestination(project.root / "results/alerts.jsonl")
    deps, _, _ = make_deps(alerts, RecordingResults())
    assert nightly(deps=deps) == 0
    size = (project.root / "results/exports/fact_answers.csv").stat().st_size
    monkeypatch.setattr(_archive, "STOP_FILE_BYTES", int(size * 1.5))
    results = RecordingResults()
    deps, calls, _ = make_deps(alerts, results, day="2026-12-20")
    assert nightly(deps=deps) == 1
    assert calls == [("load_dataset", "raw"), ("rebuild", ("2026-12-19",))]
    (record,) = read_jsonl(project.root / "results/alerts.jsonl")
    assert record["kind"] == "size_limit"
    assert "stopped at the size limit" in record["title"]
    (answers,) = [f for f in record["details"]["files"] if f["path"] == "results/exports/fact_answers.csv"]
    assert answers["bytes"] < _archive.STOP_FILE_BYTES < answers["projected_bytes"]
    assert "spent nothing" in record["body"]
    # Only the alert line is saved; history and baseline stay as they were.
    assert [paths for paths, _ in results.published] == [["results/alerts.jsonl"]]


def test_a_size_warning_is_sent_once_and_then_only_per_step(project, destination, monkeypatch):
    monkeypatch.setattr(_archive, "WARN_FILE_BYTES", 1_000)
    monkeypatch.setattr(_archive, "WARN_STEP_BYTES", 10**9)
    results = RecordingResults()
    deps, _, out = make_deps(destination, results, environ={"GITHUB_ACTIONS": "true"})
    assert nightly(deps=deps) == 0
    (alert,) = destination.alerts
    assert alert.kind == "size_warning"
    assert "results/exports/fact_kpi.csv" in alert.body and "results/exports/fact_answers.csv" in alert.body
    assert "::warning::results/exports/fact_kpi.csv is " in out.getvalue()
    assert "results/size_alerts.json" in results.published[0][0]
    state = json.loads((project.root / "results/size_alerts.json").read_text())
    assert state["results/exports/fact_kpi.csv"] == 0

    def announced(alert):
        return {f["path"] for f in alert.details["files"]}

    # Only files that pass the size for the first time are announced again, never the same file twice.
    deps, _, _ = make_deps(destination, RecordingResults(), day="2026-12-20")
    assert nightly(deps=deps) == 0
    first = announced(destination.alerts[0])
    later = [announced(a) for a in destination.alerts[1:]]
    assert all(not (paths & first) for paths in later)

    # With a 2 KB step, the growing answers file is announced again and the unchanged KPI file is not.
    monkeypatch.setattr(_archive, "WARN_STEP_BYTES", 2_000)
    sizes = dict(_archive.file_sizes(project.root, ["results/exports"]))
    (project.root / "results/size_alerts.json").write_text(json.dumps(
        {name: size // 2_000 * 2_000 for name, size in sizes.items()}
    ))
    count = len(destination.alerts)
    deps, _, _ = make_deps(destination, RecordingResults(), day="2026-12-21")
    assert nightly(deps=deps) == 0
    (again,) = destination.alerts[count:]
    after = (project.root / "results/exports/fact_answers.csv").stat().st_size
    assert after // 2_000 > sizes["results/exports/fact_answers.csv"] // 2_000  # it crossed a step
    assert "results/exports/fact_answers.csv" in announced(again)
    assert "results/exports/fact_kpi.csv" not in announced(again)


# Failure alerts reach the branch even when nothing else is saved.


def failing_export(run_id):
    raise RuntimeError("disk full")


@pytest.mark.parametrize(
    ("scenario", "kind"),
    [("grade", "grading_failed"), ("export", "export_failed"), ("check", "check_failure"),
     ("too_big", "publish_refused")],
)
def test_a_failure_alert_in_the_alert_file_is_saved_alone(project, monkeypatch, scenario, kind):
    alerts = FileDestination(project.root / "results/alerts.jsonl")
    results = RecordingResults()
    changes = {}
    if scenario == "grade":
        changes["grader"] = failing_export
    if scenario == "check":
        changes["load"] = FakeLoad(Calls(), failures={"negative_on_hand": ("inventory_daily", ["x"])})
    if scenario == "too_big":
        monkeypatch.setattr(_archive, "MAX_FILE_BYTES", 5_000)
    deps, _, _ = make_deps(alerts, results, **changes)
    if scenario == "export":
        deps.export = failing_export
    assert nightly(deps=deps) == 1
    (record,) = read_jsonl(project.root / "results/alerts.jsonl")
    assert record["kind"] == kind
    assert results.published == [(["results/alerts.jsonl"], results.published[0][1])]
    assert "history unchanged" in results.published[0][1]


def test_an_incomplete_run_saves_its_alert_with_its_archive(project):
    alerts = FileDestination(project.root / "results/alerts.jsonl")
    calls = Calls()
    results = RecordingResults()
    deps, _, _ = make_deps(alerts, results, calls=calls, runner=FakeRunner(calls, "2026-12-19", fail=True))
    assert nightly(deps=deps) == 1
    ((paths, _),) = results.published
    assert paths == ["results/runs/2026-12-19.incomplete.tar.gz", "results/runs/manifest.json",
                     "results/alerts.jsonl"]
    (record,) = read_jsonl(project.root / "results/alerts.jsonl")
    assert record["kind"] == "run_incomplete"


def test_an_incomplete_run_publishes_only_its_marked_archive(project, destination):
    calls = Calls()
    results = RecordingResults()
    deps, calls, _ = make_deps(destination, results, calls=calls, runner=FakeRunner(calls, "2026-12-19", fail=True))
    assert nightly(deps=deps) == 1
    assert not any(step[0] in ("grade", "export", "alert_if_drop") for step in calls)
    ((paths, message),) = results.published
    assert paths == ["results/runs/2026-12-19.incomplete.tar.gz", "results/runs/manifest.json"]
    assert "incomplete" in message
    assert json.loads((project.run_dir("2026-12-19") / "run.json").read_text())["status"] == "incomplete"
    (alert,) = destination.alerts
    assert alert.kind == "run_incomplete"
    assert alert.run_id == "2026-12-19"
    assert not (project.root / "results/groundtruth.duckdb").exists()


def test_an_incomplete_archive_is_never_a_baseline_even_if_its_run_claims_completion(project, destination):
    # A graded run with perfect answers on the fixed bank, stored under the incomplete name.
    run = project.write_run("2026-12-18", outcomes("2026-12-18", NIGHTLY_BANK), bank=NIGHTLY_BANK)
    bank = project.root / "results/bank"
    bank.mkdir(parents=True)
    (bank / "questions.jsonl").write_bytes((run / "questions.jsonl").read_bytes())
    (bank / "bank.json").write_text(json.dumps({"questions_sha256": sha256(run / "questions.jsonl")}))
    _archive.archive_run("2026-12-18", incomplete=True)
    # Half the answers drop tonight; as a baseline the stored run would trigger an alert.
    deps, calls, _ = make_deps(destination, RecordingResults())
    assert nightly(break_metric="order_fill_rate", deps=deps) == 0
    assert ("rebuild", ()) in calls
    _, runs = project.csv("dim_run.csv")
    assert [r["run_id"] for r in runs] == ["2026-12-19"]
    assert project.scorecard("2026-12-19")["previous_run_id"] is None
    assert destination.alerts == []


def test_a_grading_failure_publishes_nothing(project, destination):
    def broken(run_id):
        raise RuntimeError("judge unavailable")

    results = RecordingResults()
    deps, calls, _ = make_deps(destination, results, grader=broken)
    assert nightly(deps=deps) == 1
    assert results.published == []
    (alert,) = destination.alerts
    assert alert.kind == "grading_failed"
    assert "judge unavailable" in alert.body
    assert ("export", "2026-12-19") not in calls


def test_a_runner_that_cannot_start_alerts_and_publishes_nothing(project, destination):
    calls = Calls()
    runner = FakeRunner(calls, "2026-12-19", error=RuntimeError("Missing API keys: gemini needs GEMINI_API_KEY"))
    results = RecordingResults()
    deps, _, _ = make_deps(destination, results, calls=calls, runner=runner)
    assert nightly(deps=deps) == 1
    assert results.published == []
    assert destination.alerts[0].kind == "nightly_failed"
    assert "GEMINI_API_KEY" in destination.alerts[0].body


# The size guard.


def test_a_file_over_the_limit_is_never_pushed(project, destination, monkeypatch):
    monkeypatch.setattr(_archive, "MAX_FILE_BYTES", 5_000)
    results = RecordingResults()
    deps, _, out = make_deps(destination, results)
    assert nightly(deps=deps) == 1
    assert results.published == []
    (alert,) = destination.alerts
    assert alert.kind == "publish_refused"
    assert "results/exports/fact_kpi.csv" in alert.body
    assert "The run and its exports were not pushed" in alert.body


def test_a_large_file_is_pushed_with_a_warning(project, destination, monkeypatch):
    monkeypatch.setattr(_archive, "WARN_FILE_BYTES", 5_000)
    results = RecordingResults()
    deps, _, out = make_deps(destination, results, environ={"GITHUB_ACTIONS": "true"})
    assert nightly(deps=deps) == 0
    assert len(results.published) == 1
    assert "::warning::results/exports/fact_kpi.csv is " in out.getvalue()


def test_the_branch_store_refuses_oversized_files_itself(project, remote, monkeypatch):
    job = ci_job(remote, project, "job1", monkeypatch)
    branch = GitResultsBranch(job.root, "nightly-results", env=remote.env)
    branch.restore(job.root)
    (job.root / "results").mkdir(exist_ok=True)
    (job.root / "results/scoreboard.csv").write_bytes(b"x" * 2_000)
    monkeypatch.setattr(_archive, "MAX_FILE_BYTES", 1_000)
    with pytest.raises(ReportingError, match="Refusing to push"):
        branch.publish(job.root, ["results/scoreboard.csv"], "Too big")
    branch.close()
    assert remote.head() is None


# The Gate 4 regression demo.


def test_a_broken_metric_reaches_the_agents_only_and_the_catalog_is_restored(project, destination):
    deps, _, _ = make_deps(destination, RecordingResults())
    assert nightly(deps=deps) == 0  # the clean baseline

    runner = FakeRunner(Calls(), "2026-12-20")
    deps, calls, _ = make_deps(destination, RecordingResults(), runner=runner, day="2026-12-20")
    assert nightly(break_metric="order_fill_rate", deps=deps) == 0
    (seen,) = runner.seen
    assert seen["sql"]["order_fill_rate"] != CLEAN_SQL["order_fill_rate"]
    assert {m: q for m, q in seen["sql"].items() if m != "order_fill_rate"} == {
        m: q for m, q in CLEAN_SQL.items() if m != "order_fill_rate"
    }
    assert seen["catalog_sha"] != sha256(CATALOG)
    # The bank was fixed before the break and the committed catalog is back afterwards.
    assert seen["bank_sha"] == sha256((project.root / "results/bank/questions.jsonl").read_bytes())
    assert (project.root / "config/metrics.yaml").read_bytes() == CATALOG

    run = json.loads((project.run_dir("2026-12-20") / "run.json").read_text())
    assert run["experiment"]["kind"] == "regression"
    assert run["experiment"]["metric_id"] == "order_fill_rate"
    _, runs = project.csv("dim_run.csv")
    assert [(r["run_id"], r["kind"]) for r in runs] == [
        ("2026-12-19", "baseline"), ("2026-12-20", "regression_experiment")
    ]
    (alert,) = destination.alerts
    assert alert.kind == "accuracy_drop"
    assert "regression experiment" in alert.title
    (model,) = alert.details["models"]
    assert model["model_id"] == "gemini"
    assert model["drop"] == pytest.approx(5 / len(NIGHTLY_BANK))

    # The next clean night compares with the clean baseline, not with the demo.
    deps, _, _ = make_deps(destination, RecordingResults(), day="2026-12-21")
    assert nightly(deps=deps) == 0
    assert len(destination.alerts) == 1
    card = project.scorecard("2026-12-21")
    assert card["previous_run_id"] == "2026-12-19"


def test_the_broken_definition_is_wrong_in_both_sql_and_description(project, destination):
    runner = FakeRunner(Calls(), "2026-12-19")
    deps, _, _ = make_deps(destination, RecordingResults(), runner=runner)
    captured = {}

    def run_and_read(models, questions):
        captured["metric"] = metrics.get_metric("order_fill_rate")
        captured["value"] = metrics.compute("order_fill_rate", {"product": "P001"})
        return runner(models, questions)

    deps.run = run_and_read
    assert nightly(break_metric="order_fill_rate", deps=deps) == 0
    clean = metrics.get_metric("order_fill_rate")
    assert captured["metric"]["sql"] != clean["sql"]
    assert captured["metric"]["description"] != clean["description"]
    assert captured["value"] == pytest.approx(0.9 * metrics.compute("order_fill_rate", {"product": "P001"}))


def test_an_unlabeled_regression_run_is_never_saved(project, destination, monkeypatch):
    def unwritable(self, run_id, metric_id):
        raise OSError("read-only file system")

    monkeypatch.setattr("groundtruth.reporting._nightly._Job.label_experiment", unwritable)
    results = RecordingResults()
    deps, calls, _ = make_deps(destination, results)
    assert nightly(break_metric="order_fill_rate", deps=deps) == 1
    assert results.published == []
    assert not any(step[0] == "grade" for step in calls)
    assert destination.alerts[0].kind == "nightly_failed"
    assert (project.root / "config/metrics.yaml").read_bytes() == CATALOG


def test_the_catalog_is_restored_even_when_the_runner_fails(project, destination):
    calls = Calls()
    runner = FakeRunner(calls, "2026-12-19", error=RuntimeError("boom"))
    deps, _, _ = make_deps(destination, RecordingResults(), calls=calls, runner=runner)
    assert nightly(break_metric="stockout_rate", deps=deps) == 1
    assert runner.seen[0]["catalog_sha"] != sha256(CATALOG)
    assert (project.root / "config/metrics.yaml").read_bytes() == CATALOG


def test_sigterm_restores_the_catalog_and_the_previous_handler(project):
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(KeyboardInterrupt), _catalog.broken_metric("stockout_rate"):
        assert (project.root / "config/metrics.yaml").read_bytes() != CATALOG
        os.kill(os.getpid(), signal.SIGTERM)
        for _ in range(1000):  # the handler runs between bytecodes
            pass
        pytest.fail("SIGTERM did not interrupt the regression experiment")
    assert (project.root / "config/metrics.yaml").read_bytes() == CATALOG
    assert signal.getsignal(signal.SIGTERM) == before


def test_sigterm_during_the_restore_waits_until_the_catalog_is_back(project, monkeypatch):
    real_write = _catalog._write
    writes = []

    def write_then_signal(path, data):
        writes.append(data)
        if len(writes) == 2:  # the restore
            os.kill(os.getpid(), signal.SIGTERM)
            for _ in range(1000):
                pass
        real_write(path, data)

    monkeypatch.setattr(_catalog, "_write", write_then_signal)
    with pytest.raises(KeyboardInterrupt, match="after restoring"), _catalog.broken_metric("stockout_rate"):
        pass
    assert (project.root / "config/metrics.yaml").read_bytes() == CATALOG


def test_a_runner_interrupt_still_restores_the_catalog(project, destination):
    calls = Calls()
    runner = FakeRunner(calls, "2026-12-19", error=KeyboardInterrupt("cancelled"))
    deps, _, _ = make_deps(destination, RecordingResults(), calls=calls, runner=runner)
    with pytest.raises(KeyboardInterrupt):
        nightly(break_metric="stockout_rate", deps=deps)
    assert (project.root / "config/metrics.yaml").read_bytes() == CATALOG


def test_an_unknown_metric_to_break_stops_before_the_runner(project, destination):
    deps, calls, _ = make_deps(destination, RecordingResults())
    assert nightly(break_metric="no_such_metric", deps=deps) == 1
    assert not any(step[0] == "run" for step in calls)
    assert (project.root / "config/metrics.yaml").read_bytes() == CATALOG
    assert "no_such_metric" in destination.alerts[0].body


# The scheduled demo variable.

SCHEDULE = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "schedule"}
DISPATCH = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch"}


@pytest.mark.parametrize(
    ("environ", "requested", "broken", "notice"),
    [
        ({**SCHEDULE, "NIGHTLY_BREAK_METRIC": "order_fill_rate@2026-12-19"}, None, "order_fill_rate", "applied"),
        ({**SCHEDULE, "NIGHTLY_BREAK_METRIC": "order_fill_rate@2026-12-18"}, None, None, "dated 2026-12-18"),
        ({**SCHEDULE, "NIGHTLY_BREAK_METRIC": "order_fill_rate"}, None, None, "<metric_id>@<YYYY-MM-DD>"),
        ({**DISPATCH, "NIGHTLY_BREAK_METRIC": "order_fill_rate@2026-12-19"}, None, None, "only to scheduled runs"),
        ({**DISPATCH, "NIGHTLY_BREAK_METRIC": "order_fill_rate@2026-12-19"}, "stockout_rate", "stockout_rate",
         "only to scheduled runs"),
        (SCHEDULE, None, None, None),
        (DISPATCH, "stockout_rate", "stockout_rate", None),
    ],
)
def test_the_scheduled_break_is_one_shot_and_always_announced(project, destination, environ, requested, broken,
                                                               notice):
    runner = FakeRunner(Calls(), "2026-12-19")
    deps, _, out = make_deps(destination, RecordingResults(), runner=runner, environ=environ)
    assert nightly(break_metric=requested, deps=deps) == 0
    changed = {m for m, q in runner.seen[0]["sql"].items() if q != CLEAN_SQL[m]}
    assert changed == ({broken} if broken else set())
    warnings = [line for line in out.getvalue().splitlines() if line.startswith("::warning::")]
    if notice is None:
        assert warnings == []
    else:
        (warning,) = warnings
        assert "NIGHTLY_BREAK_METRIC" in warning and notice in warning
        assert ("applied" in warning) == (broken is not None and requested is None)
    run = json.loads((project.run_dir("2026-12-19") / "run.json").read_text())
    assert (run.get("experiment") or {}).get("metric_id") == broken


# With git: history on an orphan branch across fresh CI checkouts.


@pytest.fixture
def remote(tmp_path_factory, git_env):
    return make_remote(tmp_path_factory.mktemp("remote"), git_env)


def ci_job(remote, project, name, monkeypatch):
    job = clone_job(remote, name, project.root)
    monkeypatch.chdir(job)
    return Project(job)


def git_deps(job, remote, destination, **changes):
    results = GitResultsBranch(job.root, "nightly-results", env=remote.env)
    return make_deps(destination, results, **changes)


def test_history_survives_fresh_checkouts_on_an_orphan_branch(project, remote, destination, monkeypatch):
    job1 = ci_job(remote, project, "job1", monkeypatch)
    deps, _, _ = git_deps(job1, remote, destination)
    assert nightly(deps=deps) == 0
    first = remote.head()
    assert remote.parents() == []  # an orphan branch with no main history
    files = remote.files()
    assert files == {
        "results/scoreboard.csv", "results/bank/questions.jsonl", "results/bank/bank.json",
        "results/runs/2026-12-19.tar.gz", "results/runs/manifest.json",
        *(f"results/exports/{name}" for name in (
            "fact_answers.csv", "fact_kpi.csv", "dim_metric.csv", "dim_question.csv", "dim_model.csv",
            "dim_run.csv", "dim_failure_label.csv", "checks.csv",
        )),
    }
    assert remote.head("main") == remote.main

    # A second job starts from a clean checkout on the same day.
    job2 = ci_job(remote, project, "job2", monkeypatch)
    runner = FakeRunner(Calls(), "2026-12-19")
    deps, calls, _ = git_deps(job2, remote, destination, runner=runner)
    assert nightly(deps=deps) == 0
    assert ("build_testbank",) not in calls
    assert ("rebuild", ("2026-12-19",)) in calls
    assert remote.parents() == [first]
    # The archive of the first run is unchanged, so the second push only adds the new run.
    assert "results/runs/2026-12-19-02.tar.gz" in remote.files()
    assert "results/groundtruth.duckdb" not in remote.files()
    assert dim_run(remote.read("results/exports/dim_run.csv").decode()) == [
        ("2026-12-19", "baseline"), ("2026-12-19-02", "baseline")
    ]
    # The rebuilt local database holds both runs.
    assert [r["run_id"] for r in job2.query("SELECT run_id FROM runs ORDER BY run_id")] == [
        "2026-12-19", "2026-12-19-02"
    ]
    assert remote.head("main") == remote.main
    assert destination.alerts == []


def test_an_incomplete_run_on_the_branch_is_never_a_baseline(project, remote, destination, monkeypatch):
    job1 = ci_job(remote, project, "job1", monkeypatch)
    calls = Calls()
    deps, _, _ = git_deps(job1, remote, destination, calls=calls, runner=FakeRunner(calls, "2026-12-19", fail=True))
    assert nightly(deps=deps) == 1
    assert remote.files() == {"results/runs/2026-12-19.incomplete.tar.gz", "results/runs/manifest.json"}
    assert destination.alerts[-1].kind == "run_incomplete"

    # A complete run with every fill-rate answer wrong still has no baseline to compare with.
    job2 = ci_job(remote, project, "job2", monkeypatch)
    deps, calls, _ = git_deps(job2, remote, destination, runner=FakeRunner(Calls(), "2026-12-20"))
    assert nightly(break_metric="order_fill_rate", deps=deps) == 0
    assert ("rebuild", ()) in calls
    assert len(destination.alerts) == 1
    assert dim_run(remote.read("results/exports/dim_run.csv").decode()) == [("2026-12-20", "regression_experiment")]
    job3 = ci_job(remote, project, "job3", monkeypatch)
    deps, calls, _ = git_deps(job3, remote, destination, runner=FakeRunner(Calls(), "2026-12-21"))
    assert nightly(deps=deps) == 0
    assert ("rebuild", ("2026-12-20",)) in calls
    assert job3.scorecard("2026-12-21")["previous_run_id"] is None
    assert "results/runs/2026-12-19.incomplete.tar.gz" in remote.files()


def test_an_incomplete_run_cannot_replace_the_stored_history(project, remote, destination, monkeypatch):
    job1 = ci_job(remote, project, "job1", monkeypatch)
    deps, _, _ = git_deps(job1, remote, destination)
    assert nightly(deps=deps) == 0
    stored = {path: remote.blob(path) for path in ("results/runs/2026-12-19.tar.gz", "results/scoreboard.csv",
                                                   "results/exports/fact_answers.csv")}

    job2 = ci_job(remote, project, "job2", monkeypatch)
    calls = Calls()
    deps, _, _ = git_deps(job2, remote, destination, calls=calls, runner=FakeRunner(calls, "2026-12-20", fail=True))
    assert nightly(deps=deps) == 1
    assert {path: remote.blob(path) for path in stored} == stored
    assert destination.alerts[-1].kind == "run_incomplete"

    job3 = ci_job(remote, project, "job3", monkeypatch)
    deps, _, _ = git_deps(job3, remote, destination, runner=FakeRunner(Calls(), "2026-12-21"))
    assert nightly(deps=deps) == 0
    assert dim_run(remote.read("results/exports/dim_run.csv").decode()) == [
        ("2026-12-19", "baseline"), ("2026-12-21", "baseline")
    ]
    assert job3.scorecard("2026-12-21")["previous_run_id"] == "2026-12-19"


def test_a_grading_failure_leaves_the_branch_untouched(project, remote, destination, monkeypatch):
    job1 = ci_job(remote, project, "job1", monkeypatch)
    deps, _, _ = git_deps(job1, remote, destination)
    assert nightly(deps=deps) == 0
    head = remote.head()

    def broken(run_id):
        raise RuntimeError("judge unavailable")

    job2 = ci_job(remote, project, "job2", monkeypatch)
    deps, _, _ = git_deps(job2, remote, destination, grader=broken, runner=FakeRunner(Calls(), "2026-12-20"))
    assert nightly(deps=deps) == 1
    assert remote.head() == head


class RefusingOpener:
    def __call__(self, request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)


def test_an_undelivered_alert_is_saved_with_the_run_and_fails_the_job(project, remote, monkeypatch):
    job1 = ci_job(remote, project, "job1", monkeypatch)
    issues = GitHubIssueDestination("owner/repo", "ghs_FAKE_TOKEN_123",
                                    fallback=FileDestination(job1.root / "results/alerts.jsonl"),
                                    opener=RefusingOpener())
    deps, _, _ = git_deps(job1, remote, issues)
    assert nightly(deps=deps) == 0

    job2 = ci_job(remote, project, "job2", monkeypatch)
    issues.fallback = FileDestination(job2.root / "results/alerts.jsonl")
    deps, _, out = git_deps(job2, remote, issues, runner=FakeRunner(Calls(), "2026-12-20"))
    assert nightly(break_metric="order_fill_rate", deps=deps) == 1
    assert "Could not open a GitHub issue (HTTP 403)" in out.getvalue()
    (record,) = [json.loads(line) for line in remote.read("results/alerts.jsonl").decode().splitlines()]
    assert record["kind"] == "accuracy_drop" and record["run_id"] == "2026-12-20"
    assert "ghs_FAKE_TOKEN_123" not in remote.read("results/alerts.jsonl").decode()
    assert "results/runs/2026-12-20.tar.gz" in remote.files()


def test_publishing_never_overwrites_a_newer_branch(project, remote, destination, monkeypatch):
    job1 = ci_job(remote, project, "job1", monkeypatch)
    deps, _, _ = git_deps(job1, remote, destination)
    assert nightly(deps=deps) == 0

    # Job A restores, then job B finishes and pushes first.
    job_a = ci_job(remote, project, "job-a", monkeypatch)
    branch_a = GitResultsBranch(job_a.root, "nightly-results", env=remote.env)
    branch_a.restore(job_a.root)
    job_b = ci_job(remote, project, "job-b", monkeypatch)
    deps, _, _ = git_deps(job_b, remote, destination, runner=FakeRunner(Calls(), "2026-12-20"))
    assert nightly(deps=deps) == 0
    head_b = remote.head()

    monkeypatch.chdir(job_a.root)
    (job_a.root / "results/scoreboard.csv").write_text("run_id\nstale\n", encoding="utf-8")
    with pytest.raises(ReportingError, match="push"):
        branch_a.publish(job_a.root, ["results/scoreboard.csv"], "Stale job")
    assert remote.head() == head_b
    branch_a.close()


# The branch store itself.


@pytest.mark.parametrize("branch", ["main", "master"])
def test_the_branch_store_refuses_main_and_master(project, branch):
    with pytest.raises(ReportingError, match="never goes to"):
        GitResultsBranch(project.root, branch)


def test_the_branch_store_refuses_the_repository_default_branch(project, remote, monkeypatch):
    job = ci_job(remote, project, "job1", monkeypatch)
    git(["-C", job.root, "push", "origin", "HEAD:refs/heads/trunk"], remote.env)
    git(["--git-dir", remote.bare, "symbolic-ref", "HEAD", "refs/heads/trunk"], remote.env)
    branch = GitResultsBranch(job.root, "trunk", env=remote.env)
    with pytest.raises(ReportingError, match="default branch"):
        branch.restore(job.root)
    branch.close()
    assert remote.files("trunk") == {"README.md"}


def plant_branch(remote, name, build):
    """Push a hand-made nightly-results branch, as a compromised or careless writer might."""
    seed = remote.base / name
    git(["clone", remote.url, seed], remote.env)
    git(["-C", seed, "checkout", "--orphan", "nightly-results"], remote.env)
    git(["-C", seed, "rm", "-rf", "--quiet", "."], remote.env)
    build(seed)
    git(["-C", seed, "add", "--all", "--force"], remote.env)
    git(["-C", seed, "commit", "-m", "planted"], remote.env)
    git(["-C", seed, "push", "origin", "HEAD:refs/heads/nightly-results"], remote.env)


def test_a_symlink_on_the_results_branch_is_never_restored(project, remote, destination, monkeypatch):
    def build(seed):
        (seed / "results").mkdir()
        os.symlink("/etc/hosts", seed / "results/environ.txt")

    plant_branch(remote, "planted", build)
    job = ci_job(remote, project, "job1", monkeypatch)
    deps, calls, _ = git_deps(job, remote, destination)
    assert nightly(deps=deps) == 1
    assert calls == []
    assert "symlink" in destination.alerts[0].body
    assert not (job.root / "results").exists()


def test_a_branch_file_outside_results_is_refused(project, remote, monkeypatch):
    def build(seed):
        (seed / "results").mkdir()
        (seed / "results/scoreboard.csv").write_text("run_id\n", encoding="utf-8")
        (seed / "notes.txt").write_text("not results\n", encoding="utf-8")

    plant_branch(remote, "planted", build)
    job = ci_job(remote, project, "job1", monkeypatch)
    branch = GitResultsBranch(job.root, "nightly-results", env=remote.env)
    with pytest.raises(ReportingError, match="'notes.txt' outside results/"):
        branch.restore(job.root)
    branch.close()
    assert not (job.root / "results").exists()


def test_restore_errors_never_show_the_token(project, remote, monkeypatch):
    job = ci_job(remote, project, "job1", monkeypatch)
    token = "ghs_SECRET_IN_PATH"
    branch = GitResultsBranch(job.root, "nightly-results", remote=f"/nonexistent/{token}/repo.git", token=token,
                              env=remote.env)
    with pytest.raises(ReportingError) as raised:
        branch.restore(job.root)
    branch.close()
    assert token not in str(raised.value)
    assert "[redacted]" in str(raised.value)


def test_git_credentials_stay_out_of_arguments(project, remote, monkeypatch):
    job = ci_job(remote, project, "job1", monkeypatch)
    branch = GitResultsBranch(job.root, "nightly-results", token="ghs_SECRET_VALUE", env=remote.env)
    branch.restore(job.root)
    (job.root / "results").mkdir(exist_ok=True)
    (job.root / "results/scoreboard.csv").write_text("run_id\n", encoding="utf-8")
    branch.publish(job.root, ["results/scoreboard.csv"], "Credentials test")
    branch.close()
    assert remote.files() == {"results/scoreboard.csv"}
    assert branch.history
    env = branch.git_environment()
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert env["GIT_CONFIG_VALUE_0"].startswith("AUTHORIZATION: basic ")
    assert "ghs_SECRET_VALUE" not in env["GIT_CONFIG_VALUE_0"]
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert all("ghs_SECRET_VALUE" not in " ".join(args) for args in branch.history)


def test_local_mode_keeps_the_working_copy_database(project, destination):
    project.write_run("2026-12-18", bank=BANK)
    export("2026-12-18")
    deps, calls, _ = make_deps(destination, LocalResults())
    assert nightly(deps=deps) == 0
    assert not any(step[0] == "rebuild" for step in calls)
    assert [r["run_id"] for r in project.query("SELECT run_id FROM runs ORDER BY run_id")] == [
        "2026-12-18", "2026-12-19"
    ]
    assert not (project.root / "results/runs/2026-12-19.tar.gz").exists()


def test_git_messages_are_redacted_before_they_are_shortened(project):
    token = "ghs_ABCDEFGHIJKLMNOP"
    branch = GitResultsBranch(project.root, "nightly-results", token=token)
    # The token straddles the 600-character cut: shortening first would keep its tail.
    result = subprocess.CompletedProcess(["git"], 128, stdout="", stderr="a" * 100 + token + "b" * 590)
    message = branch._output(result)
    assert len(message) <= 600
    assert "KLMNOP" not in message
    assert message.startswith("[redacted]")
