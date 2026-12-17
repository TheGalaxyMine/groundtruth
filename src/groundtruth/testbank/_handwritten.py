"""Validate the reviewed YAML and turn its metric or SQL instructions into keys."""

import json
import math
from datetime import date
from decimal import Decimal
from pathlib import Path

import duckdb
import yaml


class _UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ValueError("Duplicate YAML field in handwritten questions")
        return mapping


_FIELDS = {"question_id", "text", "metric_id", "filters", "type", "difficulty", "answerable"}


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _validate(case: dict, catalog: dict) -> None:
    if not isinstance(case, dict) or not _FIELDS <= case.keys():
        raise ValueError("Missing or malformed handwritten question fields")
    if not _text(case["question_id"]) or not _text(case["text"]):
        raise ValueError("A question needs a nonempty ID and text")
    if case["type"] not in ("single_metric", "multi_step", "vague", "unanswerable"):
        raise ValueError("Invalid question type")
    if case["difficulty"] not in ("easy", "medium", "hard"):
        raise ValueError("Invalid difficulty")
    if case["answerable"] is not (case["type"] != "unanswerable"):
        raise ValueError("Answerability must agree with the question type")
    metric_id = case["metric_id"]
    if metric_id is not None and (not _text(metric_id) or metric_id not in catalog):
        raise ValueError("Unknown metric ID")
    filters = case["filters"]
    if not isinstance(filters, dict) or not all(
        _text(k) and _text(v) for k, v in filters.items()
    ):
        raise ValueError("Filters must map names to string values")
    if not case["answerable"]:
        if case.keys() != _FIELDS:
            raise ValueError("Declines cannot supply a key, tolerance or SQL")
        return
    if case.keys() - _FIELDS - {"sql", "tolerance"}:
        raise ValueError("Unexpected field or hand-supplied answer")
    if not _number(case.get("tolerance")) or case["tolerance"] < 0:
        raise ValueError("A finite nonnegative tolerance is required")
    if "sql" in case:
        if not _text(case["sql"]):
            raise ValueError("Empty SQL")
    elif metric_id is None:
        raise ValueError("Supply a metric or reviewed SQL")


def _cell(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        value = float(value)
    if value is None or isinstance(value, (str, bool)) or _number(value):
        return value
    raise ValueError("Invalid cell or nonfinite number")


# Bare keywords such as current_date parse as column references.
_CLOCK_NAMES = {
    "current_date", "current_time", "current_timestamp", "localtime", "localtimestamp",
}


def _unstable(db: duckdb.DuckDBPyConnection) -> set[str]:
    # A function is unstable only if every overload is; date_part has stable ones.
    return {
        name for (name,) in db.execute(
            "SELECT function_name FROM duckdb_functions() GROUP BY function_name "
            "HAVING bool_and(stability IN ('VOLATILE', 'CONSISTENT_WITHIN_QUERY'))"
        ).fetchall()
    }


def _check_stable(node, unstable: set[str]) -> None:
    """Reject SQL whose answer depends on the clock, randomness, sampling or row order."""
    if isinstance(node, list):
        for item in node:
            _check_stable(item, unstable)
        return
    if not isinstance(node, dict):
        return
    if node.get("sample"):
        raise ValueError("Sampled SQL is not repeatable")
    if node.get("class") == "FUNCTION" and str(node.get("function_name")).lower() in unstable:
        raise ValueError("Volatile or time-dependent SQL")
    names = node.get("column_names")
    if node.get("class") == "COLUMN_REF" and len(names) == 1 and names[0].lower() in _CLOCK_NAMES:
        raise ValueError("Time-dependent SQL")
    types = [mod.get("type") for mod in node.get("modifiers") or []]
    if "LIMIT_MODIFIER" in types and "ORDER_MODIFIER" not in types:
        raise ValueError("LIMIT without ORDER BY is not repeatable")
    for value in node.values():
        _check_stable(value, unstable)


def _sql_key(db: duckdb.DuckDBPyConnection, sql: str) -> dict:
    # DuckDB serializes only SELECT statements. Inspect the outer query so an
    # ORDER BY inside a window or CTE cannot stand in for ordering the result.
    parsed = json.loads(db.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
    if parsed["error"] or len(parsed["statements"]) != 1:
        raise ValueError("Expected one read-only SELECT")
    modifiers = parsed["statements"][0]["node"]["modifiers"]
    _check_stable(parsed["statements"], _unstable(db))
    result = db.execute(sql)
    columns = [item[0] for item in result.description]
    rows = [[_cell(value) for value in row] for row in result.fetchall()]
    if not rows or rows == [[None]]:
        raise ValueError("Undefined SQL answer")
    if len(rows) == len(columns) == 1 and _number(rows[0][0]):
        return {"value": rows[0][0]}
    if not all(map(_text, columns)) or len({c.casefold() for c in columns}) != len(columns):
        raise ValueError("Table keys require distinct column names")
    if not any(mod["type"] == "ORDER_MODIFIER" for mod in modifiers):
        raise ValueError("Table keys require an outer ORDER BY")
    return {"columns": columns, "rows": rows}


def handwritten(database: Path, catalog: dict) -> list[dict]:
    from groundtruth import metrics

    source = Path("questions/handwritten.yaml").read_text(encoding="utf-8")
    cases = yaml.load(source, Loader=_UniqueLoader)
    if not isinstance(cases, list) or not cases:
        raise ValueError("Expected a sequence of handwritten cases")
    for case in cases:
        _validate(case, catalog)
    if len({case["question_id"] for case in cases}) != len(cases):
        raise ValueError("Duplicate handwritten ID")
    if len({" ".join(case["text"].casefold().split()) for case in cases}) != len(cases):
        raise ValueError("Duplicate handwritten question text")

    config = {"enable_external_access": False, "threads": 1}
    with duckdb.connect(str(database), read_only=True, config=config) as db:
        for case in cases:
            if "sql" in case:
                try:
                    case["answer"] = _sql_key(db, case.pop("sql"))
                except (ValueError, duckdb.Error) as exc:
                    raise ValueError(f"{case['question_id']}: invalid SQL key") from exc

    # Close the restricted SQL connection before the metric API opens its own.
    for case in cases:
        if not case["answerable"]:
            case["answer"] = None
            continue
        if "answer" not in case:
            value = metrics.compute(case["metric_id"], case["filters"])
            if not _number(value):
                raise ValueError(f"{case['question_id']}: undefined metric answer")
            case["answer"] = {"value": value}
        case["answer"]["tolerance"] = case.pop("tolerance")
    return cases
