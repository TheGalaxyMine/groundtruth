"""Inject new defects into an isolated database to exercise the actual rules."""

import duckdb


def violations(api):
    report = api.run_checks()
    assert report["dataset"] == "raw"
    assert report["passed"] is False
    return {
        (item["check"], item["table"]): set(item["ids"])
        for item in report["checks"]
        if item["count"]
    }


def test_all_seven_checks_detect_new_cases(api, raw):
    with duckdb.connect(str(raw)) as con:
        con.execute("""
            INSERT INTO order_lines
                SELECT * FROM order_lines WHERE order_line_id = 'SO-000001-1';
            UPDATE order_lines SET product_id = '   '
                WHERE order_line_id = 'SO-000002-1';
            UPDATE order_lines SET product_id = 'not-in-catalog'
                WHERE order_line_id = 'SO-000003-1';
            UPDATE order_lines SET delivery_date = ship_date - 1
                WHERE order_line_id = 'SO-000001-1';
            UPDATE inventory_daily SET on_hand_units = -1
                WHERE date = '2025-01-01' AND warehouse_id = 'W01' AND product_id = 'P001';
            UPDATE purchase_orders SET received_date = order_date - 1
                WHERE po_id = 'PO-00001';
            UPDATE purchase_orders SET unit_cost = unit_cost * 100 WHERE po_id = 'PO-00002';
            UPDATE purchase_orders SET unit_cost = unit_cost * 1.08 WHERE po_id = 'PO-00003';
        """)
    failures = violations(api)
    assert failures["duplicate_order_lines", "order_lines"] == {"SO-000001-1"}
    assert failures["missing_product_id", "order_lines"] == {"SO-000002-1"}
    assert failures["unknown_product_id", "order_lines"] == {"SO-000003-1"}
    assert failures["delivered_before_shipped", "order_lines"] == {"SO-000001-1"}
    assert failures["negative_on_hand", "inventory_daily"] == {"2025-01-01|W01|P001"}
    assert failures["received_before_ordered", "purchase_orders"] == {"PO-00001"}
    assert failures["unit_cost_in_cents", "purchase_orders"] == {"PO-00002"}


def test_integrity_checks_across_tables(api, raw):
    with duckdb.connect(str(raw)) as con:
        con.execute("""
            INSERT INTO inventory_policy
                SELECT * FROM inventory_policy WHERE warehouse_id = 'W02' AND product_id = 'P001';
            UPDATE warehouses SET city = '  ' WHERE warehouse_id = 'W01';
            UPDATE suppliers SET promised_lead_time_days = -1 WHERE supplier_id = 'S02';
            UPDATE products SET supplier_id = 'absent' WHERE product_id = 'P003';
            UPDATE customers SET home_warehouse_id = 'absent' WHERE customer_id = 'C0004';
            UPDATE orders SET promised_delivery_date = order_date - 1 WHERE order_id = 'SO-000005';
            UPDATE orders SET customer_id = 'absent' WHERE order_id = 'SO-000006';
            UPDATE orders SET warehouse_id = 'absent' WHERE order_id = 'SO-000007';
            UPDATE order_lines SET units_ordered = -1 WHERE order_line_id = 'SO-000001-1';
            UPDATE order_lines SET order_id = 'absent' WHERE order_line_id = 'SO-000002-1';
            UPDATE order_lines SET ship_date = '2024-12-31' WHERE order_line_id = 'SO-000003-1';
            UPDATE order_lines SET ship_date = NULL WHERE order_line_id = 'SO-000005-1';
            UPDATE order_lines SET delivery_date = '2025-01-30' WHERE order_line_id = 'SO-000233-1';
            UPDATE purchase_orders SET units_received = NULL WHERE po_id = 'PO-00001';
            UPDATE purchase_orders SET expected_date = order_date - 1 WHERE po_id = 'PO-00002';
            UPDATE purchase_orders SET units_received = 5 WHERE po_id = 'PO-00245';
            UPDATE purchase_orders SET supplier_id = 'absent' WHERE po_id = 'PO-00003';
            UPDATE inventory_daily SET units_received = -2
                WHERE date = '2025-05-01' AND product_id = 'P004' AND warehouse_id = 'W01';
        """)
    failures = violations(api)

    def ids(table):
        return {key for (_, t), keys in failures.items() if t == table for key in keys}

    assert ids("warehouses") == {"W01"}
    assert ids("suppliers") == {"S02"}
    assert ids("products") == {"P003"}
    assert ids("customers") == {"C0004"}
    assert ids("inventory_policy") == {"W02|P001"}
    assert ids("orders") == {"SO-000005", "SO-000006", "SO-000007"}
    assert ids("order_lines") == {
        "SO-000001-1",
        "SO-000002-1",
        "SO-000003-1",
        "SO-000005-1",
        "SO-000233-1",
    }
    assert ids("purchase_orders") == {"PO-00001", "PO-00002", "PO-00003", "PO-00245"}
    assert "2025-05-01|W01|P004" in ids("inventory_daily")


def test_balance_starts_at_policy_and_uses_previous_calendar_day(api, raw):
    with duckdb.connect(str(raw)) as con:
        con.execute("""
            UPDATE inventory_policy SET order_up_to = order_up_to + 1
                WHERE warehouse_id = 'W01' AND product_id = 'P002';
            UPDATE inventory_daily SET on_hand_units = on_hand_units + 1
                WHERE date = '2025-01-02' AND warehouse_id = 'W01' AND product_id = 'P001';
        """)
    assert violations(api) == {
        ("inventory_balance", "inventory_daily"): {
            "2025-01-01|W01|P002",
            "2025-01-02|W01|P001",
            "2025-01-03|W01|P001",
        }
    }


def test_reconciliation_dates_and_grouping(api, raw):
    with duckdb.connect(str(raw)) as con:
        con.execute("""
            -- This line ships Jan 2 on an order placed Jan 1.
            UPDATE order_lines SET units_shipped = 0, ship_date = NULL, delivery_date = NULL
                WHERE order_line_id = 'SO-000003-1';
            -- This PO was placed Jan 14 and received Jan 29.
            UPDATE purchase_orders SET units_received = units_received - 1
                WHERE po_id = 'PO-00001';
        """)
    assert violations(api) == {
        ("shipment_reconciliation", "inventory_daily"): {"2025-01-01|W01|P018"},
        ("receipt_reconciliation", "inventory_daily"): {"2025-01-29|W01|P024"},
    }


def test_missing_unshipped_lines_report_every_deleted_key(api, raw):
    with duckdb.connect(str(raw)) as con:
        removed = con.execute("""
            DELETE FROM order_lines WHERE units_shipped = 0 RETURNING order_line_id
        """).fetchall()
    expected = {key for (key,) in removed}
    assert len(expected) == 289
    assert violations(api) == {("missing_order_lines", "order_lines"): expected}


def test_missing_order_line_detected_even_when_row_count_is_unchanged(api, raw):
    with duckdb.connect(str(raw)) as con:
        con.execute("""
            UPDATE order_lines SET order_line_id = 'replacement'
            WHERE order_line_id = 'SO-000001-1'
        """)
    assert violations(api) == {("missing_order_lines", "order_lines"): {"SO-000001-1"}}


def test_missing_snapshot_even_without_transactions_or_following_day(api, raw):
    with duckdb.connect(str(raw)) as con:
        con.execute("""
            DELETE FROM inventory_daily
            WHERE date = '2025-12-31' AND warehouse_id = 'W02' AND product_id = 'P001'
              AND units_shipped = 0 AND units_received = 0
        """)
    assert violations(api) == {
        ("missing_inventory_day", "inventory_daily"): {"2025-12-31|W02|P001"}
    }


def test_missing_boundary_dates_and_entire_product_warehouse_pair(api, raw):
    with duckdb.connect(str(raw)) as con:
        con.execute("""
            DELETE FROM inventory_daily
            WHERE date IN ('2025-01-01', '2025-12-31')
               OR (warehouse_id = 'W01' AND product_id = 'P002');
            DELETE FROM inventory_policy
            WHERE warehouse_id = 'W01' AND product_id = 'P002';
        """)

    failures = violations(api)
    missing = failures["missing_inventory_day", "inventory_daily"]
    assert len(missing) == 2 * 60 + 363
    assert {
        "2025-01-01|W02|P030",
        "2025-12-31|W02|P030",
        "2025-08-01|W01|P002",
    } <= missing
    assert failures["missing_inventory_policy", "inventory_policy"] == {"W01|P002"}


def test_events_after_year_end_even_when_dates_and_quantities_reconcile(api, raw):
    with duckdb.connect(str(raw)) as con:
        con.execute("""
            INSERT INTO inventory_daily
                SELECT DATE '2026-01-01', warehouse_id, product_id, order_up_to, 0, 0
                FROM inventory_policy WHERE warehouse_id = 'W01' AND product_id = 'P001';
            UPDATE orders SET order_date = '2026-01-01', promised_delivery_date = '2026-01-05'
                WHERE order_id = 'SO-000413';
            UPDATE purchase_orders SET order_date = '2026-01-01'
                WHERE po_id = 'PO-00526';
            UPDATE purchase_orders SET received_date = '2026-01-07', units_received = units_ordered
                WHERE po_id = 'PO-00245';
        """)
    assert violations(api) == {
        ("date_out_of_range", "inventory_daily"): {"2026-01-01|W01|P001"},
        ("order_date_out_of_range", "orders"): {"SO-000413"},
        ("order_date_out_of_range", "purchase_orders"): {"PO-00526"},
        ("received_date_out_of_range", "purchase_orders"): {"PO-00245"},
    }


def test_events_before_start_of_year(api, raw):
    with duckdb.connect(str(raw)) as con:
        con.execute("""
            INSERT INTO inventory_daily
                SELECT DATE '2024-12-31', warehouse_id, product_id, order_up_to, 0, 0
                FROM inventory_policy WHERE warehouse_id = 'W02' AND product_id = 'P030';
            UPDATE orders SET order_date = '2024-12-31' WHERE order_id = 'SO-000233';
            UPDATE purchase_orders SET order_date = '2024-12-30', received_date = '2024-12-31',
                units_received = units_ordered WHERE po_id = 'PO-00247';
        """)
    failures = violations(api)
    assert failures["date_out_of_range", "inventory_daily"] == {"2024-12-31|W02|P030"}
    assert failures["order_date_out_of_range", "orders"] == {"SO-000233"}
    assert failures["order_date_out_of_range", "purchase_orders"] == {"PO-00247"}
    assert failures["received_date_out_of_range", "purchase_orders"] == {"PO-00247"}
