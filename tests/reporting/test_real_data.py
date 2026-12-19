"""fact_kpi on the real checked raw dataset, with a Gate 3 shaped run."""

from statistics import mean

import pytest
from reporting_helpers import outcomes, question

from groundtruth import metrics
from groundtruth.reporting import export

OFFICIAL = {
    "stockout_rate": 0.0254,
    "order_fill_rate": 0.9775,
    "supplier_lead_time": 10.34,
    "on_time_delivery": 0.9077,
    "cost_per_unit": 24.68,
    "inventory_turnover": 13.52,
}


def test_fact_kpi_on_checked_raw_data(raw_project):
    bank = [question("q-ff12270846c96aab", filters={"product": "P009", "warehouse": "W01", "month": "2025-03"},
                     value=3 / 31)]
    # The Gate 3 run was judged under an older scratch judge ID.
    raw_project.write_run("2026-12-18-04", outcomes("2026-12-18-04", bank, judge_id="gemini-judge"), bank=bank)
    export("2026-12-18-04")
    _, kpis = raw_project.csv("fact_kpi.csv")
    catalog = [m["id"] for m in metrics.list_metrics()]
    assert len(kpis) == len(catalog) * 31 * 13
    index = {(r["metric_id"], r["product_id"], r["month"]): r for r in kpis}

    def value(metric_id, product="", month=""):
        text = index[(metric_id, product, month)]["value"]
        return None if text == "" else float(text)

    for metric_id, official in OFFICIAL.items():
        assert value(metric_id) == pytest.approx(official, abs=0.00005 if official < 1 else 0.005)
    assert value("stockout_rate", "P009", "2025-03-01") == pytest.approx(
        metrics.compute("stockout_rate", {"product": "P009", "month": "2025-03"})
    )
    assert value("cost_per_unit", "P017", "2025-07-01") == pytest.approx(
        metrics.compute("cost_per_unit", {"product": "P017", "month": "2025-07"})
    )
    # Annual totals come from compute over the whole year, never an average of months.
    months = [f"2025-{m:02d}-01" for m in range(1, 13)]
    assert mean(value("order_fill_rate", "", m) for m in months) != pytest.approx(OFFICIAL["order_fill_rate"],
                                                                               abs=1e-6)
    assert mean(value("stockout_rate", "", m) for m in months) != pytest.approx(value("stockout_rate"), abs=1e-9)
