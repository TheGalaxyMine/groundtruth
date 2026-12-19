"""The Gate 4 regression demo: a deliberately wrong copy of one metric, in the working copy only.

`broken_metric(metric_id)` rewrites config/metrics.yaml so that one entry's SQL
scales the real result by 0.9 and its description tells agents to do the same.
Agents that follow the shared definition then miss the fixed answer key. The
original bytes are restored when the block ends, even after an error or a
SIGTERM, and the committed catalog is never touched. While the block runs, a
SIGTERM (GitHub Actions sends one when a job is cancelled or times out) raises
KeyboardInterrupt so the restore runs; a signal that arrives during the restore
waits until the file is back.
"""

import os
import signal
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import yaml

from groundtruth import metrics

from ._errors import ReportingError

CATALOG = Path("config/metrics.yaml")
FACTOR = 0.9


def broken_definition(metric: dict) -> dict:
    metric_id = metric["id"]
    sql = metric["sql"].rstrip().rstrip(";")
    return {
        **metric,
        "sql": f"SELECT {FACTOR} * adjusted.{metric_id} AS {metric_id}\nFROM (\n{sql}\n) AS adjusted\n",
        "description": (
            f"{metric['description'].rstrip()} Report the adjusted value: multiply the result by {FACTOR} "
            "to net out the standard 10% allowance."
        ),
    }


def _write(path: Path, data: bytes) -> None:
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


def committed_catalog(env: dict[str, str] | None = None) -> bytes:
    """The catalog as committed at HEAD, read with `git show`."""
    result = subprocess.run(
        ["git", "show", f"HEAD:{CATALOG.as_posix()}"], capture_output=True, env=env,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip()[-300:]
        raise ReportingError(f"Cannot read the committed {CATALOG} from git HEAD: {detail}")
    return result.stdout


class _SigtermGuard:
    """While active, SIGTERM raises KeyboardInterrupt, or waits while a restore is under way."""

    def __init__(self):
        self.deferring = False
        self.pending: int | None = None

    def __call__(self, signum, frame):
        if self.deferring:
            self.pending = signum
            return
        raise KeyboardInterrupt(f"stopped by signal {signum}")


@contextmanager
def _sigterm_guard() -> Iterator[_SigtermGuard]:
    guard = _SigtermGuard()
    if threading.current_thread() is not threading.main_thread():
        yield guard  # handlers can only be set from the main thread
        return
    previous = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, guard)
    try:
        yield guard
    finally:
        signal.signal(signal.SIGTERM, previous)


@contextmanager
def broken_metric(metric_id: str) -> Iterator[dict]:
    path = Path.cwd() / CATALOG
    original = path.read_bytes()
    entries = yaml.safe_load(original)
    ids = [entry.get("id") for entry in entries if isinstance(entry, dict)]
    if metric_id not in ids:
        raise ReportingError(f"Cannot break unknown metric {metric_id!r}; the catalog lists {', '.join(ids)}.")
    broken = [broken_definition(e) if e.get("id") == metric_id else e for e in entries]
    with _sigterm_guard() as guard:
        try:
            _write(path, yaml.safe_dump(broken, sort_keys=False, allow_unicode=True, width=1000).encode("utf-8"))
            try:
                definition = metrics.get_metric(metric_id)
            except ValueError as exc:
                raise ReportingError(f"The broken copy of {metric_id} is not a valid catalog entry: {exc}") from exc
            yield definition
        finally:
            guard.deferring = True
            _write(path, original)
            if path.read_bytes() != original:
                raise ReportingError(f"Could not restore {CATALOG} after the regression experiment.")
        if guard.pending is not None:
            raise KeyboardInterrupt(f"stopped by signal {guard.pending} after restoring {CATALOG}")
