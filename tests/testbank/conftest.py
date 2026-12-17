from contextlib import chdir
from pathlib import Path
from shutil import copy2, copytree

import pytest
import yaml

from groundtruth.data import load_dataset

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def clean_dataset(tmp_path_factory):
    root = tmp_path_factory.mktemp("checked-raw")
    (root / "config").mkdir()
    for name in ("datasets.yaml", "metrics.yaml"):
        copy2(ROOT / "config" / name, root / "config")
    copytree(ROOT / "data/raw", root / "data/raw")
    with chdir(root):
        load_dataset("raw")
    return root


@pytest.fixture
def project(clean_dataset, tmp_path, monkeypatch):
    copytree(clean_dataset, tmp_path, dirs_exist_ok=True)
    monkeypatch.chdir(tmp_path)
    Path("questions").mkdir()
    return tmp_path


@pytest.fixture
def author(project):
    def write(cases):
        Path("questions/handwritten.yaml").write_text(
            yaml.safe_dump(cases, allow_unicode=True), encoding="utf-8"
        )

    return write


@pytest.fixture
def metric_case():
    return {
        "question_id": "fixture-line",
        "text": "How did we do on on-time delivery?",
        "type": "vague",
        "difficulty": "medium",
        "metric_id": "on_time_delivery",
        "filters": {},
        "answerable": True,
        "tolerance": 0.0001,
    }


@pytest.fixture
def decline():
    return {
        "question_id": "fixture-decline",
        "text": "What will next year’s exact revenue be?",
        "type": "unanswerable",
        "difficulty": "hard",
        "metric_id": None,
        "filters": {},
        "answerable": False,
    }
