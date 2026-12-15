"""The CSV column order, physical types and logical keys of the business tables."""

MONEY = "DECIMAL(18,2)"

COLUMNS = {
    "warehouses": {
        "warehouse_id": "VARCHAR",
        "warehouse_name": "VARCHAR",
        "city": "VARCHAR",
        "state": "VARCHAR",
    },
    "suppliers": {
        "supplier_id": "VARCHAR",
        "supplier_name": "VARCHAR",
        "location": "VARCHAR",
        "promised_lead_time_days": "INTEGER",
    },
    "products": {
        "product_id": "VARCHAR",
        "product_name": "VARCHAR",
        "category": "VARCHAR",
        "supplier_id": "VARCHAR",
        "unit_cost": MONEY,
        "unit_price": MONEY,
    },
    "customers": {
        "customer_id": "VARCHAR",
        "customer_name": "VARCHAR",
        "segment": "VARCHAR",
        "home_warehouse_id": "VARCHAR",
    },
    "inventory_policy": {
        "warehouse_id": "VARCHAR",
        "product_id": "VARCHAR",
        "reorder_point": "INTEGER",
        "safety_stock": "INTEGER",
        "order_up_to": "INTEGER",
    },
    "inventory_daily": {
        "date": "DATE",
        "warehouse_id": "VARCHAR",
        "product_id": "VARCHAR",
        "on_hand_units": "INTEGER",
        "units_received": "INTEGER",
        "units_shipped": "INTEGER",
    },
    "orders": {
        "order_id": "VARCHAR",
        "order_date": "DATE",
        "customer_id": "VARCHAR",
        "warehouse_id": "VARCHAR",
        "channel": "VARCHAR",
        "promised_delivery_date": "DATE",
    },
    "order_lines": {
        "order_line_id": "VARCHAR",
        "order_id": "VARCHAR",
        "product_id": "VARCHAR",
        "units_ordered": "INTEGER",
        "units_shipped": "INTEGER",
        "unit_price": MONEY,
        "ship_date": "DATE",
        "delivery_date": "DATE",
    },
    "purchase_orders": {
        "po_id": "VARCHAR",
        "supplier_id": "VARCHAR",
        "product_id": "VARCHAR",
        "warehouse_id": "VARCHAR",
        "order_date": "DATE",
        "expected_date": "DATE",
        "received_date": "DATE",
        "units_ordered": "INTEGER",
        "units_received": "INTEGER",
        "unit_cost": MONEY,
        "freight_cost": MONEY,
    },
}

# These are checked after loading so all offending rows remain queryable.
KEYS = {
    "warehouses": ("warehouse_id",),
    "suppliers": ("supplier_id",),
    "products": ("product_id",),
    "customers": ("customer_id",),
    "inventory_policy": ("warehouse_id", "product_id"),
    "inventory_daily": ("date", "warehouse_id", "product_id"),
    "orders": ("order_id",),
    "order_lines": ("order_line_id",),
    "purchase_orders": ("po_id",),
}

REFERENCES = {
    "warehouse_id": ("warehouses", "warehouse_id"),
    "home_warehouse_id": ("warehouses", "warehouse_id"),
    "supplier_id": ("suppliers", "supplier_id"),
    "product_id": ("products", "product_id"),
    "customer_id": ("customers", "customer_id"),
    "order_id": ("orders", "order_id"),
}
