"""Describe one loaded business table with the dataset guide's column meanings."""

from typing import TypedDict

from . import _database

# Meanings from data/README.md#columns. Names and types come from the database.
COLUMN_DESCRIPTIONS: dict[str, dict[str, str]] = {
    "warehouses": {
        "warehouse_id": "Warehouse ID (W01, W02).",
        "warehouse_name": "Warehouse name.",
        "city": "City where the warehouse is located.",
        "state": "State where the warehouse is located.",
    },
    "suppliers": {
        "supplier_id": "Supplier ID (S01 to S06).",
        "supplier_name": "Supplier name.",
        "location": "Supplier location.",
        "promised_lead_time_days": (
            "Days the supplier promises between purchase order and delivery."
        ),
    },
    "products": {
        "product_id": "Product ID (P001 to P030).",
        "product_name": "Product name.",
        "category": "Product category.",
        "supplier_id": "Supplier of the product; joins to suppliers.",
        "unit_cost": "Standard cost per unit in dollars.",
        "unit_price": "Selling price per unit in dollars.",
    },
    "customers": {
        "customer_id": "Customer ID.",
        "customer_name": "Customer name.",
        "segment": "Customer segment: Retail, Contractor, Facilities or E-commerce.",
        "home_warehouse_id": "The warehouse that ships to this customer; joins to warehouses.",
    },
    "inventory_policy": {
        "warehouse_id": "Warehouse; joins to warehouses.",
        "product_id": "Product; joins to products.",
        "reorder_point": "Order more when stock falls to this level.",
        "safety_stock": "Safety stock level in units.",
        "order_up_to": "Target stock level after a purchase order arrives.",
    },
    "inventory_daily": {
        "date": "Calendar day of the snapshot.",
        "warehouse_id": "Warehouse; joins to warehouses.",
        "product_id": "Product; joins to products.",
        "on_hand_units": (
            "Units in stock at the end of the day. Each day's stock equals the previous"
            " day's stock plus units received minus units shipped."
        ),
        "units_received": "Units received from suppliers that day.",
        "units_shipped": "Units shipped to customers that day.",
    },
    "orders": {
        "order_id": "Customer order ID.",
        "order_date": "Date the customer placed the order.",
        "customer_id": "Customer; joins to customers.",
        "warehouse_id": "Warehouse that fulfils the order; joins to warehouses.",
        "channel": "Sales channel: Web, Sales rep or EDI.",
        "promised_delivery_date": "Promised delivery date (order date plus 4 days).",
    },
    "order_lines": {
        "order_line_id": "Order line ID.",
        "order_id": "Customer order; joins to orders.",
        "product_id": "Product; joins to products.",
        "units_ordered": "Units the customer ordered.",
        "units_shipped": (
            "Units shipped. Less than units_ordered when stock ran short; the rest is a"
            " lost sale (no backorders)."
        ),
        "unit_price": "Selling price per unit in dollars on this line.",
        "ship_date": "Ship date; null when 0 units shipped.",
        "delivery_date": "Delivery date; null when 0 units shipped.",
    },
    "purchase_orders": {
        "po_id": "Purchase order ID.",
        "supplier_id": "Supplier; joins to suppliers.",
        "product_id": "Product; joins to products.",
        "warehouse_id": "Receiving warehouse; joins to warehouses.",
        "order_date": "Date the purchase order was placed.",
        "expected_date": "Order date plus the supplier's promised lead time.",
        "received_date": "Date received; null for POs still open on December 31.",
        "units_ordered": "Units ordered from the supplier.",
        "units_received": (
            "Units received; about 5% of POs arrive short. Null for open POs."
        ),
        "unit_cost": "What this PO actually paid per unit, in dollars.",
        "freight_cost": "Freight in dollars for the whole PO.",
    },
}


class Column(TypedDict):
    name: str
    type: str
    description: str


class TableDescription(TypedDict):
    table: str
    columns: list[Column]


def describe_table(table: str) -> TableDescription:
    """Return ordered column names, types and descriptions for a loaded business table."""
    with _database.connect() as db:
        tables = _database.loaded_tables(db)
        if not isinstance(table, str) or table not in tables:
            raise ValueError(
                f"Unknown table: {table!r}. Business tables: {', '.join(tables)}"
            )
        columns = db.execute(
            "SELECT column_name, data_type FROM duckdb_columns()"
            " WHERE database_name = current_database() AND schema_name = 'main'"
            " AND table_name = ? ORDER BY column_index",
            [table],
        ).fetchall()
    meanings = COLUMN_DESCRIPTIONS.get(table, {})
    return TableDescription(
        table=table,
        columns=[
            Column(name=name, type=kind, description=meanings.get(name, ""))
            for name, kind in columns
        ],
    )
