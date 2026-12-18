"""Evidence for `Bad data`, checked without loading datasets or touching any database.

`Bad data` is offered to the judge only when all of these hold:

1. The run's saved checks.json reports failed checks.
2. The producing result exists: the agent's last successful, complete run_query
   result (from transcripts.jsonl) that could have produced the reported value.
   A scalar needs a one-row result and must equal, within the key's tolerance,
   a numeric cell of that row. A table needs a result with the same number of
   rows and columns and must equal its rows. No other output counts, so a
   number that happens to appear in a listing proves nothing.
3. A failed check covers a table the question's calculation reads (the shared
   metric's SQL, or the agent's own SQL when there is no usable definition) and
   at least one offending ID is inside the question's scope. Every ID is in
   scope for an unrestricted question. Otherwise an ID is in scope when it is a
   cell of the producing result, or when its key fields settle every filter.
   Inventory, policy, product, warehouse and supplier IDs carry their fields.
   Order-line and purchase-order IDs are looked up read-only in the CSVs of the
   dataset that checks.json names, found through config/datasets.yaml with a
   matching version. The fields are product, warehouse, supplier (the PO's own
   for POs, the product's otherwise), category (the product's) and the month of
   the date column the metric filters on.

The judge then decides whether the defect, rather than the agent's calculation,
explains the difference from the clean key. When the gate fails, the note says why.
"""

import csv
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from ._parse import fmt, load_json

TABLES = (
    "warehouses", "suppliers", "products", "customers", "inventory_policy",
    "inventory_daily", "orders", "order_lines", "purchase_orders",
)
# Key fields that an ID carries, in contract order, mapped to filter names.
_ID_FIELDS = {
    "inventory_daily": ("month", "warehouse", "product"),
    "inventory_policy": ("warehouse", "product"),
    "products": ("product",),
    "warehouses": ("warehouse",),
    "suppliers": ("supplier",),
}
# Tables whose IDs are looked up, with their date columns; the first is the default.
_LOOKUP_DATES = {
    "purchase_orders": ("received_date", "order_date", "expected_date"),
    "order_lines": ("order_date",),
}


def tables_in(sql_texts: Iterable[str]) -> set[str]:
    text = "\n".join(sql_texts)
    return {t for t in TABLES if re.search(rf"\b{t}\b", text, re.IGNORECASE)}


def query_results(steps: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Complete QueryResult objects from the agent's successful run_query calls, in order."""
    results = []
    for step in steps or []:
        if step["type"] != "tool_call" or step["tool"] != "run_query" or step["status"] != "ok":
            continue
        if step.get("truncated"):
            continue
        try:
            data = load_json(step.get("output") or "")
        except ValueError:
            continue
        if (
            isinstance(data, dict)
            and isinstance(data.get("columns"), list)
            and isinstance(data.get("rows"), list)
            and all(isinstance(row, list) for row in data["rows"])
            and not data.get("truncated")
        ):
            results.append(data)
    return results


def _producing(value: Any, results: list[dict[str, Any]]) -> dict[str, Any] | None:
    if isinstance(value, dict):
        shape = (len(value["rows"]), len(value["columns"]))
        fits = [r for r in results if (len(r["rows"]), len(r["columns"])) == shape]
    else:
        fits = [r for r in results if len(r["rows"]) == 1]
    return fits[-1] if fits else None


def _is_number(cell: Any) -> bool:
    return isinstance(cell, (int, float)) and not isinstance(cell, bool)


def _traces(value: Any, result: dict[str, Any], tolerance: float) -> bool:
    limit = Decimal(repr(tolerance))
    if not isinstance(value, dict):
        target = Decimal(repr(value))
        return any(_is_number(c) and abs(Decimal(repr(c)) - target) <= limit for c in result["rows"][0])
    for got_row, row in zip(value["rows"], result["rows"], strict=True):
        if len(got_row) != len(row):
            return False
        for got, cell in zip(got_row, row, strict=True):
            if _is_number(got) and _is_number(cell):
                if abs(Decimal(repr(got)) - Decimal(repr(cell))) > limit:
                    return False
            elif got != cell:
                return False
    return True


def _dataset_directory(checks: dict[str, Any]) -> tuple[Path | None, str]:
    name, version = checks.get("dataset"), checks.get("version")
    try:
        config = yaml.safe_load(Path("config/datasets.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return None, f"config/datasets.yaml cannot be read ({exc})"
    datasets = config.get("datasets") if isinstance(config, dict) else None
    entry = datasets.get(name) if isinstance(datasets, dict) else None
    if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
        return None, f"config/datasets.yaml has no dataset {name!r}"
    if entry.get("version") != version:
        return None, (
            f"checks.json reports {name!r} version {version!r}, "
            f"but config/datasets.yaml has version {entry.get('version')!r}"
        )
    return Path(entry["path"]), ""


def _read_csv(path: Path, key: str) -> dict[str, dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as stream:
        return {row[key]: row for row in csv.DictReader(stream)}


class RowFields:
    """Filter fields of order lines and purchase orders, read once from the run's dataset CSVs."""

    def __init__(self, checks: dict[str, Any] | None):
        self._checks = checks or {}
        self._rows: dict[str, dict[str, dict[str, str | None]]] | None = None
        self.problem = ""

    def _load(self) -> None:
        self._rows = {}
        directory, self.problem = _dataset_directory(self._checks)
        if directory is None:
            return
        try:
            products = _read_csv(directory / "products.csv", "product_id")
            orders = _read_csv(directory / "orders.csv", "order_id")
            lines = _read_csv(directory / "order_lines.csv", "order_line_id")
            purchases = _read_csv(directory / "purchase_orders.csv", "po_id")
        except (OSError, KeyError, csv.Error, UnicodeDecodeError) as exc:
            self.problem = f"the dataset CSVs cannot be read ({type(exc).__name__}: {exc})"
            return
        self._rows["purchase_orders"] = {
            po: {
                "product": row.get("product_id"),
                "warehouse": row.get("warehouse_id"),
                "supplier": row.get("supplier_id"),
                "category": products.get(row.get("product_id"), {}).get("category"),
                **{column: row.get(column) for column in _LOOKUP_DATES["purchase_orders"]},
            }
            for po, row in purchases.items()
        }
        self._rows["order_lines"] = {
            line: {
                "product": row.get("product_id"),
                "warehouse": orders.get(row.get("order_id"), {}).get("warehouse_id"),
                "supplier": products.get(row.get("product_id"), {}).get("supplier_id"),
                "category": products.get(row.get("product_id"), {}).get("category"),
                "order_date": orders.get(row.get("order_id"), {}).get("order_date"),
            }
            for line, row in lines.items()
        }

    def fields(self, table: str, identifier: str, date_column: str) -> dict[str, str | None] | None:
        if self._rows is None:
            self._load()
        row = self._rows.get(table, {}).get(identifier)
        if row is None:
            return None
        known = {name: row.get(name) or None for name in ("product", "warehouse", "supplier", "category")}
        known["month"] = (row.get(date_column) or "")[:7] or None
        return known


def _date_column(table: str, metric_sql: str | None) -> str:
    options = _LOOKUP_DATES[table]
    for marker in re.findall(r"/\*\s*filters:(\w+)\s*\*/", metric_sql or ""):
        if marker in options:
            return marker
    return options[0]


def _in_scope(table: str, identifier: str, filters: dict[str, str], cells: set[str],
              rows: RowFields, metric_sql: str | None) -> bool:
    if not filters or identifier in cells:
        return True
    if table in _LOOKUP_DATES:
        known = rows.fields(table, identifier, _date_column(table, metric_sql))
    else:
        names, parts = _ID_FIELDS.get(table, ()), identifier.split("|")
        known = dict(zip(names, parts, strict=True)) if names and len(parts) == len(names) else None
        if known and "month" in known:
            known["month"] = known["month"][:7]
    return known is not None and all(known.get(k) == v for k, v in filters.items())


@dataclass(frozen=True)
class BadDataEvidence:
    available: bool
    note: str = ""


def bad_data_evidence(
    *,
    question: dict[str, Any],
    metric_sql: str | None,
    queries_run: list[str],
    value_found: Any,
    checks: dict[str, Any] | None,
    checks_note: str,
    steps: list[dict[str, Any]] | None,
    rows: RowFields,
) -> BadDataEvidence:
    if checks is None:
        return BadDataEvidence(False, f"Bad data not considered: {checks_note}.")
    failed = [c for c in checks["checks"] if c["count"] > 0 and c["ids"]]
    if not failed:
        return BadDataEvidence(False)
    scope_tables = tables_in([metric_sql] if metric_sql else queries_run)
    producing = None
    if steps is not None and value_found is not None:
        producing = _producing(value_found, query_results(steps))
    cells = {c for row in producing["rows"] for c in row if isinstance(c, str)} if producing else set()
    filters = question["filters"]
    in_scope, looked_up = [], False
    for check in failed:
        if check["table"] not in scope_tables:
            continue
        looked_up = looked_up or (bool(filters) and check["table"] in _LOOKUP_DATES)
        ids = [i for i in check["ids"] if _in_scope(check["table"], i, filters, cells, rows, metric_sql)]
        if ids:
            in_scope.append((check, ids))
    if not in_scope:
        names = ", ".join(sorted({c["check"] for c in failed}))
        note = f"Bad data not used: the failed checks ({names}) are outside the question's scope."
        if looked_up and rows.problem:
            note += f" Failing row fields could not be read ({rows.problem}), so filtered rows were left out."
        return BadDataEvidence(False, note)
    summary = "; ".join(
        f"{check['check']} on {check['table']}, {len(ids)} in scope such as {', '.join(ids[:3])}"
        for check, ids in in_scope
    )
    lead = f"Failed checks reach the question's scope ({summary})"
    if steps is None:
        return BadDataEvidence(
            False,
            f"Bad data not used: {lead}, but transcripts.jsonl is unavailable, so the agent's "
            "query results cannot show that the damaged rows explain the miss.",
        )
    if value_found is None:
        return BadDataEvidence(False, f"Bad data not used: {lead}, but the reply has no value to trace.")
    if producing is None or not _traces(value_found, producing, question["answer"]["tolerance"]):
        return BadDataEvidence(
            False,
            f"Bad data not used: {lead}, but the reported value does not match the result of the "
            "agent's last query that could have produced it (a one-row result for a value, the same "
            "shape for a table).",
        )
    shown = json.dumps(value_found) if isinstance(value_found, dict) else fmt(Decimal(repr(value_found)))
    return BadDataEvidence(
        True,
        f"Bad data evidence: {lead}, and the reported value {shown} matches the result of the "
        "agent's last query that could have produced it.",
    )
