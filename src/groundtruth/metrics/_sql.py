"""Validate the catalog's SQL templates and expand their filter markers."""

import re
from collections.abc import Mapping

import duckdb

_COLUMNS = {
    "product": "product_id",
    "warehouse": "warehouse_id",
    "supplier": "supplier_id",
    "category": "category",
}
FILTER_NAMES = _COLUMNS.keys() | {"month"}
_MARKER = re.compile(r"/\*\s*filters:(date|order_date|received_date)\s*\*/")


def validate_sql(sql: str) -> None:
    # Parse without binding to tables so the catalog also works before a data load.
    # A marker hidden in a string or comment won't produce a parameter in the probe.
    probe, count = _MARKER.subn(" AND ? ", sql)
    if not count or re.search(r"/\*\s*filters?\b", probe, re.IGNORECASE):
        raise ValueError("missing or invalid filter marker")
    for text, parameters in ((sql, 0), (probe, count)):
        try:
            statements = duckdb.extract_statements(text)
        except duckdb.Error as exc:
            raise ValueError("invalid DuckDB syntax") from exc
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise ValueError("expected a single SELECT")
        if len(statements[0].named_parameters) != parameters:
            raise ValueError("unexpected parameters or misplaced filter marker")


def _month_bounds(value: str) -> tuple[str, str]:
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value) or value.startswith("0000"):
        raise ValueError("month must be a calendar month in YYYY-MM format")
    year, month = map(int, value.split("-"))
    if month == 12:
        return f"{value}-01", f"{year + 1:04d}-01-01"
    return f"{value}-01", f"{year:04d}-{month + 1:02d}-01"


def bind_filters(
    sql: str, allowed: list[str], filters: Mapping[str, str]
) -> tuple[str, list[str]]:
    if not isinstance(filters, Mapping):
        raise TypeError("filters must be a mapping")
    if not filters:
        return sql, []

    predicates = []
    values = []
    for key, value in filters.items():
        if key not in allowed:
            raise ValueError(f"Unsupported filter: {key!r}")
        if not isinstance(value, str):
            raise TypeError(f"Filter {key!r} requires a string")
        if key == "month":
            predicates.append("AND {date} >= ? AND {date} < ?")
            values.extend(_month_bounds(value))
        else:
            predicates.append(f"AND {_COLUMNS[key]} = ?")
            values.append(value)

    # Each marker uses the same values in order, but may select a different date.
    template = " " + " ".join(predicates) + " "
    query, count = _MARKER.subn(lambda match: template.format(date=match[1]), sql)
    return query, values * count
