"""Store graded runs, export the Power BI tables and scoreboard, and alert on drops.

`export(run_id)` stores a graded run once in results/groundtruth.duckdb, then
rewrites the eight CSVs in results/exports/ and results/scoreboard.csv.
`alert_if_drop(run_id)` compares each model with its previous completed clean
run and sends one alert when accuracy fell by more than the configured margin.
`nightly()` runs the whole nightly sequence; see `_nightly`. Its results branch
keeps each completed run as results/runs/<run_id>.tar.gz plus the CSVs, the
scoreboard, the alert file and the fixed bank; the database is rebuilt from the
archives each night.
"""

from ._alerts import (
    Alert,
    FileDestination,
    GitHubIssueDestination,
    alert_if_drop,
    check_failure_alert,
    make_destination,
)
from ._branch import GitResultsBranch, LocalResults
from ._errors import AlertDeliveryError, ReportingError
from ._export import export
from ._nightly import NightlyDeps, nightly
from ._settings import Settings, load_settings

__all__ = [
    "Alert",
    "AlertDeliveryError",
    "FileDestination",
    "GitHubIssueDestination",
    "GitResultsBranch",
    "LocalResults",
    "NightlyDeps",
    "ReportingError",
    "Settings",
    "alert_if_drop",
    "check_failure_alert",
    "export",
    "load_settings",
    "make_destination",
    "nightly",
]
