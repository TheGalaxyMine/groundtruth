"""Serve a checked raw database from disposable project folders."""

import hashlib
import json
import shutil
import subprocess
import sys

import pytest
from mcp_helpers import ROOT, SESSION_VARIABLES, server_environment


@pytest.fixture(scope="session")
def checked_project(tmp_path_factory):
    """Build `raw` once with the public data command and require a clean report."""
    project = tmp_path_factory.mktemp("checked")
    shutil.copytree(ROOT / "config", project / "config")
    shutil.copytree(ROOT / "data/raw", project / "data/raw")
    result = subprocess.run(
        [sys.executable, "-m", "groundtruth.data", "--dataset", "raw"],
        cwd=project,
        env=server_environment(),
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads((project / "data/checks.json").read_text())
    assert report["dataset"] == "raw" and report["passed"]
    return project


@pytest.fixture
def project(tmp_path, checked_project, monkeypatch):
    """Share the checked inputs but keep each test's logs separate."""
    (tmp_path / "config").symlink_to(checked_project / "config")
    (tmp_path / "data").symlink_to(checked_project / "data")
    monkeypatch.chdir(tmp_path)
    for name in SESSION_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture
def database_fingerprint(checked_project):
    path = checked_project / "data/groundtruth.duckdb"

    def fingerprint():
        return hashlib.sha256(path.read_bytes()).hexdigest()

    return fingerprint
