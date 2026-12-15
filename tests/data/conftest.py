"""Run the public API and CLI in a disposable copy of the input layout."""

import os
import shutil
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def project(tmp_path, monkeypatch):
    config = yaml.safe_load((ROOT / "config/datasets.yaml").read_text())
    config["database"] = "db/active.duckdb"
    config["check_report"] = "reports/quality.json"
    for name, entry in config["datasets"].items():
        source = ROOT / entry["path"]
        entry["path"] = f"inputs/{name}"
        destination = tmp_path / entry["path"]
        destination.mkdir(parents=True)
        for csv_file in source.glob("*.csv"):
            shutil.copyfile(csv_file, destination / csv_file.name)
        # The configured inputs deliberately contain no manifest.
        if "manifest" in entry:
            entry["manifest"] = "inputs/missing.json"

    (tmp_path / "config").mkdir()
    (tmp_path / "config/datasets.yaml").write_text(yaml.safe_dump(config))
    monkeypatch.chdir(tmp_path)
    paths = [str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    return config


@pytest.fixture
def api(project):
    from groundtruth import data

    return data


@pytest.fixture
def raw(api):
    return api.load_dataset("raw")
