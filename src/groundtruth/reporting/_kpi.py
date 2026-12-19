"""fact_kpi: one clean value per metric, product and month from the shared definitions.

Every value comes from `metrics.compute` on checked raw data, including the
product, month and overall totals. A total is computed over its whole slice and
never averaged from monthly ratios, whose denominators differ.
"""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import duckdb
import yaml

from groundtruth import metrics

from ._errors import ReportingError

DATASETS = Path("config/datasets.yaml")
CATALOG = Path("config/metrics.yaml")
WORKERS = 8


def checked_raw() -> tuple[Path | None, str, str]:
    """Return (database, dataset version, "") for checked raw data, or (None, "", reason)."""
    try:
        config = yaml.safe_load(DATASETS.read_text(encoding="utf-8"))
        database = Path(config["database"])
        report_path = Path(config["check_report"])
        version = config["datasets"]["raw"]["version"]
    except (OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        return None, "", f"{DATASETS} cannot be read ({exc})"
    if not report_path.is_file():
        return None, "", f"there is no check report at {report_path}"
    if not database.is_file():
        return None, "", f"there is no database at {database}"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "", f"{report_path} is not a readable check report"
    if not isinstance(report, dict) or report.get("dataset") != "raw" or report.get("version") != version:
        found = report.get("dataset") if isinstance(report, dict) else None
        return None, "", f"the active dataset is {found!r}, not checked raw {version}"
    if report.get("passed") is not True:
        return None, "", "the active raw data failed its checks"
    # A load publishes its report after the database, so an older report belongs to another load.
    if report_path.stat().st_mtime_ns < database.stat().st_mtime_ns:
        return None, "", f"{report_path} predates the active database"
    return database, version, ""


def compute_kpis(database: Path, dataset_version: str) -> list[dict[str, Any]]:
    catalog = [metrics.get_metric(m["id"]) for m in metrics.list_metrics()]
    metrics_version = hashlib.sha256(CATALOG.read_bytes()).hexdigest()
    with duckdb.connect(str(database), read_only=True) as keep:
        # Holding this connection keeps the database open for each compute call.
        products = [r[0] for r in keep.execute("SELECT DISTINCT product_id FROM products ORDER BY 1").fetchall()]
        months = [
            r[0]
            for r in keep.execute(
                "SELECT DISTINCT strftime(date, '%Y-%m') FROM inventory_daily WHERE date IS NOT NULL ORDER BY 1"
            ).fetchall()
        ]
        slices = []
        for metric in catalog:
            product_options = [*products, None] if "product" in metric["filters"] else [None]
            month_options = [*months, None] if "month" in metric["filters"] else [None]
            for product in product_options:
                for month in month_options:
                    slices.append((metric, product, month))

        def evaluate(item):
            metric, product, month = item
            filters = {}
            if product is not None:
                filters["product"] = product
            if month is not None:
                filters["month"] = month
            return metrics.compute(metric["id"], filters)

        try:
            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                values = list(pool.map(evaluate, slices))
        except (ValueError, duckdb.Error) as exc:
            raise ReportingError(f"Could not compute fact_kpi: {exc}") from exc

    rows = []
    for (metric, product, month), value in zip(slices, values, strict=True):
        if product is not None and month is not None:
            level = "product_month"
        elif product is not None:
            level = "product_total"
        elif month is not None:
            level = "month_total"
        else:
            level = "total"
        rows.append({
            "metric_id": metric["id"],
            "product_id": product,
            "month": None if month is None else f"{month}-01",
            "level": level,
            "value": value,
            "unit": metric["unit"],
            "dataset_version": dataset_version,
            "metrics_version": metrics_version,
        })
    return rows
