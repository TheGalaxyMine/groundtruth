"""Read the ordered metric catalog without requiring an active database."""

import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import TypedDict, cast

import yaml

from ._sql import FILTER_NAMES, validate_sql


class MetricSummary(TypedDict):
    id: str
    name: str
    description: str


class Metric(MetricSummary):
    unit: str
    grain: list[str]
    filters: list[str]
    sql: str


_GRAIN_KEYS = {
    "date",
    "warehouse_id",
    "supplier_id",
    "product_id",
    "customer_id",
    "order_id",
    "order_line_id",
    "po_id",
}


def _validate(entry: object) -> Metric:
    if not isinstance(entry, dict):
        raise TypeError("expected a metric record")
    if invalid := Metric.__required_keys__ ^ entry.keys():
        raise ValueError(f"missing or unexpected fields: {invalid}")
    for field in ("id", "name", "description", "unit", "sql"):
        if not isinstance(entry[field], str) or not entry[field].strip():
            raise ValueError(f"{field} must be a nonempty string")
    if not re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", entry["id"]):
        raise ValueError("id must be in snake case")
    if entry["unit"] not in {"fraction", "days", "usd", "turns"}:
        raise ValueError(f"unknown unit {entry['unit']!r}")
    if not entry["grain"]:
        raise ValueError("grain must contain source keys")
    for field, allowed in (("grain", _GRAIN_KEYS), ("filters", FILTER_NAMES)):
        keys = entry[field]
        if (
            not isinstance(keys, list)
            or any(not isinstance(key, str) or key not in allowed for key in keys)
            or len(set(keys)) != len(keys)
        ):
            raise ValueError(f"{field} must be a list of distinct supported keys")
    try:
        validate_sql(entry["sql"])
    except ValueError as exc:
        raise ValueError(f"invalid sql: {exc}") from exc
    return cast(Metric, entry)


@lru_cache(maxsize=1)
def _parse_catalog(text: str) -> dict[str, Metric]:
    try:
        entries = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError("Invalid YAML in metrics.yaml") from exc
    if not isinstance(entries, list) or not entries:
        raise ValueError("Expected a nonempty sequence in metrics.yaml")
    catalog = {}
    for index, item in enumerate(entries, start=1):
        try:
            entry = _validate(item)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"metrics.yaml entry {index}: {exc}") from exc
        if entry["id"] in catalog:
            raise ValueError(f"Duplicate metric id: {entry['id']}")
        catalog[entry["id"]] = entry
    return catalog


def _catalog() -> dict[str, Metric]:
    # Cache validation by file contents so edits are visible to long-lived callers.
    return _parse_catalog(Path("config/metrics.yaml").read_text(encoding="utf-8"))


def list_metrics() -> list[MetricSummary]:
    """Return fresh public summaries in catalog order."""
    return [
        MetricSummary(id=m["id"], name=m["name"], description=m["description"])
        for m in _catalog().values()
    ]


def get_metric(id: str) -> Metric:
    """Return a caller-owned copy of one validated definition."""
    catalog = _catalog()
    if not isinstance(id, str) or id not in catalog:
        raise ValueError(f"Unknown metric id: {id!r}")
    return deepcopy(catalog[id])
