"""Read-only checks. Each query returns the logical keys of the offending rows."""

from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

from duckdb import DuckDBPyConnection

from ._schema import COLUMNS, KEYS, MONEY, REFERENCES

_PERIOD_START = "2025-01-01"
_PERIOD_END = "2025-12-31"


class Check(TypedDict):
    check: str
    table: str
    ids: list[str]
    count: int
    message: str


class CheckReport(TypedDict):
    dataset: str
    version: str
    checked_at: str
    passed: bool
    checks: list[Check]


def _check(
    db: DuckDBPyConnection,
    table: str,
    name: str,
    message: str,
    clause: str,
    parameters: list | None = None,
) -> Check:
    # All identifiers and clauses come from the fixed schema and rules below.
    key = ", ".join(KEYS[table])
    rows = db.execute(f"SELECT {key} FROM {table} AS t {clause}", parameters).fetchall()
    ids = sorted(
        {
            "|".join(str(part) if part is not None else "<NULL>" for part in row)
            for row in rows
        }
    )
    return Check(check=name, table=table, ids=ids, count=len(ids), message=message)


def _blank(column: str) -> str:
    return rf"regexp_full_match(coalesce({column}, ''), '\s*')"


def _integrity_checks(db: DuckDBPyConnection) -> list[Check]:
    # These fields have their own rules for missing values.
    separate = {
        "order_lines": {"product_id", "ship_date", "delivery_date"},
        "purchase_orders": {"received_date", "units_received"},
    }
    checks = []
    for table, columns in COLUMNS.items():
        key = ", ".join(KEYS[table])
        checks.append(
            _check(
                db,
                table,
                f"duplicate_{table}",
                f"Repeated key ({key}).",
                f"GROUP BY {key} HAVING count(*) > 1",
            )
        )
        required = [
            _blank(col) if kind == "VARCHAR" else f"{col} IS NULL"
            for col, kind in columns.items()
            if col not in separate.get(table, ())
        ]
        checks.append(
            _check(
                db,
                table,
                "missing_required_fields",
                "A required value is null or blank.",
                "WHERE " + " OR ".join(required),
            )
        )
        negative = [
            f"{col} < 0"
            for col, kind in columns.items()
            if kind in {"INTEGER", MONEY} and col != "on_hand_units"
        ]
        if negative:
            checks.append(
                _check(
                    db,
                    table,
                    "negative_values",
                    "A quantity, duration or dollar amount is negative.",
                    "WHERE " + " OR ".join(negative),
                )
            )
        for col, (parent, target) in REFERENCES.items():
            if col not in columns or table == parent:
                continue
            name = (
                "unknown_product_id"
                if (table, col) == ("order_lines", "product_id")
                else f"invalid_{col}"
            )
            checks.append(
                _check(
                    db,
                    table,
                    name,
                    f"{col} does not match a row in {parent}.",
                    f"WHERE NOT {_blank(col)} AND NOT EXISTS "
                    f"(SELECT 1 FROM {parent} AS p WHERE p.{target} = t.{col})",
                )
            )
    return checks


def _period_checks(db: DuckDBPyConnection) -> list[Check]:
    # Promises, expected dates and customer fulfillment can cross year-end.
    # A null receipt date belongs to an open PO and does not match NOT BETWEEN.
    events = (
        ("inventory_daily", "date"),
        ("orders", "order_date"),
        ("purchase_orders", "order_date"),
        ("purchase_orders", "received_date"),
    )
    return [
        _check(
            db,
            table,
            f"{column}_out_of_range",
            f"{column} falls outside {_PERIOD_START} through {_PERIOD_END}.",
            f"WHERE {column} NOT BETWEEN DATE '{_PERIOD_START}' AND DATE '{_PERIOD_END}'",
        )
        for table, column in events
    ]


def _order_checks(db: DuckDBPyConnection, source: Path) -> list[Check]:
    return [
        # Zero-shipment lines contribute nothing to shipment totals. Compare
        # keys with the pinned source so dropping those lines is still visible.
        _check(
            db,
            "order_lines",
            "missing_order_lines",
            "An order line in the source CSV is missing from the active table.",
            """RIGHT JOIN read_csv(?, header = true, auto_detect = false, columns = ?)
                   AS source USING (order_line_id)
               WHERE t.order_line_id IS NULL AND source.order_line_id IS NOT NULL""",
            [str(source / "order_lines.csv"), COLUMNS["order_lines"]],
        ),
        _check(
            db,
            "orders",
            "promised_before_ordered",
            "Promised delivery precedes the order.",
            "WHERE promised_delivery_date < order_date",
        ),
        _check(
            db,
            "order_lines",
            "missing_product_id",
            "Order line has no product ID.",
            f"WHERE {_blank('product_id')}",
        ),
        _check(
            db,
            "order_lines",
            "shipment_dates",
            "Only shipped lines require both dates.",
            """WHERE (units_shipped > 0 AND (ship_date IS NULL OR delivery_date IS NULL))
                  OR (units_shipped = 0 AND (ship_date IS NOT NULL OR delivery_date IS NOT NULL))""",
        ),
        _check(
            db,
            "order_lines",
            "shipped_before_ordered",
            "Shipment precedes the order.",
            "JOIN orders USING (order_id) WHERE ship_date < order_date",
        ),
        _check(
            db,
            "order_lines",
            "delivered_before_shipped",
            "Delivery precedes shipment.",
            "WHERE delivery_date < ship_date",
        ),
        _check(
            db,
            "purchase_orders",
            "receipt_fields",
            "Receipt date and units must occur together.",
            "WHERE (received_date IS NULL) <> (units_received IS NULL)",
        ),
        _check(
            db,
            "purchase_orders",
            "expected_before_ordered",
            "Expected receipt precedes the order.",
            "WHERE expected_date < order_date",
        ),
        _check(
            db,
            "purchase_orders",
            "received_before_ordered",
            "Receipt precedes the order.",
            "WHERE received_date < order_date",
        ),
        _check(
            db,
            "purchase_orders",
            "unit_cost_in_cents",
            "PO unit cost is 80 to 120 times the standard dollar cost.",
            """JOIN products AS p USING (product_id)
               WHERE p.unit_cost > 0
                 AND t.unit_cost BETWEEN 80 * p.unit_cost AND 120 * p.unit_cost""",
        ),
    ]


def _inventory_checks(db: DuckDBPyConnection) -> list[Check]:
    # Derive expected keys independently of both inventory files. Even a missing
    # pair or an entirely absent first or last day must remain detectable.
    return [
        _check(
            db,
            "inventory_policy",
            "missing_inventory_policy",
            "The product and warehouse have no inventory policy.",
            """RIGHT JOIN (
                   SELECT warehouse_id, product_id FROM warehouses CROSS JOIN products
               ) AS expected USING (warehouse_id, product_id)
               WHERE t.warehouse_id IS NULL""",
        ),
        _check(
            db,
            "inventory_daily",
            "missing_inventory_day",
            "The product and warehouse have no closing stock snapshot for this day.",
            f"""RIGHT JOIN (
                   SELECT day::DATE AS date, warehouse_id, product_id
                   FROM warehouses CROSS JOIN products
                   CROSS JOIN generate_series(
                       DATE '{_PERIOD_START}', DATE '{_PERIOD_END}', INTERVAL 1 DAY
                   ) AS calendar(day)
               ) AS expected USING (date, warehouse_id, product_id)
               WHERE t.date IS NULL""",
        ),
        _check(
            db,
            "inventory_daily",
            "negative_on_hand",
            "End-of-day stock is negative.",
            "WHERE on_hand_units < 0",
        ),
        _check(
            db,
            "inventory_daily",
            "inventory_balance",
            "Closing stock differs from opening stock plus receipts minus shipments.",
            """LEFT JOIN inventory_policy AS policy USING (warehouse_id, product_id)
               LEFT JOIN (
                   SELECT date + 1 AS date, warehouse_id, product_id, on_hand_units AS opening
                   FROM inventory_daily
               ) AS prior USING (date, warehouse_id, product_id)
               WHERE t.on_hand_units IS DISTINCT FROM
                   (CASE WHEN dayofyear(t.date) = 1 THEN policy.order_up_to ELSE prior.opening END)
                   + t.units_received - t.units_shipped""",
        ),
        _check(
            db,
            "inventory_daily",
            "shipment_reconciliation",
            "Shipped units differ from the order line total for this order date.",
            """LEFT JOIN (
                   SELECT order_date AS date, warehouse_id, product_id, sum(units_shipped) AS total
                   FROM order_lines JOIN orders USING (order_id)
                   GROUP BY order_date, warehouse_id, product_id
               ) AS lines USING (date, warehouse_id, product_id)
               WHERE t.units_shipped IS DISTINCT FROM coalesce(lines.total, 0)""",
        ),
        _check(
            db,
            "inventory_daily",
            "receipt_reconciliation",
            "Received units differ from the PO total for this receipt date.",
            """LEFT JOIN (
                   SELECT received_date AS date, warehouse_id, product_id, sum(units_received) AS total
                   FROM purchase_orders WHERE received_date IS NOT NULL
                   GROUP BY received_date, warehouse_id, product_id
               ) AS receipts USING (date, warehouse_id, product_id)
               WHERE t.units_received IS DISTINCT FROM coalesce(receipts.total, 0)""",
        ),
    ]


def evaluate(
    db: DuckDBPyConnection, dataset: str, version: str, source: Path
) -> CheckReport:
    checks = (
        _integrity_checks(db)
        + _period_checks(db)
        + _order_checks(db, source)
        + _inventory_checks(db)
    )
    return CheckReport(
        dataset=dataset,
        version=version,
        checked_at=datetime.now(UTC).isoformat(),
        passed=all(check["count"] == 0 for check in checks),
        checks=checks,
    )
