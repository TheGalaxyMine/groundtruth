"""Read-only MCP tools over the active GroundTruth dataset.

Run `python -m groundtruth.mcp_server` from the repository root to serve the
four tools over stdio. The functions below are the same tools for direct use.
"""

from groundtruth.metrics import Metric, MetricSummary, get_metric, list_metrics

from ._query import (
    QueryBusy,
    QueryError,
    QueryRejected,
    QueryResult,
    QueryTimeout,
    QueryTooLarge,
    run_query,
)
from ._tables import Column, TableDescription, describe_table

__all__ = [
    "Column",
    "Metric",
    "MetricSummary",
    "QueryBusy",
    "QueryError",
    "QueryRejected",
    "QueryResult",
    "QueryTimeout",
    "QueryTooLarge",
    "TableDescription",
    "describe_table",
    "get_metric",
    "list_metrics",
    "run_query",
]
