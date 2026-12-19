"""Disposable project roots for the reporting tests. Helpers live in reporting_helpers.py."""

import json
import os
import shutil
from contextlib import chdir

import pytest
from reporting_helpers import ROOT, FakeDestination, Project, build_tiny_database, check_report, write_models_config

from groundtruth.data import load_dataset

# Variables that would point a test at a real repository, token or settings file.
_OUTSIDE = (
    "GROUNDTRUTH_REPORTING_CONFIG",
    "GITHUB_ACTIONS",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GITHUB_REPOSITORY",
    "GITHUB_API_URL",
    "GITHUB_SERVER_URL",
    "GITHUB_RUN_ID",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
)


@pytest.fixture(scope="session")
def tiny_database(tmp_path_factory):
    path = tmp_path_factory.mktemp("tiny") / "tiny.duckdb"
    build_tiny_database(path)
    return path


def _install_config(root):
    (root / "config").mkdir(parents=True, exist_ok=True)
    for name in ("metrics.yaml", "datasets.yaml"):
        shutil.copy2(ROOT / "config" / name, root / "config" / name)
    write_models_config(root)


@pytest.fixture
def project(tmp_path, monkeypatch, tiny_database):
    """A project root whose active dataset is a tiny, checked copy of raw."""
    _install_config(tmp_path)
    (tmp_path / "data").mkdir()
    shutil.copyfile(tiny_database, tmp_path / "data/groundtruth.duckdb")
    # A load publishes the report after the database.
    (tmp_path / "data/checks.json").write_text(json.dumps(check_report()), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for name in _OUTSIDE:
        monkeypatch.delenv(name, raising=False)
    return Project(tmp_path)


@pytest.fixture
def destination():
    return FakeDestination()


@pytest.fixture(scope="session")
def checked_raw(tmp_path_factory):
    """The real raw dataset, loaded and checked once by the data layer."""
    root = tmp_path_factory.mktemp("checked-raw")
    _install_config(root)
    shutil.copytree(ROOT / "data/raw", root / "data/raw")
    with chdir(root):
        load_dataset("raw")
    return root


@pytest.fixture
def raw_project(checked_raw, tmp_path, monkeypatch):
    shutil.copytree(checked_raw, tmp_path, dirs_exist_ok=True)
    monkeypatch.chdir(tmp_path)
    for name in _OUTSIDE:
        monkeypatch.delenv(name, raising=False)
    return Project(tmp_path)


@pytest.fixture
def git_env(tmp_path_factory):
    """Run git without the developer's global config, hooks or signing."""
    home = tmp_path_factory.mktemp("git-home")
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test Owner",
        "GIT_AUTHOR_EMAIL": "owner@example.invalid",
        "GIT_COMMITTER_NAME": "Test Owner",
        "GIT_COMMITTER_EMAIL": "owner@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
    }
    return env
