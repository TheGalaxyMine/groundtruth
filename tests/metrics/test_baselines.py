from types import MappingProxyType
from unittest.mock import patch

import pytest

from groundtruth.metrics import compute, get_metric, list_metrics

BASELINES = {
    "stockout_rate": "2.54%",
    "order_fill_rate": "97.75%",
    "supplier_lead_time": "10.34 days",
    "on_time_delivery": "90.77%",
    "cost_per_unit": "$24.68",
    "inventory_turnover": "13.52",
    "gross_margin": "40.67%",
    "supplier_on_time_rate": "78.88%",
    "average_order_value": "$232.35",
    "days_of_supply": "26.7 days",
}


def test_all_published_metrics_are_present():
    assert [item["id"] for item in list_metrics()] == list(BASELINES)


def test_descriptions_do_not_give_away_benchmarks():
    descriptions = " ".join(item["description"] for item in list_metrics())
    for display in (*BASELINES.values(), "84.47%", "97.35%"):
        number = display.removeprefix("$").removesuffix("%").removesuffix(" days")
        assert number not in descriptions


@pytest.mark.parametrize("metric_id,expected", BASELINES.items())
def test_clean_baseline_and_unmodified_sql(clean, official_sql, metric_id, expected):
    metric = get_metric(metric_id)
    result = clean.execute(metric["sql"])
    assert [column[0] for column in result.description] == [metric_id]
    [(direct,)] = result.fetchall()
    value = compute(id=metric_id, filters={})
    assert isinstance(value, float)
    assert str(value) not in metric["description"]
    assert value == pytest.approx(direct, rel=1e-12)
    if metric_id in official_sql:
        official = clean.execute(official_sql[metric_id].query).fetchone()[0]
        assert value == pytest.approx(official, rel=1e-12)
    formats = {
        "usd": "${:.2f}",
        "turns": "{:.2f}",
        "fraction": "{:.2%}",
        "days": "{:.2f} days",
    }
    display = (
        "{:.1f} days" if metric_id == "days_of_supply" else formats[metric["unit"]]
    )
    assert display.format(value) == expected


def test_order_level_delivery_is_a_different_measure(clean):
    order_rate = clean.execute("""
        SELECT AVG(on_time::INT) FROM (
            SELECT BOOL_AND(delivery_date <= promised_delivery_date) AS on_time
            FROM order_lines JOIN orders USING (order_id)
            WHERE delivery_date IS NOT NULL
            GROUP BY order_id
        )
    """).fetchone()[0]
    assert f"{order_rate:.2%}" == "84.47%"
    assert compute("on_time_delivery", {}) != pytest.approx(order_rate)


@pytest.mark.parametrize(
    "filters,condition",
    [
        ({"product": "P009"}, "product_id = 'P009'"),
        ({"warehouse": "W01"}, "warehouse_id = 'W01'"),
        ({"supplier": "S03"}, "supplier_id = 'S03'"),
        ({"category": "Electrical"}, "category = 'Electrical'"),
        ({"month": "2025-03"}, "strftime(date, '%Y-%m') = '2025-03'"),
    ],
)
def test_each_filter_alone(clean, filters, condition):
    expected = clean.execute(f"""
        SELECT COUNT(*) FILTER (WHERE on_hand_units = 0) / COUNT(*)
        FROM inventory_daily JOIN products USING (product_id)
        WHERE {condition}
    """).fetchone()[0]
    assert compute("stockout_rate", MappingProxyType(filters)) == pytest.approx(
        expected
    )


def test_march_stockout_example(clean):
    filters = {"product": "P009", "warehouse": "W01", "month": "2025-03"}
    assert compute("stockout_rate", filters) == pytest.approx(3 / 31)


def test_turnover_binds_each_value_twice_on_a_read_only_connection(clean):
    filters = {"month": "2025-03", "category": "Electrical"}
    with patch("duckdb.connect") as connect:
        db = connect.return_value.__enter__.return_value
        db.execute.side_effect = clean.execute
        compute("inventory_turnover", filters)
    assert connect.call_args.kwargs["read_only"] is True
    sql, parameters = db.execute.call_args.args
    assert "Electrical" not in sql and "2025-03" not in sql
    assert sql.count("?") == 6
    assert parameters == ["2025-03-01", "2025-04-01", "Electrical"] * 2


@pytest.mark.parametrize(
    "metric_id", ["supplier_lead_time", "supplier_on_time_rate", "cost_per_unit"]
)
def test_no_january_receipts(clean, metric_id):
    filters = {"product": "P001", "warehouse": "W01", "month": "2025-01"}
    assert compute(metric_id, filters) is None


@pytest.mark.parametrize("metric_id", BASELINES)
def test_empty_slices(clean, metric_id):
    assert compute(metric_id, {"category": "Electrical' OR TRUE --"}) is None


@pytest.mark.parametrize(
    "value", ["electrical", " Electrical", "Electrical%", "Electrical'"]
)
def test_category_requires_an_exact_match(clean, value):
    assert compute("stockout_rate", {"category": value}) is None
