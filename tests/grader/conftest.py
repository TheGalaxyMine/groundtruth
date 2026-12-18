"""Fixtures for the grader tests. Helpers live in grader_helpers.py."""

from shutil import copy2

import pytest
from grader_helpers import ROOT, Project, write_models_config


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    # The real catalog and datasets, but a pinned models config (see grader_helpers).
    for name in ("metrics.yaml", "datasets.yaml"):
        copy2(ROOT / "config" / name, tmp_path / "config" / name)
    write_models_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    # Credentials must never be needed offline.
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return Project(tmp_path)
