"""Create balanced, repeatable metric questions from the checked dimensions."""

import hashlib
import json
from itertools import product, zip_longest

import duckdb

from groundtruth import metrics

_SHAPES = (
    ("product", "warehouse", "month"),
    ("warehouse", "month"),
    ("category",),
    ("supplier", "month"),
    ("product",),
    ("category", "warehouse", "month"),
    ("product", "month"),
    ("supplier", "warehouse"),
    ("month",),
    ("product", "warehouse"),
)
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def _dimensions(db: duckdb.DuckDBPyConnection) -> dict[str, list[str]]:
    queries = {
        "product": "SELECT product_id FROM products",
        "category": "SELECT DISTINCT category FROM products",
        "warehouse": "SELECT warehouse_id FROM warehouses",
        "supplier": "SELECT supplier_id FROM suppliers",
        "month": "SELECT DISTINCT strftime(date, '%Y-%m') FROM inventory_daily",
    }
    return {
        key: [value for (value,) in db.execute(sql + " ORDER BY 1").fetchall()]
        for key, sql in queries.items()
    }


def _digest(*parts) -> str:
    payload = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _order(shape, candidates, metric_id, used):
    # Hash order alone left some products unsampled. Within a product shape,
    # visit products no earlier metric used first, then one slice per product.
    ranked = sorted(candidates, key=lambda f: _digest(metric_id, f))
    if "product" not in shape:
        return ranked
    seen: dict[str, int] = {}
    keys = {}
    for filters in ranked:
        rank = seen[filters["product"]] = seen.get(filters["product"], -1) + 1
        keys[id(filters)] = (filters["product"] in used, rank)
    return sorted(ranked, key=lambda f: keys[id(f)])


def _slices(metric: dict, dimensions: dict, used: set[str]):
    example = {"product": "P009", "warehouse": "W01", "month": "2025-03"}
    if (
        metric["id"] == "stockout_rate"
        and example.keys() <= set(metric["filters"])
        and all(value in dimensions[key] for key, value in example.items())
    ):
        yield example

    # Interleave filter shapes. Stable hash order samples across the dimensions
    # without depending on database row order or a process-wide random seed.
    groups = []
    for shape in _SHAPES:
        if not set(shape) <= set(metric["filters"]):
            continue
        combinations = product(*(dimensions[key] for key in shape))
        candidates = (dict(zip(shape, values, strict=True)) for values in combinations)
        groups.append(_order(shape, candidates, metric["id"], used))
    for batch in zip_longest(*groups):
        for filters in batch:
            if filters is not None:
                yield filters


_PURCHASE_ORDER_METRICS = ("supplier_lead_time", "supplier_on_time_rate", "cost_per_unit")
_CUSTOMER_ORDER_METRICS = ("on_time_delivery", "order_fill_rate", "gross_margin", "average_order_value")


def _lead(clause: str, question: str) -> str:
    return f"{clause}, {question[0].lower()}{question[1:]}"


def _prompt(metric: dict, filters: dict) -> str:
    metric_id = metric["id"]
    purchase_order = metric_id in _PURCHASE_ORDER_METRICS
    question = "What was the " + metric["name"].lower()
    if metric_id == "on_time_delivery":
        question += " rate per shipped line"
    elif metric_id == "days_of_supply":
        question = "How many days of supply did we have"
    if "product" in filters:
        question += " for " + filters["product"]
    if "category" in filters:
        question += f" for the {filters['category']} category"
    if "supplier" in filters and not purchase_order:
        # Customer and inventory metrics follow the product's supplier.
        question += " for products from supplier " + filters["supplier"]
    if "warehouse" in filters:
        question += " at " + filters["warehouse"]
    month = None
    if "month" in filters:
        year, number = filters["month"].split("-")
        month = f"{_MONTHS[int(number) - 1]} {year}"

    if purchase_order:
        # Purchase-order metrics filter on the PO's own supplier and receipt month.
        clauses = []
        if "supplier" in filters:
            clauses.append("placed with supplier " + filters["supplier"])
        if month:
            clauses.append("received in " + month)
        if clauses:
            question = _lead("For purchase orders " + " and ".join(clauses), question)
    elif month and metric_id in _CUSTOMER_ORDER_METRICS:
        question = _lead("For customer orders placed in " + month, question)
    elif month:
        question += " in " + month
        if metric_id == "inventory_turnover":
            question += ", for that month alone and not annualized"

    if metric_id == "average_order_value":
        # The catalog counts only matching-line revenue, per order that shipped it.
        if "product" in filters:
            question += f", counting only {filters['product']} revenue on each order that shipped it"
        elif "category" in filters:
            category = filters["category"]
            question += f", counting only {category} revenue on each order that shipped {category} items"
        elif "supplier" in filters:
            question += ", counting only revenue from those products on each order that shipped them"
    return question + "?"


def generate(db: duckdb.DuckDBPyConnection, catalog: dict, cases: list[dict]) -> list[dict]:
    dimensions = _dimensions(db)
    seen = {" ".join(case["text"].casefold().split()) for case in cases}
    questions = []
    used: set[str] = set()
    for metric_id, metric in catalog.items():
        count = 0
        for filters in _slices(metric, dimensions, frozenset(used)):
            text = _prompt(metric, filters)
            if text.casefold() in seen:
                continue
            value = metrics.compute(metric_id, filters)
            if value is None:
                continue
            seen.add(text.casefold())
            if "product" in filters:
                used.add(filters["product"])
            questions.append({
                "question_id": "q-" + _digest(metric_id, filters, text),
                "text": text,
                "metric_id": metric_id,
                "filters": filters,
                "type": "single_metric",
                "difficulty": "medium" if metric_id in (
                    "inventory_turnover", "average_order_value", "days_of_supply"
                ) else "easy",
                "answerable": True,
                "answer": {"value": value, "tolerance": 0.0001 if metric["unit"] == "fraction" else 0.005},
            })
            count += 1
            if count == 20:
                break
        if not count:
            raise ValueError(f"No defined slices for {metric_id}")
    return questions
