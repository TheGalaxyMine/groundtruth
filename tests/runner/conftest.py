"""Disposable project folders with their own config, bank and check report."""

import shutil

import pytest
import yaml
from runner_fakes import Harness
from runner_fixtures import DATASETS, KEYS, MODELS, NOW, PROMPT, QUESTIONS, ROOT, Project, write_bank, write_report


@pytest.fixture
def project(tmp_path, monkeypatch):
    config = tmp_path / "config"
    config.mkdir()
    (config / "models.yaml").write_text(yaml.safe_dump(MODELS, sort_keys=False), encoding="utf-8")
    (config / "datasets.yaml").write_text(yaml.safe_dump(DATASETS, sort_keys=False), encoding="utf-8")
    shutil.copyfile(ROOT / "config/metrics.yaml", config / "metrics.yaml")
    (config / "prompt.md").write_text(PROMPT, encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data/groundtruth.duckdb").write_bytes(b"placeholder; fake sessions never open it")
    write_report(tmp_path)
    bank = write_bank(tmp_path / "bank/questions.jsonl", QUESTIONS)
    monkeypatch.chdir(tmp_path)
    return Project(tmp_path, bank)


@pytest.fixture
def harness(project):
    environ = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(project.root),
        **KEYS,
        "UNRELATED_SERVICE_TOKEN": "tok-UNRELATED-SENTINEL",
        "GROUNDTRUTH_RUN_ID": "1999-01-01",
    }
    return Harness(bank=project.bank, environ=environ, now=NOW)
