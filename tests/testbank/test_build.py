import json
from collections import Counter
from datetime import date
from pathlib import Path

import duckdb
import pytest

from groundtruth import metrics
from groundtruth.testbank import build_testbank

DATABASE = "data/groundtruth.duckdb"
MARCH = {"product": "P009", "warehouse": "W01", "month": "2025-03"}


def read_bank():
    path = build_testbank()
    assert path.resolve() == Path("questions/generated/questions.jsonl").resolve()
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_full_generated_bank_matches_catalog_and_checked_dimensions(author, decline):
    author([decline])
    bank = read_bank()
    generated = [q for q in bank if q["question_id"] != decline["question_id"]]
    catalog = {m["id"]: metrics.get_metric(m["id"]) for m in metrics.list_metrics()}
    assert len(catalog) == 10
    assert Counter(q["metric_id"] for q in generated) == dict.fromkeys(catalog, 20)
    assert len({q["question_id"] for q in bank}) == len(bank)
    assert len({q["text"].casefold() for q in bank}) == len(bank)
    assert all(q["question_id"] and not q["question_id"].startswith("hw-") for q in generated)
    assert any(q["answer"]["value"] == 0 for q in generated)

    with duckdb.connect(DATABASE, read_only=True) as db:
        dimensions = {
            "product": "SELECT product_id FROM products",
            "category": "SELECT DISTINCT category FROM products",
            "supplier": "SELECT supplier_id FROM suppliers",
            "warehouse": "SELECT warehouse_id FROM warehouses",
            "month": "SELECT DISTINCT strftime(date, '%Y-%m') FROM inventory_daily",
        }
        for key, sql in dimensions.items():
            actual = {value for (value,) in db.execute(sql).fetchall()}
            used = {q["filters"][key] for q in generated if key in q["filters"]}
            assert used == actual
            for q in generated:
                for value in actual:
                    label = value
                    if key == "month":
                        label = date.fromisoformat(value + "-01").strftime("%B %Y")
                    assert (label in q["text"]) == (q["filters"].get(key) == value)

        for question in generated:
            assert question.keys() == decline.keys() | {"answer"}
            assert question["type"] == "single_metric"
            assert question["difficulty"] in {"easy", "medium", "hard"}
            assert question["answerable"] is True
            metric_id = question["metric_id"]
            assert question["filters"].keys() <= set(catalog[metric_id]["filters"])
            assert question["answer"].keys() == {"value", "tolerance"}
            assert question["answer"]["tolerance"] >= 0
            expected = metrics.compute(metric_id, question["filters"])
            assert expected is not None
            assert question["answer"]["value"] == pytest.approx(expected, abs=1e-12)

        example, = [q for q in generated if q["metric_id"] == "stockout_rate" and q["filters"] == MARCH]
        assert example["text"] == "What was the stockout rate for P009 at W01 in March 2025?"
        counts = db.execute("""
            SELECT count(*) FILTER (WHERE on_hand_units = 0), count(*)
            FROM inventory_daily WHERE product_id = 'P009' AND warehouse_id = 'W01'
              AND date BETWEEN DATE '2025-03-01' AND DATE '2025-03-31'
        """).fetchone()
        assert counts == (3, 31)
        assert example["answer"] == {"value": 3 / 31, "tolerance": 0.0001}


PURCHASE_ORDER_METRICS = {"supplier_lead_time", "supplier_on_time_rate", "cost_per_unit"}


def _month(value):
    return date.fromisoformat(value + "-01").strftime("%B %Y")


def test_prompts_state_scope_period_and_supplier_grain(author, decline):
    author([decline])
    generated = [q for q in read_bank() if q["question_id"] != decline["question_id"]]
    seen = Counter()
    for q in generated:
        text, filters, metric_id = q["text"], q["filters"], q["metric_id"]
        if metric_id == "average_order_value":
            # The key counts only matching-line revenue on orders that shipped it.
            scopes = []
            if "product" in filters:
                p = filters["product"]
                scopes.append(f"counting only {p} revenue on each order that shipped it")
            if "category" in filters:
                c = filters["category"]
                scopes.append(f"counting only {c} revenue on each order that shipped {c} items")
            if "supplier" in filters:
                scopes.append("counting only revenue from those products on each order that shipped them")
            assert len(scopes) <= 1
            if scopes:
                assert text.endswith(", " + scopes[0] + "?"), text
                seen["aov_scoped"] += 1
            else:
                assert "counting only" not in text, text
        else:
            assert "counting only" not in text, text

        if metric_id == "inventory_turnover" and "month" in filters:
            assert text.endswith(
                f"in {_month(filters['month'])}, for that month alone and not annualized?"
            ), text
            seen["turnover_monthly"] += 1
        else:
            assert "annualized" not in text, text

        if metric_id in PURCHASE_ORDER_METRICS:
            assert "products from supplier" not in text, text
            clauses = []
            if "supplier" in filters:
                clauses.append(f"placed with supplier {filters['supplier']}")
                seen["po_supplier"] += 1
            if "month" in filters:
                clauses.append(f"received in {_month(filters['month'])}")
            if clauses:
                assert text.startswith(f"For purchase orders {' and '.join(clauses)}, what was"), text
            else:
                assert text.startswith("What was"), text
            assert text.count("purchase orders") == (1 if clauses else 0), text
        else:
            assert "purchase orders" not in text, text
            if "supplier" in filters:
                assert f"for products from supplier {filters['supplier']}" in text, text
    assert seen["aov_scoped"] and seen["turnover_monthly"] and seen["po_supplier"], seen


def test_published_bank_is_readable_and_synced_before_replace(author, decline, monkeypatch):
    import os
    import stat

    author([decline])
    events = []
    fsync, replace = os.fsync, os.replace

    def record_fsync(fd):
        events.append("fsync")
        return fsync(fd)

    def record_replace(source, target, *args, **kwargs):
        if Path(target).name == "questions.jsonl":
            assert stat.S_IMODE(os.stat(source).st_mode) == 0o644
            events.append("replace")
        return replace(source, target, *args, **kwargs)

    summary = metrics.list_metrics()[0]
    monkeypatch.setattr(metrics, "list_metrics", lambda: [summary])
    monkeypatch.setattr(os, "fsync", record_fsync)
    monkeypatch.setattr(os, "replace", record_replace)
    path = build_testbank()
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert "replace" in events and "fsync" in events[: events.index("replace")]


def test_small_build_is_byte_stable_and_skips_only_undefined_slices(
    author, decline, monkeypatch
):
    author([decline])
    summary = metrics.list_metrics()[0]
    monkeypatch.setattr(metrics, "list_metrics", lambda: [summary])
    first = read_bank()
    path = Path("questions/generated/questions.jsonl")
    original = path.read_bytes()
    assert len(first) == 21
    assert read_bank() == first
    assert path.read_bytes() == original

    compute = metrics.compute
    monkeypatch.setattr(
        metrics, "compute", lambda name, filters: None if filters == MARCH else compute(name, filters)
    )
    second = read_bank()
    assert all(q["filters"] != MARCH for q in second)
    assert len(second) == len(first)
    assert any(q["answerable"] and q["answer"]["value"] == 0 for q in second)
    assert all(q in second for q in first if q["filters"] != MARCH)


def test_authored_prompt_takes_precedence_without_shrinking_the_bank(
    author, metric_case, monkeypatch
):
    summary = metrics.list_metrics()[0]
    monkeypatch.setattr(metrics, "list_metrics", lambda: [summary])
    text = "What was the stockout rate for P009 at W01 in March 2025?"
    author([{**metric_case, "text": text, "metric_id": "stockout_rate", "filters": MARCH}])
    bank = read_bank()
    assert len(bank) == 21
    matches = [q for q in bank if q["text"] == text]
    assert [q["question_id"] for q in matches] == [metric_case["question_id"]]


def test_reviewed_cases_keep_order_and_use_the_right_grain(author, metric_case, decline):
    orders = {
        **metric_case,
        "question_id": "fixture-orders",
        "text": "What fraction of orders had every shipped line arrive on time?",
        "type": "multi_step",
        "difficulty": "hard",
        "sql": """
            WITH flags AS (
                SELECT order_id, bool_and(delivery_date <= promised_delivery_date) AS punctual
                FROM order_lines JOIN orders USING (order_id)
                WHERE delivery_date IS NOT NULL GROUP BY order_id
            ) SELECT avg(punctual::INT) FROM flags
        """,
    }
    table = {
        **orders,
        "question_id": "fixture-table",
        "text": "For each warehouse in descending ID order, show the first PO date and highest cost.",
        "metric_id": None,
        "tolerance": 0.01,
        "sql": """
            SELECT warehouse_id, MIN(order_date) AS first_po, MAX(unit_cost) AS max_cost,
                   MAX(units_received) > 0 AS received, NULL AS note
            FROM purchase_orders GROUP BY warehouse_id ORDER BY warehouse_id DESC
        """,
    }
    cases = [metric_case, orders, table, decline]
    author(cases)
    hand = [q for q in read_bank() if q["question_id"].startswith("fixture-")]
    assert len(hand) == len(cases)
    for case, question in zip(cases, hand, strict=True):
        assert {k: v for k, v in question.items() if k != "answer"} == {
            k: v for k, v in case.items() if k not in ("tolerance", "sql")
        }
    line, order, by_warehouse, refusal = hand
    with duckdb.connect(DATABASE, read_only=True) as db:
        per_line, per_order = db.execute("""
            SELECT count(*) FILTER (WHERE delivery_date <= promised_delivery_date) / count(*),
                   1 - count(DISTINCT order_id) FILTER (WHERE delivery_date > promised_delivery_date)
                       / count(DISTINCT order_id)
            FROM order_lines JOIN orders USING (order_id) WHERE units_shipped > 0
        """).fetchone()
        assert per_line != per_order
        assert line["answer"]["value"] == pytest.approx(per_line)
        assert order["answer"]["value"] == pytest.approx(per_order)
        rows = db.execute("""
            SELECT warehouse_id, CAST(min(order_date) AS VARCHAR), max(unit_cost)::DOUBLE
            FROM purchase_orders GROUP BY warehouse_id ORDER BY warehouse_id DESC
        """).fetchall()
        assert by_warehouse["answer"] == {
            "columns": ["warehouse_id", "first_po", "max_cost", "received", "note"],
            "rows": [[*row, True, None] for row in rows],
            "tolerance": 0.01,
        }
    assert refusal == {**decline, "answer": None}
