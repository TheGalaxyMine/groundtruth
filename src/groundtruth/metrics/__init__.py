"""Public access to the shared GroundTruth metric catalog."""

from collections.abc import Mapping
from decimal import Decimal
from math import isfinite
from pathlib import Path

import duckdb
import yaml

from ._catalog import Metric, MetricSummary, get_metric, list_metrics
from ._sql import bind_filters

__all__ = ["Metric", "MetricSummary", "compute", "get_metric", "list_metrics"]


def compute(id: str, filters: Mapping[str, str]) -> float | None:
    """Evaluate a catalog slice on the active database, preserving SQL NULL."""
    metric = get_metric(id)
    sql, parameters = bind_filters(metric["sql"], metric["filters"], filters)
    datasets = yaml.safe_load(Path("config/datasets.yaml").read_text(encoding="utf-8"))
    with duckdb.connect(datasets["database"], read_only=True) as db:
        result = db.execute(sql, parameters)
        if [column[0] for column in result.description] != [id]:
            raise ValueError(f"Expected a single column named {id!r}")
        rows = result.fetchmany(2)

    if len(rows) != 1:
        raise ValueError(f"Expected exactly one row for {id!r}")
    value = rows[0][0]
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float, Decimal))
        or not isfinite(value)
    ):
        raise ValueError(f"Expected a finite numeric result for {id!r}")
    return float(value)
