"""The nightly job: restore history, load and check raw, fix the bank, run, grade, export, compare, save.

Every outside step is a dependency, so the whole sequence runs offline in tests.

- The results branch stores each completed run as `results/runs/<run_id>.tar.gz`
  plus the CSVs, scoreboard, alerts and fixed bank. The database is not stored:
  each night extracts the archives and rebuilds it from the complete runs before
  any model is called, so a damaged history stops the job before it costs money.
- Only a complete run that was graded and exported is saved as a complete
  archive and can become a baseline. A run the runner left incomplete is saved
  only as `<run_id>.incomplete.tar.gz`, which the rebuild never exports. Any
  other failure saves nothing and sends an alert.
- No file over 95 MB is ever pushed; the job alerts instead. Before any model
  call, the job estimates the next exports and stops with a `size_limit` alert
  if one would pass 90 MB, so no run is paid for and then thrown away. The first
  time a published file passes 50 MB, and after each further 10 MB, it sends a
  `size_warning` alert; results/size_alerts.json remembers what was announced.
- Every failure alert is sent before anything is published, and when the alert
  went to the alert file, that file is saved to the branch on its own.
- For the Gate 4 demo, `break_metric` swaps a wrong definition of one metric
  into the working copy after the bank is fixed, for the runner only, and labels
  the run as a regression experiment in run.json. On a scheduled run, the
  repository variable NIGHTLY_BREAK_METRIC=<metric_id>@<YYYY-MM-DD> does the same
  on that UTC date only.
"""

import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, TextIO

import yaml

from . import _archive
from ._alerts import (
    Alert,
    check_failure_alert,
    failure_alert,
    make_destination,
    size_limit_alert,
    size_warning_alert,
)
from ._catalog import FACTOR, broken_metric, committed_catalog
from ._errors import AlertDeliveryError, ReportingError
from ._export import rebuild_history
from ._settings import Settings

BANK_DIR = Path("results/bank")
BANK = BANK_DIR / "questions.jsonl"
BANK_META = BANK_DIR / "bank.json"
DATASETS = Path("config/datasets.yaml")
CATALOG = Path("config/metrics.yaml")
SIZE_STATE = Path("results/size_alerts.json")
SCHEDULED_BREAK = "NIGHTLY_BREAK_METRIC"
_SCHEDULED_FORM = re.compile(r"(?P<metric>[a-z][a-z0-9]*(?:_[a-z0-9]+)*)@(?P<day>\d{4}-\d{2}-\d{2})")


def _today() -> date:
    return datetime.now(UTC).date()


@dataclass
class NightlyDeps:
    settings: Settings
    destination: Any
    results: Any
    load_dataset: Callable[[str], Any]
    build_testbank: Callable[[], Any]
    run: Callable[..., str]
    grade: Callable[[str], Any]
    export: Callable[[str], Any]
    alert_if_drop: Callable[..., bool]
    rebuild: Callable[[list[str]], Any] = rebuild_history
    committed_catalog: Callable[[], bytes] = committed_catalog
    out: TextIO = field(default_factory=lambda: sys.stdout)
    environ: Mapping[str, str] = field(default_factory=dict)
    today: Callable[[], date] = _today


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _active_report() -> dict[str, Any]:
    config = yaml.safe_load(DATASETS.read_text(encoding="utf-8"))
    report = json.loads(Path(config["check_report"]).read_text(encoding="utf-8"))
    if not isinstance(report, dict) or not isinstance(report.get("checks"), list):
        raise ReportingError("The check report is incomplete.")
    return report


class _Job:
    def __init__(self, deps: NightlyDeps):
        self.deps = deps
        self.day = deps.today().isoformat()
        self.annotate = deps.environ.get("GITHUB_ACTIONS") == "true"
        self.archived = bool(getattr(deps.results, "archived", False))
        self.restored = False  # a branch store may be published to only after a restore
        self.alerts_at_restore: str | None = None
        self.delivery_failed = False

    def alert_file(self) -> Path | None:
        """The alert file, when it lives on the results branch."""
        path = self.deps.settings.alert_file
        return path if path.parts[:1] == ("results",) and not path.is_absolute() else None

    def alerts_digest(self) -> str | None:
        path = self.alert_file()
        return _sha256((Path.cwd() / path).read_bytes()) if path and (Path.cwd() / path).is_file() else None

    def say(self, message: str) -> None:
        print(message, file=self.deps.out, flush=True)

    def error(self, message: str) -> None:
        self.say(f"::error::{message}" if self.annotate else f"error: {message}")

    def warn(self, message: str) -> None:
        self.say(f"::warning::{message}" if self.annotate else f"warning: {message}")

    def send(self, alert: Alert) -> bool:
        try:
            where = self.deps.destination.send(alert)
        except AlertDeliveryError as exc:
            # The alert is in the alert file, which is saved to the branch; the job then fails.
            self.error(str(exc))
            self.delivery_failed = True
            return False
        except Exception as exc:  # an alert failure must not hide the failure it reports
            self.error(f"Could not send the {alert.kind} alert: {exc}")
            return False
        self.say(f"Sent a {alert.kind} alert: {where}")
        return True

    def fail(self, kind: str, message: str, run_id: str | None = None) -> int:
        return self.stop(failure_alert(kind, message, run_id=run_id, day=self.day), message)

    def stop(self, alert: Alert, message: str) -> int:
        """Report a failure: log it, send its alert, then save the alert file alone."""
        self.error(message)
        self.send(alert)
        self.save_alerts(alert.run_id)
        return 1

    def save_alerts(self, run_id: str | None) -> None:
        """Publish the alert file by itself if an alert reached it; history and baseline stay as they were."""
        path = self.alert_file()
        if not self.archived or not self.restored or path is None or self.alerts_digest() == self.alerts_at_restore:
            return
        subject = f"run {run_id}" if run_id else f"the nightly run on {self.day}"
        refused, _ = _archive.oversized(Path.cwd(), [path.as_posix()])
        if refused:
            self.error(f"Could not save {path}: it is over {_archive.megabytes(_archive.MAX_FILE_BYTES)}.")
            return
        try:
            self.deps.results.publish(Path.cwd(), [path.as_posix()], f"Alert for {subject}; history unchanged")
        except Exception as exc:
            self.error(f"Could not save {path} to {self.deps.settings.results_branch}: {exc}")
            return
        self.alerts_at_restore = self.alerts_digest()
        self.say(f"Saved {path} to {self.deps.settings.results_branch}.")

    def resolve_break(self, requested: str | None) -> str | None:
        """The metric to break: the dispatch input, or a scheduled run's dated variable."""
        variable = (self.deps.environ.get(SCHEDULED_BREAK) or "").strip()
        if not variable:
            return requested
        event = self.deps.environ.get("GITHUB_EVENT_NAME") or "manual"
        if event != "schedule":
            chosen = f"the break_metric input {requested!r}" if requested else "no broken metric (a clean run)"
            self.warn(f"{SCHEDULED_BREAK}={variable!r} is set but ignored: it applies only to scheduled runs. "
                      f"This {event} run uses {chosen}.")
            return requested
        if requested:
            self.warn(f"{SCHEDULED_BREAK}={variable!r} is set but ignored: --break-metric {requested!r} was given.")
            return requested
        match = _SCHEDULED_FORM.fullmatch(variable)
        if match is None:
            self.warn(f"{SCHEDULED_BREAK}={variable!r} is set but ignored: use <metric_id>@<YYYY-MM-DD>, the UTC "
                      "date of the scheduled run. This is a clean run.")
            return None
        if match["day"] != self.day:
            self.warn(f"{SCHEDULED_BREAK}={variable!r} is set but ignored: it is dated {match['day']} and this "
                      f"scheduled run is on {self.day}. This is a clean run; delete the variable.")
            return None
        self.warn(f"{SCHEDULED_BREAK}={variable!r} applied: {match['metric']} is broken for this scheduled run on "
                  f"{self.day} only. Delete the variable after the demo.")
        return match["metric"]

    def fixed_bank(self, report: dict[str, Any]) -> Path:
        root = Path.cwd()
        bank, meta_path = root / BANK, root / BANK_META
        if bank.is_file():
            data = bank.read_bytes()
            if not meta_path.is_file():
                raise ReportingError(
                    f"The saved bank {BANK} has no {BANK_META} recording its SHA-256, so it cannot be verified. "
                    f"Restore {BANK_META}, or delete {BANK_DIR} on the results branch to build a new verified bank."
                )
            recorded = json.loads(meta_path.read_text(encoding="utf-8")).get("questions_sha256")
            if recorded != _sha256(data):
                raise ReportingError(
                    f"The saved bank {BANK} does not match the SHA-256 in {BANK_META}; the answer key must "
                    f"stay fixed. Restore it, or delete {BANK_DIR} on the results branch to build a new "
                    "verified bank."
                )
            self.say(f"Reusing the fixed bank {BANK} ({_sha256(data)[:12]}).")
            return bank
        catalog = (root / CATALOG).read_bytes()
        if self.deps.committed_catalog() != catalog:
            raise ReportingError(
                f"{CATALOG} differs from the committed catalog at HEAD; a new bank is built only from the "
                "catalog as committed."
            )
        built = Path(self.deps.build_testbank())
        data = built.read_bytes()
        _write_atomic(bank, data)
        meta = {
            "questions_sha256": _sha256(data),
            "questions": sum(1 for line in data.decode("utf-8").split("\n") if line.strip()),
            "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "metrics_version": _sha256(catalog),
            "dataset": report.get("dataset"),
            "dataset_version": report.get("version"),
        }
        _write_atomic(meta_path, (json.dumps(meta, indent=2) + "\n").encode("utf-8"))
        self.say(f"Built and saved a new verified bank at {BANK} ({meta['questions_sha256'][:12]}).")
        return bank

    def label_experiment(self, run_id: str, metric_id: str) -> None:
        path = Path.cwd() / "results" / "runs" / run_id / "run.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["experiment"] = {
            "kind": "regression",
            "metric_id": metric_id,
            "note": (
                f"Gate 4 regression demo: {CATALOG} entry {metric_id} was replaced with a deliberately wrong SQL "
                f"and description (scaled by {FACTOR}) in the job's working copy only, after the bank was fixed. "
                "Not a clean baseline."
            ),
        }
        _write_atomic(path, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    def size_limit(self, stored: int) -> int | None:
        """Stop before any model call when the next exports would pass the limit."""
        projected = _archive.projected_sizes(Path.cwd(), stored)
        blocked = [row for row in projected if row[2] > _archive.STOP_FILE_BYTES]
        if not blocked:
            return None
        listed = ", ".join(f"{name} ({_archive.megabytes(after)})" for name, _, after in blocked)
        return self.stop(
            size_limit_alert(blocked, day=self.day, stop=_archive.STOP_FILE_BYTES),
            f"The next exports would pass {_archive.megabytes(_archive.STOP_FILE_BYTES)}: {listed}. "
            "No model was called.",
        )

    def warn_sizes(self, paths: list[str], run_id: str) -> None:
        """Send a size_warning alert the first time a file passes the warning size, then per 10 MB step."""
        state_path = Path.cwd() / SIZE_STATE
        try:
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        sizes = dict(_archive.file_sizes(Path.cwd(), paths))
        announce = []
        for name, size in sizes.items():
            if size <= _archive.WARN_FILE_BYTES:
                state.pop(name, None)
                continue
            self.warn(f"{name} is {_archive.megabytes(size)}; GitHub refuses files over 100 MiB, and the "
                      f"nightly job stops pushing above {_archive.megabytes(_archive.MAX_FILE_BYTES)}.")
            step = size // _archive.WARN_STEP_BYTES * _archive.WARN_STEP_BYTES
            if not isinstance(state.get(name), int) or step > state[name]:
                announce.append((name, size))
                state[name] = step
        if announce:
            self.send(size_warning_alert(announce, run_id=run_id, warn=_archive.WARN_FILE_BYTES,
                                         stop=_archive.STOP_FILE_BYTES, refuse=_archive.MAX_FILE_BYTES))
        if state or state_path.is_file():
            _write_atomic(state_path, (json.dumps(dict(sorted(state.items())), indent=2) + "\n").encode("utf-8"))

    def publish(self, paths: list[str], message: str, run_id: str) -> bool:
        """Push `paths` unless a file is too large. Return whether it was saved."""
        refused, _ = _archive.oversized(Path.cwd(), paths)
        if refused:
            listed = ", ".join(f"{name} ({_archive.megabytes(size)})" for name, size in refused)
            self.fail("publish_refused",
                      f"Run {run_id} was not saved to {self.deps.settings.results_branch}: {listed} exceeds "
                      f"{_archive.megabytes(_archive.MAX_FILE_BYTES)}. The run and its exports were not pushed.",
                      run_id)
            return False
        try:
            self.deps.results.publish(Path.cwd(), paths, message)
        except Exception as exc:
            self.error(f"Could not save run {run_id} to {self.deps.settings.results_branch}: {exc}")
            return False
        self.say(f"Saved run {run_id} to {self.deps.settings.results_branch}.")
        return True

    def execute(self, requested: str | None) -> int:
        from groundtruth.runner import RunError

        deps = self.deps
        branch = deps.settings.results_branch
        break_metric = self.resolve_break(requested)
        try:
            restored = deps.results.restore(Path.cwd())
            stored, unfinished = _archive.extract_archives(Path.cwd()) if self.archived else ([], [])
        except Exception as exc:
            return self.fail("nightly_failed",
                             f"Could not restore the results history from {branch}: {exc}. No model was called.")
        self.restored = True
        self.alerts_at_restore = self.alerts_digest()
        if restored:
            self.say(f"Restored {len(stored)} complete and {len(unfinished)} incomplete runs from {branch}.")
        else:
            self.say(f"No {branch} history yet; this run starts it.")

        try:
            deps.load_dataset("raw")
            report = _active_report()
        except Exception as exc:
            return self.fail("nightly_failed", f"Could not load and check the raw dataset: {exc}. No model was called.")
        if report.get("dataset") != "raw" or report.get("passed") is not True:
            alert = check_failure_alert(report, day=self.day)
            names = ", ".join(c["check"] for c in alert.details["failed_checks"]) or "unknown"
            return self.stop(alert, f"The raw data failed its checks ({names}); stopping before the runner.")
        self.say("Loaded raw data; every check passed.")

        if self.archived:
            try:
                deps.rebuild(stored)
            except Exception as exc:
                return self.fail("nightly_failed",
                                 f"Could not rebuild the results history from {branch}: {exc}. No model was called.")
            self.say(f"Rebuilt the results database from {len(stored)} stored runs.")
            if (stopped := self.size_limit(len(stored))) is not None:
                return stopped

        try:
            bank = self.fixed_bank(report)
        except Exception as exc:
            return self.fail("nightly_failed", f"The fixed question bank is unusable: {exc}. No model was called.")

        models = list(deps.settings.nightly_models)
        run_id: str | None = None
        incomplete: Exception | None = None
        try:
            with broken_metric(break_metric) if break_metric else nullcontext():
                if break_metric:
                    self.say(f"Regression experiment: {break_metric} is broken in this working copy only.")
                try:
                    run_id = deps.run(models, bank)
                except RunError as exc:
                    run_id, incomplete = exc.run_id, exc
        except Exception as exc:
            if run_id is None:
                return self.fail("nightly_failed", f"The run did not start: {exc}")
            return self.fail("nightly_failed", f"Run {run_id} ended with an error: {exc}", run_id)
        if break_metric:
            self.say(f"Restored {CATALOG}.")
            try:
                self.label_experiment(run_id, break_metric)
            except Exception as exc:
                # An unlabeled demo could pass for a clean baseline, so it is never saved.
                return self.fail("nightly_failed", f"Could not label run {run_id} as a regression experiment: {exc}",
                                 run_id)

        if incomplete is not None:
            message = f"{incomplete}. The run is marked incomplete and was not graded."
            self.error(message)
            self.send(failure_alert("run_incomplete", message, run_id=run_id, day=self.day))
            if not self.archived:
                return 1
            try:
                archive = _archive.archive_run(run_id, incomplete=True)
            except Exception as exc:
                self.error(f"Could not archive the incomplete run {run_id}: {exc}")
                self.save_alerts(run_id)
                return 1
            paths = [archive.relative_to(Path.cwd()).as_posix(), _archive.MANIFEST.as_posix()]
            if (alerts := self.alert_file()) is not None and (Path.cwd() / alerts).is_file():
                paths.append(alerts.as_posix())
            self.publish(paths, f"Nightly run {run_id} incomplete; history and baseline unchanged", run_id)
            return 1
        self.say(f"Run {run_id} answered every question.")

        try:
            deps.grade(run_id)
        except Exception as exc:
            return self.fail("grading_failed", f"Grading run {run_id} failed: {exc}", run_id)
        try:
            deps.export(run_id)
        except Exception as exc:
            return self.fail("export_failed", f"Exporting run {run_id} failed: {exc}", run_id)
        self.say(f"Graded and exported run {run_id}.")

        status = 0
        try:
            sent = deps.alert_if_drop(run_id, destination=deps.destination)
            self.say("Sent an accuracy drop alert." if sent else "No model dropped by more than the margin.")
        except AlertDeliveryError as exc:
            # The alert is in the alert file, which is saved with the run; failing the job emails the owner.
            self.error(str(exc))
            status = 1
        except Exception as exc:
            self.error(f"Comparing run {run_id} with its baseline failed: {exc}")
            status = 1

        if not self.archived:
            return status
        try:
            archive = _archive.archive_run(run_id)
        except Exception as exc:
            return self.fail("export_failed", f"Could not archive run {run_id}: {exc}", run_id)
        paths = ["results/exports", "results/scoreboard.csv", archive.relative_to(Path.cwd()).as_posix(),
                 _archive.MANIFEST.as_posix(), BANK_DIR.as_posix()]
        self.warn_sizes(paths, run_id)
        if (Path.cwd() / SIZE_STATE).is_file():
            paths.append(SIZE_STATE.as_posix())
        if (alerts := self.alert_file()) is not None and (Path.cwd() / alerts).is_file():
            paths.append(alerts.as_posix())
        if not self.publish(paths, f"Nightly run {run_id}: graded and exported", run_id):
            return 1
        return 1 if self.delivery_failed else status


def nightly(*, break_metric: str | None = None, deps: NightlyDeps) -> int:
    """Run one nightly job and return its exit status: 0 when the run was saved, 1 otherwise."""
    return _Job(deps).execute(break_metric or None)


def default_deps(settings: Settings, environ: Mapping[str, str], *, local: bool = False) -> NightlyDeps:
    """The real data layer, test bank, runner, grader and results branch."""
    from groundtruth.data import load_dataset
    from groundtruth.grader import grade
    from groundtruth.runner import run
    from groundtruth.testbank import build_testbank

    from ._alerts import alert_if_drop, secret_values
    from ._branch import GitResultsBranch, LocalResults
    from ._export import export

    token = environ.get("GITHUB_TOKEN") or environ.get("GH_TOKEN")
    secrets = set(secret_values(environ))
    git_env = {k: v for k, v in environ.items() if v not in secrets}
    results = LocalResults() if local else GitResultsBranch(
        Path.cwd(), settings.results_branch, token=token,
        server_url=environ.get("GITHUB_SERVER_URL") or "https://github.com", env=git_env,
    )
    return NightlyDeps(
        settings=settings,
        destination=make_destination(settings, environ),
        results=results,
        load_dataset=load_dataset,
        build_testbank=build_testbank,
        run=run,
        grade=grade,
        export=export,
        alert_if_drop=alert_if_drop,
        committed_catalog=lambda: committed_catalog(git_env),
        environ=environ,
    )
