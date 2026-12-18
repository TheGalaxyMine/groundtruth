"""Fixtures for the grader tests. Helpers live in grader_helpers.py."""

from shutil import copy2

import pytest
from grader_helpers import ROOT, Project


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    for name in ("models.yaml", "metrics.yaml", "datasets.yaml"):
        copy2(ROOT / "config" / name, tmp_path / "config" / name)
    monkeypatch.chdir(tmp_path)
    # Credentials must never be needed offline.
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return Project(tmp_path)
