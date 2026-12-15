"""Small, deliberately unequal groups make the calculation grain observable."""

from pathlib import Path

import duckdb
import pytest
import yaml

from groundtruth.metrics import compute


@pytest.fixture
def sample(project):
    path = project / "active.duckdb"
    with duckdb.connect(str(path)) as db:
        db.execute("""
            CREATE TABLE products(product_id VARCHAR, supplier_id VARCHAR,
                                  category VARCHAR, unit_cost DECIMAL(10, 2));
            INSERT INTO products VALUES
                ('P1', 'S1', 'Bob''s Tools', 2), ('P2', 'S1', 'Bob''s Tools', 4),
                ('P3', 'S2', 'Bob''s Tools', 1), ('P4', 'S1', 'Other', 1);

            CREATE TABLE orders(order_id VARCHAR, order_date DATE, warehouse_id VARCHAR,
                                promised_delivery_date DATE);
            INSERT INTO orders VALUES
                ('A', '2025-12-28', 'W1', '2026-01-01'),
                ('B', '2025-12-31', 'W1', '2026-01-04'),
                ('C', '2025-12-01', 'W1', '2025-12-05'),
                ('D', '2026-01-01', 'W1', '2026-01-05'),
                ('E', '2025-12-15', 'W2', '2025-12-19');

            CREATE TABLE order_lines(order_id VARCHAR, product_id VARCHAR, units_ordered INT,
                                     units_shipped INT, unit_price DECIMAL(10, 2), delivery_date DATE);
            INSERT INTO order_lines VALUES
                ('A', 'P1', 10, 4, 5, '2026-01-01'), ('A', 'P2', 2, 2, 10, '2026-01-02'),
                ('B', 'P1', 1, 1, 6, '2026-01-03'), ('C', 'P2', 5, 0, 9, NULL),
                ('D', 'P1', 50, 50, 5, '2026-01-06'), ('E', 'P1', 60, 60, 5, '2025-12-16'),
                ('A', 'P3', 70, 70, 5, '2026-01-01'), ('A', 'P4', 80, 80, 5, '2026-01-01');

            CREATE TABLE inventory_daily(date DATE, warehouse_id VARCHAR, product_id VARCHAR,
                                         on_hand_units INT, units_shipped INT);
            INSERT INTO inventory_daily VALUES
                ('2025-12-01', 'W1', 'P1', 10, 0), ('2025-12-01', 'W1', 'P2', 1, 0),
                ('2025-12-31', 'W1', 'P1', 4, 5), ('2025-12-31', 'W1', 'P2', 3, 2),
                ('2026-01-01', 'W1', 'P1', 12, 50), ('2025-12-15', 'W2', 'P1', 15, 60),
                ('2025-12-01', 'W1', 'P3', 17, 70), ('2025-12-01', 'W1', 'P4', 19, 80);

            CREATE TABLE purchase_orders(supplier_id VARCHAR, product_id VARCHAR, warehouse_id VARCHAR,
                order_date DATE, expected_date DATE, received_date DATE, units_received INT,
                unit_cost DECIMAL(10, 2), freight_cost DECIMAL(10, 2));
            INSERT INTO purchase_orders VALUES
                ('S1', 'P1', 'W1', '2025-11-28', '2025-12-01', '2025-12-01', 3, 2, 4),
                ('S1', 'P2', 'W1', '2025-12-25', '2025-12-30', '2025-12-31', 1, 4, 2),
                ('S1', 'P1', 'W1', '2025-12-30', '2026-01-01', NULL, NULL, 2, 99);
        """)
    return path


DECEMBER = {
    "month": "2025-12",
    "warehouse": "W1",
    "category": "Bob's Tools",
    "supplier": "S1",
}


def test_shipped_lines_and_distinct_shipping_orders(sample):
    # A is partly late, B is on time, C shipped nothing. All deliveries were in January.
    assert compute("on_time_delivery", DECEMBER) == pytest.approx(2 / 3)
    assert compute("order_fill_rate", DECEMBER) == pytest.approx(7 / 18)
    assert compute("average_order_value", DECEMBER) == 46 / 2
    assert compute("gross_margin", DECEMBER) == pytest.approx(1 - 18 / 46)


def test_both_turnover_markers_filter_before_aggregation(sample):
    # Costs 2 and 4 give daily inventory values of 24 and 20 and total COGS of 18.
    assert compute("inventory_turnover", DECEMBER) == pytest.approx(18 / 22)
    assert compute(
        "inventory_turnover", {**DECEMBER, "product": "P1"}
    ) == pytest.approx(10 / 14)


def test_days_of_supply_includes_idle_day_and_zero_rate_is_defined(sample):
    assert compute("days_of_supply", DECEMBER) == pytest.approx((11 + 7) / (0 + 7))
    rate = compute("stockout_rate", DECEMBER)
    assert isinstance(rate, float) and rate == 0.0


def test_purchase_metrics_use_receipt_month_and_exclude_open_orders(sample):
    for filters in ({}, DECEMBER):
        assert compute("supplier_lead_time", filters) == (3 + 6) / 2
        assert compute("supplier_on_time_rate", filters) == 1 / 2
        assert compute("cost_per_unit", filters) == (3 * 2 + 4 + 1 * 4 + 2) / 4


@pytest.fixture
def alternate_supplier(sample):
    # P1 still belongs to Bob's Tools and has S1 as its default supplier.
    with duckdb.connect(str(sample)) as db:
        db.execute(
            "UPDATE purchase_orders SET supplier_id = 'S2' WHERE product_id = 'P1'"
        )


def test_po_supplier_comes_from_purchase_order(alternate_supplier):
    assert compute("supplier_lead_time", {"supplier": "S2"}) == 3
    assert compute("supplier_lead_time", {"supplier": "S1"}) == 6


@pytest.mark.parametrize(
    "metric_id,expected",
    [
        ("supplier_lead_time", (3 + 6) / 2),
        ("cost_per_unit", (3 * 2 + 4 + 1 * 4 + 2) / (3 + 1)),
        ("supplier_on_time_rate", 1 / 2),
    ],
)
def test_po_category_includes_alternate_supplier(
    alternate_supplier, metric_id, expected
):
    assert compute(metric_id, {"category": "Bob's Tools"}) == pytest.approx(expected)


@pytest.mark.parametrize(
    "metric_id,expected",
    [
        ("supplier_lead_time", 3),
        ("cost_per_unit", (3 * 2 + 4) / 3),
        ("supplier_on_time_rate", 1.0),
    ],
)
def test_po_category_with_alternate_supplier(alternate_supplier, metric_id, expected):
    filters = {"category": "Bob's Tools", "supplier": "S2"}
    assert compute(metric_id, filters) == pytest.approx(expected)


def test_zero_denominators_are_null(sample):
    with duckdb.connect(str(sample)) as db:
        db.execute("UPDATE order_lines SET units_ordered = 0, units_shipped = 0")
        db.execute("UPDATE inventory_daily SET on_hand_units = 0, units_shipped = 0")
        db.execute("UPDATE purchase_orders SET units_received = 0")
    for metric_id in (
        "order_fill_rate",
        "average_order_value",
        "gross_margin",
        "cost_per_unit",
        "days_of_supply",
        "inventory_turnover",
    ):
        assert compute(metric_id, {}) is None, metric_id


@pytest.mark.parametrize(
    "query",
    [
        "SELECT 1 AS wrong_name WHERE TRUE",
        "SELECT 1 AS example, 2 AS extra WHERE TRUE",
        "SELECT 1 AS example WHERE FALSE",
        "SELECT 1 AS example FROM products WHERE TRUE",
        "SELECT 'text' AS example WHERE TRUE",
        "SELECT TRUE AS example WHERE TRUE",
        "SELECT 'NaN'::DOUBLE AS example WHERE TRUE",
        "SELECT 'Infinity'::DOUBLE AS example WHERE TRUE",
    ],
)
def test_query_must_return_one_named_numeric_value(sample, query):
    catalog = Path("config/metrics.yaml")
    entry = yaml.safe_load(catalog.read_text())[0]
    entry.update(id="example", sql=query + " /* filters:date */")
    catalog.write_text(yaml.safe_dump([entry]))
    with pytest.raises(ValueError, match="example"):
        compute("example", {})
