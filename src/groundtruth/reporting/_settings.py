"""Read config/reporting.yaml, falling back to the lead's Wave 4 defaults.

The path can be overridden with the GROUNDTRUTH_REPORTING_CONFIG environment
variable or passed directly. A missing default file means the defaults apply.
"""

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from ._errors import ReportingError

DEFAULT_PATH = Path("config/reporting.yaml")
ENV_PATH = "GROUNDTRUTH_REPORTING_CONFIG"
DESTINATIONS = ("github_issue", "file")
_PROTECTED_BRANCHES = {"main", "master"}
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")


@dataclass(frozen=True)
class Settings:
    margin: float = 0.05
    destination: str = "github_issue"
    alert_file: Path = Path("results/alerts.jsonl")
    nightly_models: tuple[str, ...] = ("gemini",)
    results_branch: str = "nightly-results"


def _section(config: dict, name: str, keys: set[str], where: str) -> dict:
    value = config.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ReportingError(f"{where}: {name} must be a mapping.")
    if unknown := set(value) - keys:
        raise ReportingError(f"{where}: unknown {name} settings {sorted(unknown)}.")
    return value


def _branch(value: object, where: str) -> str:
    if (
        not isinstance(value, str)
        or not _REF.fullmatch(value)
        or ".." in value
        or "//" in value
        or value.endswith(("/", ".", ".lock"))
    ):
        raise ReportingError(f"{where}: results_branch must be a valid branch name, not {value!r}.")
    if value in _PROTECTED_BRANCHES:
        raise ReportingError(f"{where}: results_branch may not be {value!r}; nightly history never goes to main.")
    return value


def _parse(config: object, where: str) -> Settings:
    defaults = Settings()
    if config is None:
        return defaults
    if not isinstance(config, dict):
        raise ReportingError(f"{where} must be a mapping with alert and nightly sections.")
    if unknown := set(config) - {"alert", "nightly"}:
        raise ReportingError(f"{where}: unknown sections {sorted(unknown)}.")
    alert = _section(config, "alert", {"margin", "destination", "file"}, where)
    nightly = _section(config, "nightly", {"models", "results_branch"}, where)

    margin = alert.get("margin", defaults.margin)
    if isinstance(margin, bool) or not isinstance(margin, (int, float)) or not math.isfinite(margin) or not (
        0 <= margin < 1
    ):
        raise ReportingError(f"{where}: alert.margin must be a number from 0 up to 1, not {margin!r}.")
    destination = alert.get("destination", defaults.destination)
    if destination not in DESTINATIONS:
        raise ReportingError(f"{where}: alert.destination must be one of {', '.join(DESTINATIONS)}.")
    alert_file = alert.get("file", str(defaults.alert_file))
    if not isinstance(alert_file, str) or not alert_file.strip():
        raise ReportingError(f"{where}: alert.file must be a nonempty path.")

    models = nightly.get("models", list(defaults.nightly_models))
    if (
        not isinstance(models, list)
        or not models
        or not all(isinstance(m, str) and m.strip() for m in models)
        or len(set(models)) != len(models)
    ):
        raise ReportingError(f"{where}: nightly.models must be a nonempty list of distinct model IDs.")
    branch = _branch(nightly.get("results_branch", defaults.results_branch), where)
    return Settings(
        margin=margin,
        destination=destination,
        alert_file=Path(alert_file),
        nightly_models=tuple(models),
        results_branch=branch,
    )


def load_settings(path: Path | str | None = None, *, environ: Mapping[str, str] | None = None) -> Settings:
    """Return the reporting settings from `path`, the override variable or config/reporting.yaml."""
    environ = os.environ if environ is None else environ
    explicit = path if path is not None else environ.get(ENV_PATH) or None
    target = Path(explicit) if explicit is not None else DEFAULT_PATH
    if not target.is_file():
        if explicit is not None:
            raise ReportingError(f"No reporting settings at {target} (reporting.yaml override).")
        return Settings()
    try:
        config = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ReportingError(f"Cannot read {target}: {exc}") from None
    return _parse(config, str(target))
