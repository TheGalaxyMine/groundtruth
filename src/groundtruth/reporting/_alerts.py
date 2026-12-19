"""Alerts: accuracy drops, failed checks and failed nightly steps.

A destination is any object with `send(alert) -> str`, which returns where the
alert went. `github_issue` opens one issue through the REST API with the job's
token; outside GitHub Actions, or without a token, alerts go to the JSONL file
instead and a notice says so. Known credential values are removed from every
alert before it leaves the process.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any, TextIO

import yaml

from ._errors import AlertDeliveryError, ReportingError
from ._measures import most_common_label, previous_baseline
from ._runfiles import BASELINE, REGRESSION, check_run_id
from ._settings import Settings, load_settings
from ._store import fetch, open_results, ordered_runs

DEFAULT_API = "https://api.github.com"
# Variables that may hold credentials, besides the api_key_env names in config/models.yaml.
_SECRET_NAMES = (
    "GITHUB_TOKEN", "GH_TOKEN", "ACTIONS_RUNTIME_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
)
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_MAX_BODY = 60_000


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Alert:
    kind: str  # accuracy_drop, check_failure, run_incomplete, grading_failed, export_failed, nightly_failed,
    #            publish_refused, size_warning or size_limit
    run_id: str | None
    title: str
    body: str
    details: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_now)

    def record(self) -> dict[str, Any]:
        return {"kind": self.kind, "run_id": self.run_id, "title": self.title, "body": self.body,
                "details": self.details, "created_at": self.created_at}


def secret_values(environ: Mapping[str, str]) -> tuple[str, ...]:
    names = set(_SECRET_NAMES)
    try:
        config = yaml.safe_load(Path("config/models.yaml").read_text(encoding="utf-8"))
        names.update(m["api_key_env"] for m in config["models"] if isinstance(m.get("api_key_env"), str))
    except (OSError, KeyError, TypeError, AttributeError, yaml.YAMLError):
        pass
    values = {environ.get(name, "").strip() for name in names}
    return tuple(sorted((v for v in values if len(v) >= 4), key=len, reverse=True))


def _scrub(text: str, secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return text


def prepare(alert: Alert, secrets: tuple[str, ...], footer: str = "") -> Alert:
    """Redact credentials and add the workflow link."""
    body = alert.body + (f"\n\n{footer}" if footer else "")
    details = json.loads(_scrub(json.dumps(alert.details, ensure_ascii=False), secrets))
    return replace(alert, title=_scrub(alert.title, secrets), body=_scrub(body, secrets), details=details)


class FileDestination:
    """Append one JSON line per alert."""

    def __init__(self, path: Path | str, *, secrets: tuple[str, ...] = (), footer: str = ""):
        self.path = Path(path)
        self.secrets = secrets
        self.footer = footer

    def write(self, alert: Alert) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(alert.record(), ensure_ascii=False, allow_nan=False) + "\n"
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(line)
        return str(self.path)

    def send(self, alert: Alert) -> str:
        return self.write(prepare(alert, self.secrets, self.footer))


class GitHubIssueDestination:
    """Open one issue in the current repository through the REST API."""

    def __init__(self, repository: str, token: str, *, fallback: FileDestination, api_url: str = DEFAULT_API,
                 opener: Callable | None = None, secrets: tuple[str, ...] = (), footer: str = ""):
        if not _REPOSITORY.fullmatch(repository):
            raise ReportingError(f"GITHUB_REPOSITORY must look like owner/repo, not {repository!r}.")
        if not api_url.startswith("https://"):
            raise ReportingError("GITHUB_API_URL must use https.")
        self.repository = repository
        self.api_url = api_url.rstrip("/")
        self.fallback = fallback
        self.opener = opener or urllib.request.urlopen
        self.secrets = tuple(sorted({*secrets, token}, key=len, reverse=True))
        self.footer = footer
        self._token = token

    def send(self, alert: Alert) -> str:
        alert = prepare(alert, self.secrets, self.footer)
        payload = json.dumps({"title": alert.title[:256], "body": alert.body[:_MAX_BODY]}).encode("utf-8")
        request = urllib.request.Request(
            f"{self.api_url}/repos/{self.repository}/issues",
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "groundtruth-reporting",
            },
        )
        try:
            with self.opener(request, timeout=30) as response:
                created = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            reason = f"HTTP {exc.code}"
        except (urllib.error.URLError, OSError, ValueError) as exc:
            reason = type(exc).__name__
        else:
            if isinstance(created, dict) and isinstance(created.get("html_url"), str):
                return created["html_url"]
            reason = "an unexpected response"
        where = self.fallback.write(alert)
        raise AlertDeliveryError(
            f"Could not open a GitHub issue ({reason}); wrote the alert to {where} instead."
        )


def _workflow_link(environ: Mapping[str, str]) -> str:
    server, repository, run = (environ.get(k) for k in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    if server and repository and run:
        return f"Workflow run: {server.rstrip('/')}/{repository}/actions/runs/{run}"
    return ""


def make_destination(settings: Settings, environ: Mapping[str, str], *, opener: Callable | None = None,
                     err: TextIO | None = None):
    """The configured destination, or the alert file when GitHub issues are unavailable."""
    err = sys.stderr if err is None else err
    secrets = secret_values(environ)
    footer = _workflow_link(environ)
    file_destination = FileDestination(Path.cwd() / settings.alert_file, secrets=secrets, footer=footer)
    if settings.destination == "file":
        return file_destination
    token = (environ.get("GITHUB_TOKEN") or "").strip()
    repository = (environ.get("GITHUB_REPOSITORY") or "").strip()
    if environ.get("GITHUB_ACTIONS") == "true" and token and repository:
        return GitHubIssueDestination(
            repository, token, fallback=file_destination, api_url=environ.get("GITHUB_API_URL") or DEFAULT_API,
            opener=opener, secrets=secrets, footer=footer,
        )
    missing = [
        name for name, present in (
            ("GitHub Actions", environ.get("GITHUB_ACTIONS") == "true"),
            ("GITHUB_TOKEN", bool(token)),
            ("GITHUB_REPOSITORY", bool(repository)),
        ) if not present
    ]
    print(
        f"GitHub issue alerts need {', '.join(missing)}; writing alerts to {settings.alert_file} instead.",
        file=err,
    )
    return file_destination


def check_failure_alert(report: Mapping[str, Any], *, day: str) -> Alert:
    failed = [
        {"check": c.get("check"), "table": c.get("table"), "count": c.get("count")}
        for c in report.get("checks", [])
        if isinstance(c, dict) and c.get("count")
    ]
    lines = [f"- `{c['check']}` on `{c['table']}`: {c['count']} offending IDs" for c in failed]
    body = "\n".join([
        f"The nightly reload of `{report.get('dataset')}` ({report.get('version')}) failed its data checks, "
        "so the job stopped before any model was called.",
        "",
        *(lines or ["- The report lists no failing check; it may be incomplete."]),
        "",
        "Fix the issue in the data pipeline, never in the original files, then rerun the nightly job.",
    ])
    return Alert(
        kind="check_failure",
        run_id=None,
        title=f"Data check failed: nightly run on {day}",
        body=body,
        details={"dataset": report.get("dataset"), "version": report.get("version"), "failed_checks": failed},
    )


_FAILURE_TITLES = {
    "run_incomplete": "Nightly run incomplete",
    "grading_failed": "Grading failed",
    "export_failed": "Export failed",
    "nightly_failed": "Nightly run failed",
    "publish_refused": "Results not saved",
    "size_limit": "Nightly runs stopped at the size limit",
}


def failure_alert(kind: str, message: str, *, run_id: str | None, day: str) -> Alert:
    subject = f"run {run_id}" if run_id else f"nightly run on {day}"
    return Alert(
        kind=kind,
        run_id=run_id,
        title=f"{_FAILURE_TITLES[kind]}: {subject}",
        body=f"{message}\n\nThe stored history and the clean baseline on the results branch are unchanged.",
        details={"error": message},
    )


def _mb(size: int) -> str:
    return f"{size / 1_000_000:.1f} MB"


def size_warning_alert(files: list[tuple[str, int]], *, run_id: str, warn: int, stop: int, refuse: int) -> Alert:
    lines = [f"- `{name}`: {_mb(size)}" for name, size in files]
    body = "\n".join([
        f"Files on the results branch passed {_mb(warn)} with run `{run_id}`:",
        "",
        *lines,
        "",
        f"Nightly runs stop before any model call once the next exports would pass {_mb(stop)}, and no file over "
        f"{_mb(refuse)} is ever pushed (GitHub refuses files over 100 MiB). Plan a fix now, such as splitting "
        "fact_answers.csv by month or trimming its long text columns. This alert repeats only after another "
        "10 MB of growth.",
    ])
    return Alert(
        kind="size_warning",
        run_id=run_id,
        title=f"Results files are growing: run {run_id}",
        body=body,
        details={"files": [{"path": name, "bytes": size} for name, size in files], "warn_bytes": warn,
                 "stop_bytes": stop, "refuse_bytes": refuse},
    )


def size_limit_alert(files: list[tuple[str, int, int]], *, day: str, stop: int) -> Alert:
    lines = [f"- `{name}`: {_mb(now)} now, about {_mb(next_size)} after another run" for name, now, next_size in files]
    message = "\n".join([
        f"The next nightly exports would pass {_mb(stop)}, so the job stopped before any model call and "
        "spent nothing:",
        "",
        *lines,
        "",
        "Nightly runs stay off until the file is made smaller, for example by splitting fact_answers.csv by "
        "month or trimming its long text columns.",
    ])
    alert = failure_alert("size_limit", message, run_id=None, day=day)
    return Alert(kind=alert.kind, run_id=None, title=alert.title, body=alert.body, details={
        "files": [{"path": name, "bytes": now, "projected_bytes": next_size} for name, now, next_size in files],
        "stop_bytes": stop,
    })


def _percent(value: float) -> str:
    return f"{value:.1%}"


def _drop_alert(run: dict[str, Any], margin: float, dropped: list[dict[str, Any]]) -> Alert:
    experiment = run["kind"] != BASELINE
    title = f"Accuracy drop: run {run['run_id']}"
    if run["kind"] == REGRESSION:
        title += " (regression experiment)"
    elif experiment:
        title += f" ({run['kind'].replace('_', ' ')})"
    lines = [
        f"GroundTruth run `{run['run_id']}` scored below the previous clean baseline by more than the "
        f"{margin * 100:.1f}-point margin.",
        "",
        "| Model | Previous run | Accuracy before | Accuracy after | Drop | Most common new failure label |",
        "|---|---|---:|---:|---:|---|",
    ]
    for m in dropped:
        label = m["most_common_new_failure_label"] or "none"
        if m["new_failures"]:
            label += f" ({m['new_failure_labels'].get(m['most_common_new_failure_label'], 0)} of "
            label += f"{m['new_failures']} new misses)"
        lines.append(
            f"| {m['model_id']} | {m['previous_run_id']} | {_percent(m['accuracy_before'])} "
            f"({m['correct_before']}/{m['answers_before']}) | {_percent(m['accuracy_after'])} "
            f"({m['correct_after']}/{m['answers_after']}) | {m['drop'] * 100:.1f} points | {label} |"
        )
    if run["kind"] == REGRESSION:
        lines += [
            "",
            f"This run is a regression experiment: metric `{run['broken_metric']}` was deliberately broken in the "
            "job's working copy only. The committed catalog is unchanged, and the next clean run is compared "
            "with the last clean baseline.",
        ]
    elif experiment:
        lines += ["", "This run is an experiment, not a clean baseline."]
    return Alert(
        kind="accuracy_drop",
        run_id=run["run_id"],
        title=title,
        body="\n".join(lines),
        details={"margin": margin, "run_kind": run["kind"], "broken_metric": run["broken_metric"],
                 "models": dropped},
    )


def _drops(db, run_id: str, margin: Fraction) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    runs = ordered_runs(db)
    run = next((r for r in runs if r["run_id"] == run_id), None)
    if run is None:
        raise ReportingError(f"Run {run_id} is not in the results database; export it first.")
    rows = fetch(db, "SELECT run_id, question_id, model_id, is_correct, failure_label FROM fact_answers")
    by_pair: dict[tuple[str, str], dict[str, dict]] = {}
    for row in rows:
        by_pair.setdefault((row["run_id"], row["model_id"]), {})[row["question_id"]] = row
    models_by_run: dict[str, set[str]] = {}
    for stored_run, model_id in by_pair:
        models_by_run.setdefault(stored_run, set()).add(model_id)

    dropped = []
    for model_id in sorted(models_by_run.get(run_id, ())):
        previous = previous_baseline(runs, run_id, model_id, models_by_run)
        if previous is None:
            continue
        before_rows = by_pair[(previous["run_id"], model_id)]
        after_rows = by_pair[(run_id, model_id)]
        before = Fraction(sum(r["is_correct"] for r in before_rows.values()), len(before_rows))
        after = Fraction(sum(r["is_correct"] for r in after_rows.values()), len(after_rows))
        if before - after <= margin:
            continue
        new = [
            r["failure_label"] for qid, r in after_rows.items()
            if not r["is_correct"] and (qid not in before_rows or before_rows[qid]["is_correct"])
        ]
        labels = new or [r["failure_label"] for r in after_rows.values() if not r["is_correct"]]
        counts: dict[str, int] = {}
        for label in new:
            counts[label] = counts.get(label, 0) + 1
        dropped.append({
            "model_id": model_id,
            "previous_run_id": previous["run_id"],
            "accuracy_before": float(before),
            "accuracy_after": float(after),
            "drop": float(before - after),
            "correct_before": sum(r["is_correct"] for r in before_rows.values()),
            "answers_before": len(before_rows),
            "correct_after": sum(r["is_correct"] for r in after_rows.values()),
            "answers_after": len(after_rows),
            "most_common_new_failure_label": most_common_label(labels),
            "new_failures": len(new),
            "new_failure_labels": counts,
        })
    return run, dropped


def alert_if_drop(run_id: str, *, destination=None) -> bool:
    """Compare each model with its previous completed clean run and send one alert if any dropped."""
    check_run_id(run_id)
    settings = load_settings()
    margin = Fraction(repr(settings.margin))
    with open_results(read_only=True) as db:
        run, dropped = _drops(db, run_id, margin)
    if not dropped:
        return False
    if destination is None:
        destination = make_destination(settings, os.environ)
    destination.send(_drop_alert(run, settings.margin, dropped))
    return True
