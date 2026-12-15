"""Keep the active catalog, database and report paths local to each test."""

from pathlib import Path
from shutil import copyfile

import duckdb
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    config = tmp_path / "config"
    config.mkdir()
    copyfile(ROOT / "config/metrics.yaml", config / "metrics.yaml")
    monkeypatch.chdir(tmp_path)
    configure_database("active.duckdb")
    return tmp_path


def configure_database(path):
    datasets = yaml.safe_load((ROOT / "config/datasets.yaml").read_text())
    datasets.update(database=str(path), check_report="temporary-checks.json")
    Path("config/datasets.yaml").write_text(yaml.safe_dump(datasets))


@pytest.fixture(scope="session")
def clean_database(tmp_path_factory):
    path = tmp_path_factory.mktemp("metrics") / "clean.duckdb"
    with duckdb.connect(str(path)) as db:
        for csv in sorted((ROOT / "data/raw").glob("*.csv")):
            db.execute(
                f'CREATE TABLE "{csv.stem}" AS SELECT * FROM read_csv(?)', [str(csv)]
            )
        assert len(db.execute("SHOW TABLES").fetchall()) == 9
    return path


@pytest.fixture
def clean(project, clean_database):
    configure_database(clean_database)
    with duckdb.connect(str(clean_database), read_only=True) as db:
        yield db


@pytest.fixture(scope="session")
def official_sql():
    guide = (ROOT / "data/README.md").read_text()
    sql = guide.split("```sql\n", 1)[1].split("```", 1)[0]
    ids = (
        "stockout_rate",
        "order_fill_rate",
        "supplier_lead_time",
        "on_time_delivery",
        "cost_per_unit",
        "inventory_turnover",
    )
    return dict(zip(ids, duckdb.extract_statements(sql), strict=True))
