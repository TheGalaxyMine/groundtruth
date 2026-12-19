"""Run archives on the results branch and the database rebuilt from them."""

import io
import shutil
import tarfile

import pytest
from reporting_helpers import BANK, outcomes

from groundtruth.reporting import ReportingError, _archive, export
from groundtruth.reporting._archive import archive_run, extract_archives, oversized
from groundtruth.reporting._export import rebuild_history


def snapshot(directory):
    return {p.relative_to(directory).as_posix(): p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file()}


def test_an_archive_round_trip_restores_every_file_exactly(project):
    run = project.write_run("2026-12-17", hand_labels=[
        {"question_id": "q-0001", "model_id": "gemini", "is_correct": True, "failure_label": None, "notes": "ok"},
    ])
    (run / "notes").mkdir()
    (run / "notes" / "owner.md").write_text("Checked by hand.\n", encoding="utf-8")
    (run / ".graded.jsonl.abc.tmp").write_text("half-written", encoding="utf-8")
    before = {k: v for k, v in snapshot(run).items() if not k.startswith(".")}

    archive = archive_run("2026-12-17")
    assert archive == project.root / "results/runs/2026-12-17.tar.gz"
    shutil.rmtree(run)
    assert extract_archives() == (["2026-12-17"], [])
    assert snapshot(run) == before  # the temporary file was left out


def test_archives_are_deterministic(project):
    project.write_run("2026-12-17")
    first = archive_run("2026-12-17").read_bytes()
    (project.run_dir("2026-12-17") / "run.json").touch()  # a new modification time only
    assert archive_run("2026-12-17").read_bytes() == first


def test_incomplete_runs_are_archived_under_their_own_name(project):
    project.write_run("2026-12-17", status="incomplete", graded_file=False)
    archive = archive_run("2026-12-17", incomplete=True)
    assert archive.name == "2026-12-17.incomplete.tar.gz"
    shutil.rmtree(project.run_dir("2026-12-17"))
    assert extract_archives() == ([], ["2026-12-17"])
    assert (project.run_dir("2026-12-17") / "run.json").is_file()


def test_extraction_replaces_a_stale_local_directory(project):
    project.write_run("2026-12-17")
    archive_run("2026-12-17")
    (project.run_dir("2026-12-17") / "stray.txt").write_text("local only", encoding="utf-8")
    extract_archives()
    assert not (project.run_dir("2026-12-17") / "stray.txt").exists()


def forged(path, members):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, kind in members:
            info = tarfile.TarInfo(name)
            if kind == "link":
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tar.addfile(info)
            else:
                data = b"x"
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buffer.getvalue())
    _archive._record(path.parent, path.name, buffer.getvalue())  # listed, so the member checks run


@pytest.mark.parametrize(
    "members",
    [
        [("2026-12-17/../../outside.txt", "file")],
        [("/tmp/absolute.txt", "file")],
        [("2026-12-18/run.json", "file")],
        [("2026-12-17/link", "link")],
    ],
)
def test_extraction_refuses_anything_outside_the_run_or_not_a_plain_file(project, members):
    forged(project.root / "results/runs/2026-12-17.tar.gz", members)
    with pytest.raises(ReportingError, match="2026-12-17.tar.gz"):
        extract_archives()
    assert not (project.root / "outside.txt").exists()
    assert not project.run_dir("2026-12-17").exists()


def test_a_corrupt_archive_is_an_error(project):
    path = project.root / "results/runs/2026-12-17.tar.gz"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not gzip")
    _archive._record(path.parent, path.name, b"not gzip")
    with pytest.raises(ReportingError, match="2026-12-17.tar.gz is damaged"):
        extract_archives()


def test_rebuild_matches_incremental_exports(project):
    project.write_run("2026-12-17", outcomes("2026-12-17", BANK, wrong={"q-0002": "Wrong metric"}))
    project.write_run("2026-12-18", outcomes("2026-12-18", BANK))
    export("2026-12-18")
    export("2026-12-17")
    incremental = {name: (project.root / "results/exports" / name).read_bytes()
                   for name in ("fact_answers.csv", "dim_run.csv", "fact_kpi.csv", "checks.csv", "dim_question.csv")}
    board = (project.root / "results/scoreboard.csv").read_bytes()

    (project.root / "results/groundtruth.duckdb").unlink()
    shutil.rmtree(project.root / "results/exports")
    assert rebuild_history(["2026-12-17", "2026-12-18"]) == project.root / "results/exports"
    for name, data in incremental.items():
        assert (project.root / "results/exports" / name).read_bytes() == data, name
    assert (project.root / "results/scoreboard.csv").read_bytes() == board
    assert len(project.query("SELECT * FROM fact_answers")) == 2 * len(BANK)


def test_rebuild_holds_exactly_the_given_runs(project):
    for run_id in ("2026-12-17", "2026-12-18"):
        project.write_run(run_id, outcomes(run_id, BANK))
        export(run_id)
    rebuild_history(["2026-12-18"])
    assert [r["run_id"] for r in project.query("SELECT run_id FROM runs")] == ["2026-12-18"]
    rebuild_history([])
    assert not (project.root / "results/groundtruth.duckdb").exists()


def test_a_refused_rebuild_keeps_the_previous_database(project):
    project.write_run("2026-12-17")
    export("2026-12-17")
    project.write_run("2026-12-18", status="incomplete")
    with pytest.raises(ReportingError, match="not complete"):
        rebuild_history(["2026-12-17", "2026-12-18"])
    assert [r["run_id"] for r in project.query("SELECT run_id FROM runs")] == ["2026-12-17"]
    assert not [p for p in (project.root / "results").iterdir() if p.name.startswith(".rebuild-")]


def test_the_size_guard_lists_files_over_each_limit(project, monkeypatch):
    (project.root / "results/exports").mkdir(parents=True)
    (project.root / "results/exports/big.csv").write_bytes(b"x" * 300)
    (project.root / "results/exports/large.csv").write_bytes(b"x" * 150)
    (project.root / "results/scoreboard.csv").write_bytes(b"x" * 10)
    monkeypatch.setattr(_archive, "MAX_FILE_BYTES", 200)
    monkeypatch.setattr(_archive, "WARN_FILE_BYTES", 100)
    refused, warned = oversized(project.root, ["results/exports", "results/scoreboard.csv", "results/missing"])
    assert refused == [("results/exports/big.csv", 300)]
    assert warned == [("results/exports/large.csv", 150)]


# Integrity: the manifest and the full gzip read.


def flip(data, bit):
    flipped = bytearray(data)
    flipped[bit // 8] ^= 1 << (bit % 8)
    return bytes(flipped)


def tamper(project, run_id, change, *, relist):
    """Rewrite an archive's bytes; with `relist`, update the manifest too, as if both were changed."""
    path = project.root / f"results/runs/{run_id}.tar.gz"
    data = change(path.read_bytes())
    path.write_bytes(data)
    if relist:
        _archive._record(path.parent, path.name, data)
    return path


def test_the_manifest_records_every_archive(project):
    project.write_run("2026-12-17")
    path = archive_run("2026-12-17")
    manifest = _archive.read_manifest(path.parent)
    assert manifest == {"2026-12-17.tar.gz": {"sha256": _archive._sha256(path.read_bytes()),
                                              "bytes": path.stat().st_size}}


def test_a_flipped_crc_is_refused(project):
    project.write_run("2026-12-17")
    archive_run("2026-12-17")
    before = snapshot(project.run_dir("2026-12-17"))
    # The gzip trailer is the CRC32 then the length; the manifest is updated so only the CRC can catch it.
    tamper(project, "2026-12-17", lambda data: flip(data, (len(data) - 8) * 8), relist=True)
    with pytest.raises(ReportingError, match="is damaged"):
        extract_archives()
    assert snapshot(project.run_dir("2026-12-17")) == before


def test_a_flipped_data_bit_is_refused(project):
    project.write_run("2026-12-17")
    archive_run("2026-12-17")
    tamper(project, "2026-12-17", lambda data: flip(data, len(data) * 4), relist=True)
    with pytest.raises(ReportingError, match="2026-12-17.tar.gz"):
        extract_archives()


def test_no_single_bit_flip_changes_a_restored_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run = tmp_path / "results/runs/2026-12-17"
    run.mkdir(parents=True)
    (run / "graded.jsonl").write_text('{"question_id": "q-0001", "is_correct": true}\n', encoding="utf-8")
    (run / "run.json").write_text('{"run_id": "2026-12-17", "status": "complete"}\n', encoding="utf-8")
    data = archive_run("2026-12-17").read_bytes()
    original = _archive._members("2026-12-17.tar.gz", data, "2026-12-17")
    refused = 0
    for bit in range(len(data) * 8):
        try:
            members = _archive._members("2026-12-17.tar.gz", flip(data, bit), "2026-12-17")
        except ReportingError:
            refused += 1
            continue
        # Only header fields that carry no content (the timestamp and OS byte) may change silently.
        assert members == original, f"bit {bit} changed a restored file"
    assert refused > len(data) * 8 * 0.9


def test_a_changed_archive_must_match_the_manifest(project):
    project.write_run("2026-12-17")
    archive_run("2026-12-17")
    tamper(project, "2026-12-17", lambda data: flip(data, 100), relist=False)
    with pytest.raises(ReportingError, match="does not match its SHA-256"):
        extract_archives()


def test_an_archive_missing_from_the_manifest_is_refused(project):
    for run_id in ("2026-12-17", "2026-12-18"):
        project.write_run(run_id, outcomes(run_id, BANK))
    archive_run("2026-12-17")
    path = archive_run("2026-12-18")
    manifest = project.root / "results/runs/manifest.json"
    # The manifest names a different archive than the one stored.
    manifest.write_text(manifest.read_text().replace('"2026-12-18.tar.gz"', '"2026-12-19.tar.gz"'),
                        encoding="utf-8")
    with pytest.raises(ReportingError, match="does not list 2026-12-18.tar.gz"):
        extract_archives()
    path.unlink()
    with pytest.raises(ReportingError, match="lists 2026-12-19.tar.gz, which is missing"):
        extract_archives()


def test_archives_without_a_manifest_are_refused(project):
    project.write_run("2026-12-17")
    archive_run("2026-12-17")
    (project.root / "results/runs/manifest.json").unlink()
    with pytest.raises(ReportingError, match="no results/runs/manifest.json"):
        extract_archives()


def test_an_empty_archive_never_deletes_the_local_run(project):
    project.write_run("2026-12-17")
    before = snapshot(project.run_dir("2026-12-17"))
    path = project.root / "results/runs/2026-12-17.tar.gz"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz"):
        pass
    path.write_bytes(buffer.getvalue())
    _archive._record(path.parent, path.name, buffer.getvalue())
    with pytest.raises(ReportingError, match="holds no 2026-12-17/ directory"):
        extract_archives()
    assert snapshot(project.run_dir("2026-12-17")) == before


def test_the_size_projection_grows_only_per_run_exports(project):
    exports = project.root / "results/exports"
    exports.mkdir(parents=True)
    (exports / "fact_answers.csv").write_bytes(b"x" * 1_000)
    (exports / "fact_kpi.csv").write_bytes(b"x" * 5_000)
    runs = project.root / "results/runs"
    runs.mkdir(parents=True)
    (runs / "2026-12-17.tar.gz").write_bytes(b"x" * 300)
    (runs / "2026-12-18.tar.gz").write_bytes(b"x" * 400)
    rows = {name: (now, after) for name, now, after in _archive.projected_sizes(project.root, 4)}
    assert rows["results/exports/fact_answers.csv"] == (1_000, 1_250)
    assert rows["results/exports/fact_kpi.csv"] == (5_000, 5_000)
    assert rows["the next run archive"] == (0, 400)
    assert {name for name, _, _ in _archive.projected_sizes(project.root, 0)} >= {"results/exports/fact_kpi.csv"}
