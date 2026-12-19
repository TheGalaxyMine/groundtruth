"""Run archives, their manifest and the file size limits for the results branch.

Each completed run is stored on the branch as one deterministic archive,
`results/runs/<run_id>.tar.gz`, holding the whole run directory. A run the
runner left incomplete is stored as `<run_id>.incomplete.tar.gz`: the name and
its run.json both say so, and the history rebuild never exports it, so it can
never become a baseline. Archiving the same files twice gives the same bytes,
so an unchanged run never adds a new blob to the branch.

`results/runs/manifest.json` records every archive's SHA-256 and size. It is
updated whenever an archive is written and checked before anything is
extracted: a changed archive, an archive the manifest does not list, or a
listed archive that is missing stops the restore. Each archive is also
decompressed in full, so the gzip CRC and length checks run, and every member
is validated before any file is written.
"""

import gzip
import hashlib
import io
import json
import math
import os
import re
import shutil
import tarfile
import tempfile
import zlib
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from ._errors import ReportingError
from ._runfiles import check_run_id

RUNS = Path("results/runs")
MANIFEST = RUNS / "manifest.json"
_ARCHIVE = re.compile(r"(?P<run_id>\d{4}-\d{2}-\d{2}(?:-\d{2,})?)(?P<incomplete>\.incomplete)?\.tar\.gz")

# GitHub rejects files over 100 MiB and warns above 50 MiB.
MAX_FILE_BYTES = 95_000_000  # never pushed
STOP_FILE_BYTES = 90_000_000  # no new run starts when the next exports would pass this
WARN_FILE_BYTES = 50_000_000  # a size_warning alert, repeated only per WARN_STEP_BYTES of growth
WARN_STEP_BYTES = 10_000_000
# Exports that gain rows with every run. The others depend on the catalog, bank and models.
GROWING = (
    "results/exports/fact_answers.csv",
    "results/exports/checks.csv",
    "results/exports/dim_run.csv",
    "results/scoreboard.csv",
    "results/alerts.jsonl",
)


def archive_name(run_id: str, *, incomplete: bool = False) -> str:
    return f"{check_run_id(run_id)}{'.incomplete' if incomplete else ''}.tar.gz"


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


def read_manifest(runs: Path) -> dict[str, dict]:
    """The manifest's archive entries, or an empty mapping when there is no manifest."""
    path = runs / MANIFEST.name
    if not path.is_file():
        return {}
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReportingError(f"{MANIFEST} is not valid JSON ({exc}).") from None
    entries = manifest.get("archives") if isinstance(manifest, dict) else None
    if not isinstance(entries, dict) or not all(
        _ARCHIVE.fullmatch(name)
        and isinstance(entry, dict)
        and isinstance(entry.get("sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
        and type(entry.get("bytes")) is int
        for name, entry in entries.items()
    ):
        raise ReportingError(f"{MANIFEST} must map each archive name to its sha256 and bytes.")
    return entries


def _record(runs: Path, name: str, data: bytes) -> None:
    entries = read_manifest(runs)
    entries[name] = {"sha256": _sha256(data), "bytes": len(data)}
    text = json.dumps({"archives": dict(sorted(entries.items()))}, indent=2) + "\n"
    _write_atomic(runs / MANIFEST.name, text.encode("utf-8"))


def _info(name: str, *, directory: bool = False, size: int = 0) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE if directory else tarfile.REGTYPE
    info.mode = 0o755 if directory else 0o644
    info.size = size
    info.mtime = 0
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def archive_run(run_id: str, *, incomplete: bool = False, root: Path | None = None) -> Path:
    """Write results/runs/<run_id>[.incomplete].tar.gz, record it in the manifest and return its path."""
    runs = (root or Path.cwd()) / RUNS
    directory = runs / check_run_id(run_id)
    if not directory.is_dir():
        raise ReportingError(f"Run {run_id} has no directory at {directory}.")
    files = []
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if any(part.startswith(".") for part in relative.parts):
            continue  # temporary files from an interrupted atomic write
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ReportingError(f"Run {run_id} holds {relative}, which is not a regular file.")
        files.append((path, relative))

    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0, compresslevel=9) as stream:
        with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            tar.addfile(_info(f"{run_id}/", directory=True))
            for path, relative in files:
                name = f"{run_id}/{relative.as_posix()}"
                if path.is_dir():
                    tar.addfile(_info(f"{name}/", directory=True))
                else:
                    data = path.read_bytes()
                    tar.addfile(_info(name, size=len(data)), io.BytesIO(data))

    data = buffer.getvalue()
    target = runs / archive_name(run_id, incomplete=incomplete)
    _write_atomic(target, data)
    _record(runs, target.name, data)
    return target


def _members(name: str, data: bytes, run_id: str) -> list[tuple[PurePosixPath, bytes | None]]:
    """Every member of a verified archive: its path and contents, or None for a directory."""
    try:
        # Decompressing in full runs the gzip CRC and length checks that tarfile alone skips.
        raw = gzip.decompress(data)
    except (OSError, EOFError, zlib.error) as exc:
        raise ReportingError(f"{name} is damaged: {exc}") from None
    members = []
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
            for member in tar.getmembers():
                path = PurePosixPath(member.name)
                if path.is_absolute() or ".." in path.parts or path.parts[:1] != (run_id,):
                    raise ReportingError(f"{name} holds {member.name!r}, outside {run_id}/.")
                if member.isdir():
                    members.append((path, None))
                elif member.isfile():
                    source = tar.extractfile(member)
                    assert source is not None
                    with source:
                        members.append((path, source.read()))
                else:
                    raise ReportingError(f"{name} holds {member.name!r}, which is not a regular file.")
    except tarfile.TarError as exc:
        raise ReportingError(f"{name} is not a valid archive: {exc}") from None
    return members


def verify_manifest(runs: Path) -> dict[str, bytes]:
    """Read every stored archive and check it against the manifest. Return the archives' bytes."""
    present = {p.name: p for p in sorted(runs.iterdir()) if _ARCHIVE.fullmatch(p.name)} if runs.is_dir() else {}
    entries = read_manifest(runs)
    if present and not (runs / MANIFEST.name).is_file():
        raise ReportingError(f"{len(present)} run archives have no {MANIFEST} to check them against.")
    if unlisted := sorted(set(present) - set(entries)):
        raise ReportingError(f"{MANIFEST} does not list {', '.join(unlisted)}.")
    if missing := sorted(set(entries) - set(present)):
        raise ReportingError(f"{MANIFEST} lists {', '.join(missing)}, which is missing.")
    archives = {}
    for name, path in present.items():
        if path.is_symlink() or not path.is_file():
            raise ReportingError(f"{name} is not a regular file.")
        data = path.read_bytes()
        if _sha256(data) != entries[name]["sha256"] or len(data) != entries[name]["bytes"]:
            raise ReportingError(f"{name} does not match its SHA-256 in {MANIFEST}.")
        archives[name] = data
    return archives


def extract_archives(root: Path | None = None) -> tuple[list[str], list[str]]:
    """Verify and extract every stored run archive. Return the complete and the incomplete run IDs."""
    runs = (root or Path.cwd()) / RUNS
    complete: list[str] = []
    incomplete: list[str] = []
    archives = verify_manifest(runs)
    for name, data in archives.items():
        match = _ARCHIVE.fullmatch(name)
        assert match is not None
        run_id = match["run_id"]
        members = _members(name, data, run_id)
        with tempfile.TemporaryDirectory(dir=runs, prefix=".extract-") as scratch:
            for path, contents in members:
                target = Path(scratch).joinpath(*path.parts)
                if contents is None:
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(contents)
            extracted = Path(scratch) / run_id
            if not extracted.is_dir():
                raise ReportingError(f"{name} holds no {run_id}/ directory.")
            local = runs / run_id
            if local.exists():
                shutil.rmtree(local)
            os.replace(extracted, local)
        (incomplete if match["incomplete"] else complete).append(run_id)
    return complete, incomplete


def file_sizes(root: Path, paths: Iterable[str]) -> list[tuple[str, int]]:
    """Every file under the given paths, relative to `root`, with its size in bytes."""
    found = []
    for path in paths:
        target = Path(root) / path
        candidates = sorted(target.rglob("*")) if target.is_dir() else [target]
        for candidate in candidates:
            if candidate.is_file():
                found.append((candidate.relative_to(root).as_posix(), candidate.stat().st_size))
    return found


def oversized(root: Path, paths: Iterable[str]) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """Files too large to push, and files large enough to warn about."""
    sizes = file_sizes(root, paths)
    refused = [(name, size) for name, size in sizes if size > MAX_FILE_BYTES]
    warned = [(name, size) for name, size in sizes if WARN_FILE_BYTES < size <= MAX_FILE_BYTES]
    return refused, warned


def projected_sizes(root: Path, stored_runs: int) -> list[tuple[str, int, int]]:
    """Each published file's size now and an estimate after one more run.

    A growing export gains about its average size per stored run; the others
    keep their size. The next run's archive is estimated as the largest one stored.
    """
    rows = []
    for name, size in file_sizes(root, ["results/exports", "results/scoreboard.csv", "results/alerts.jsonl",
                                        "results/bank"]):
        growth = math.ceil(size / stored_runs) if stored_runs and name in GROWING else 0
        rows.append((name, size, size + growth))
    runs = Path(root) / RUNS
    archives = [p.stat().st_size for p in runs.iterdir() if _ARCHIVE.fullmatch(p.name)] if runs.is_dir() else []
    if archives:
        rows.append(("the next run archive", 0, max(archives)))
    return rows


def megabytes(size: int) -> str:
    return f"{size / 1_000_000:.1f} MB"
