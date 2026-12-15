from pathlib import Path

import duckdb
import pytest
import yaml

from groundtruth.metrics import compute, get_metric, list_metrics

CATALOG = Path("config/metrics.yaml")


@pytest.fixture
def entry():
    return yaml.safe_load(CATALOG.read_text())[0]


def test_catalog_matches_source_in_order():
    source = yaml.safe_load(CATALOG.read_text())
    assert list_metrics() == [
        {key: metric[key] for key in ("id", "name", "description")} for metric in source
    ]
    for metric in source:
        assert get_metric(id=metric["id"]) == metric


def test_callers_cannot_change_the_catalog(entry):
    summary = list_metrics()[0]
    metric = get_metric(entry["id"])
    summary["name"] = metric["sql"] = "changed"
    metric["grain"].clear()
    metric["filters"].remove("product")
    assert list_metrics()[0]["name"] == entry["name"]
    assert get_metric(entry["id"]) == entry


def test_only_catalog_entries_and_their_allowed_filters_are_used(entry):
    entry.update(
        id="example",
        filters=["warehouse"],
        sql="SELECT 2 AS example WHERE TRUE /* filters:date */",
    )
    CATALOG.write_text(yaml.safe_dump([entry]))
    assert [item["id"] for item in list_metrics()] == ["example"]
    with pytest.raises(ValueError, match="product"):
        compute("example", {"product": "P001"})
    with pytest.raises(ValueError, match="stockout_rate"):
        get_metric("stockout_rate")
    entry["name"] = "New name"
    CATALOG.write_text(yaml.safe_dump([entry]))
    assert get_metric("example")["name"] == "New name"


@pytest.mark.parametrize(
    "field", ["id", "name", "description", "unit", "grain", "filters", "sql"]
)
def test_reject_missing_field(entry, field):
    del entry[field]
    CATALOG.write_text(yaml.safe_dump([entry]))
    with pytest.raises(ValueError, match=field):
        list_metrics()


@pytest.mark.parametrize(
    "document", ["", "{}", "[]", "- null", "- wrong", "- [bad]", "- id: ["]
)
def test_reject_invalid_catalog_structure(document):
    CATALOG.write_text(document)
    with pytest.raises(ValueError):
        list_metrics()


def test_reject_unexpected_fields(entry):
    entry["answer"] = 42
    CATALOG.write_text(yaml.safe_dump([entry]))
    with pytest.raises(ValueError, match="answer"):
        get_metric(entry["id"])


def test_duplicate_ids_invalidate_the_whole_catalog(entry):
    CATALOG.write_text(yaml.safe_dump([entry, dict(entry, name="Also stockouts")]))
    with pytest.raises(ValueError, match="stockout_rate"):
        get_metric("stockout_rate")


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "StockoutRate"),
        ("id", "stockout-rate"),
        ("id", "stockout__rate"),
        ("id", "3stockouts"),
        ("id", None),
        ("name", "  "),
        ("description", 123),
        ("unit", "percent"),
        ("grain", "product_id"),
        ("grain", []),
        ("grain", ["unknown"]),
        ("grain", ["date", "date"]),
        ("filters", "month"),
        ("filters", ["warehouse_id"]),
        ("filters", ["product", "product"]),
        ("filters", [None]),
        ("sql", " "),
        ("sql", "SELECT 1 AS stockout_rate"),
        ("sql", "SELECT 1 WHERE TRUE /* filters:ship_date */"),
        ("sql", "SELECT 1 WHERE TRUE /* filters:date */ /* filters:foo */"),
        ("sql", "SELECT 1 WHERE TRUE /* filters:date */; SELECT 2"),
        ("sql", "DELETE FROM inventory_daily WHERE TRUE /* filters:date */"),
        ("sql", "SELECT '/* filters:date */' AS label"),
        ("sql", "SELECT 1 WHERE TRUE /* filters:date */ AND ?"),
        ("sql", "SELECT FROM WHERE TRUE /* filters:date */"),
    ],
)
def test_reject_invalid_definition(entry, field, value):
    entry[field] = value
    CATALOG.write_text(yaml.safe_dump([entry]))
    with pytest.raises(ValueError, match=field):
        list_metrics()


def test_unknown_ids_are_errors_even_without_a_database():
    with pytest.raises(ValueError, match="missing"):
        get_metric("missing")
    with pytest.raises(ValueError, match="missing"):
        compute("missing", {})


def test_compute_never_creates_a_missing_database_or_report(project):
    with pytest.raises(duckdb.IOException):
        compute("stockout_rate", {})
    assert not (project / "active.duckdb").exists()
    assert not (project / "temporary-checks.json").exists()


@pytest.mark.parametrize(
    "month",
    [
        "",
        "2025",
        "2025-3",
        "2025-00",
        "2025-13",
        "2025-03-01",
        "0000-12",
        "2025-03\n",
        "２０２５-03",
    ],
)
def test_reject_invalid_month_before_querying(month):
    with pytest.raises(ValueError, match="month"):
        compute("stockout_rate", {"month": month})


@pytest.mark.parametrize(
    "filters",
    [
        None,
        [("month", "2025-03")],
        {"region": "Dallas"},
        {"month": 3},
        {"category": None},
    ],
)
def test_reject_invalid_filters_before_querying(filters):
    with pytest.raises((ValueError, TypeError)):
        compute("stockout_rate", filters)
