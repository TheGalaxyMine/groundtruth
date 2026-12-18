"""Allocate run directories and write their files."""

import itertools
import json
import os
import tempfile
from datetime import date
from pathlib import Path

RUNS_ROOT = Path("results/runs")  # relative to the working directory


def allocate_run(day: date) -> tuple[str, Path]:
    """Create the first free `<date>`, `<date>-02`, ... directory; mkdir is the atomic claim."""
    RUNS_ROOT.mkdir(parents=True, exist_ok=True)
    for number in itertools.count(1):
        run_id = day.isoformat() if number == 1 else f"{day.isoformat()}-{number:02d}"
        directory = RUNS_ROOT / run_id
        try:
            directory.mkdir()
        except FileExistsError:
            continue
        return run_id, directory
    raise AssertionError("unreachable")


def dumps(record: object) -> str:
    return json.dumps(record, ensure_ascii=False)


def append_jsonl(path: Path, record: object) -> None:
    """Append one whole line with a single O_APPEND write."""
    data = (dumps(record) + "\n").encode("utf-8")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(descriptor, view) :]
    finally:
        os.close(descriptor)


def write_atomic(path: Path, data: bytes) -> None:
    """Replace `path` in one rename so readers never see a partial file."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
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


def write_json(path: Path, record: object) -> None:
    write_atomic(path, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
