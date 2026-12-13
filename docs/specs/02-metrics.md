# 02 · Metric definitions

Wave 1 · `feat/metrics` · Start after contract approval.

**Goal** — Give the MCP server, test bank and reports the same ten definitions and scalar results, including correctly filtered ratios.

**Ownership** — `src/groundtruth/metrics/` and its matching tests in `tests/metrics/`. The lead owns the catalog. Report definition changes to the lead with a reason.

## Reads and writes

Read [the metric contract](../contracts.md#metric-definitions), `config/metrics.yaml` and the active database named in `config/datasets.yaml`. Return summaries, definitions and computed values in memory. Leave the catalog and database unchanged. During parallel development use a temporary DuckDB fixture from the documented schema.

## Public interface

Expose these functions from `groundtruth.metrics`.

| Signature | Behavior |
|---|---|
| `list_metrics() -> list[MetricSummary]` | Return ID, name and description in catalog order. |
| `get_metric(id: str) -> Metric` | Return a validated definition with grain, filters, unit and SQL. |
| `compute(id: str, filters: Mapping[str, str]) -> float \| None` | Bind each supplied filter at every SQL marker, evaluate the query and return its single value. |

## Tests to write first

1. Validate all required fields, stable unique IDs, units, grain, filter names and SQL markers. Reject missing fields, duplicate IDs, unknown metrics, invalid months and unsupported filters. Verify catalog descriptions omit benchmark answers and that editing a returned object cannot change later results.
2. Compare the six unfiltered results to the [official SQL](../../data/README.md#the-six-kpis) at full precision within floating-point error. For all ten metrics, also check the displayed baselines below. The raw fraction `0.9774668…` displays as `97.75%`.
3. Exercise each filter alone and in combination. For P009 at W01 in March 2025 expect `3 / 31` stockout. P001 at W01 has no January receipts, so lead time, supplier on-time rate and cost per unit are null for that slice. Confirm category values are bound as data.
4. Use unequal order sizes to distinguish unit fill rate from line fill rate. Check that average order value counts distinct shipping orders and that on-time delivery uses shipped lines. Include December orders delivered in January and exclude open POs.
5. Verify the same filters reach both sides of turnover. Sum inventory value per day before averaging. Keep zero-shipment days in days of supply. Check empty slices and zero denominators return `None`, while a true zero rate returns `0.0`.

| Metric | 2025 | Metric | 2025 |
|---|---:|---|---:|
| Stockout rate | 2.54% | Inventory turnover | 13.52 |
| Order fill rate | 97.75% | Gross margin | 40.67% |
| Supplier lead time | 10.34 days | Supplier on-time rate | 78.88% |
| On-time delivery | 90.77% | Average order value | $232.35 |
| Cost per unit | $24.68 | Days of supply | 26.7 days |

Run `python -m pytest tests/metrics`. Confirm all ten catalog queries execute directly on the merged clean database at Gate 1.

**Done when** — Every metric in metrics.yaml returns a number from SQL
