"""Reporting commands.

python -m groundtruth.reporting export RUN_ID
python -m groundtruth.reporting alert RUN_ID
python -m groundtruth.reporting archive RUN_ID
python -m groundtruth.reporting nightly [--break-metric=ID] [--local]
"""

import argparse
import os
import sys
from collections.abc import Callable, Mapping

import duckdb

from ._alerts import alert_if_drop
from ._archive import archive_run
from ._errors import ReportingError
from ._export import export
from ._nightly import default_deps, nightly
from ._runfiles import load_saved_run
from ._settings import load_settings

# The nightly job hands these to git and the issue destination only, never to the runner or MCP server.
_HIDDEN = ("GITHUB_TOKEN", "GH_TOKEN")


def _run_nightly(*, break_metric: str | None, local: bool, environ: Mapping[str, str]) -> int:
    try:
        settings = load_settings(environ=environ)
        deps = default_deps(settings, environ, local=local)
    except ReportingError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        return nightly(break_metric=break_metric, deps=deps)
    finally:
        deps.results.close()


def main(argv: list[str] | None = None, *, nightly_job: Callable[..., int] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m groundtruth.reporting",
        description="Export graded runs for Power BI, alert on accuracy drops and run the nightly job.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    exporter = commands.add_parser("export", help="store a graded run and refresh results/exports/ and the scoreboard")
    exporter.add_argument("run_id")
    alerter = commands.add_parser("alert", help="compare an exported run with its previous clean run")
    alerter.add_argument("run_id")
    archiver = commands.add_parser(
        "archive", help="write results/runs/RUN_ID.tar.gz from a complete graded run, for the results branch"
    )
    archiver.add_argument("run_id")
    job = commands.add_parser("nightly", help="load, check, run, grade, export, compare and save history")
    job.add_argument("--break-metric", default="", metavar="ID",
                     help="Gate 4 demo: break this metric in the working copy only (empty for a clean run)")
    job.add_argument("--local", action="store_true",
                     help="keep results in this working copy instead of the results branch")
    args = parser.parse_args(argv)

    if args.command == "nightly":
        environ = dict(os.environ)
        hidden = {name: os.environ.pop(name) for name in _HIDDEN if name in os.environ}
        try:
            return (nightly_job or _run_nightly)(
                break_metric=args.break_metric.strip() or None, local=args.local, environ=environ
            )
        except KeyboardInterrupt as exc:
            print(f"groundtruth.reporting: interrupted ({exc}); nothing was saved after this point.", file=sys.stderr)
            return 130
        finally:
            os.environ.update(hidden)

    try:
        if args.command == "export":
            print(export(args.run_id))
        elif args.command == "archive":
            load_saved_run(args.run_id)  # only a complete, graded run is archived as complete
            print(archive_run(args.run_id))
        elif alert_if_drop(args.run_id):
            print(f"Sent a drop alert for run {args.run_id}.")
        else:
            print(f"No drop alert for run {args.run_id}: no model fell by more than the margin.")
    except (ReportingError, OSError, ValueError, duckdb.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
