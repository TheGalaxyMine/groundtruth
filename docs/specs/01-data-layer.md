# 01 · Data layer

Wave 1 · `feat/data-layer` · Start after contract approval.

**Goal** — Build a repeatable DuckDB load and show exactly which source rows fail each check. Preserve the evidence for the grader.

**Ownership** — `src/groundtruth/data/` and its matching tests in `tests/data/`. Read [the data contract](../contracts.md#datasets-and-checks) and [the dataset guide](../../data/README.md). Never edit either dataset, its manifest or the generator.

## Reads and writes

- Read `config/datasets.yaml` and all nine CSVs under the selected input directory. The test suite reads `data/planted_bugs/manifest.json` as the expected result.
- Write the active `data/groundtruth.duckdb` and `data/checks.json` at runtime. Load original rows without deduplication, key repair or removal of invalid values. Run checks on every load.
- Keep failures inspectable. A failed quality check stops the normal pipeline before model calls. Reloading `raw` after a planted run must restore clean tables and a passing report.

## Public interface

Expose both functions from `groundtruth.data`.

| Signature | Behavior |
|---|---|
| `load_dataset(name: str) -> Path` | Select the named input, replace all dataset tables, run checks and return the database path. |
| `run_checks() -> CheckReport` | Evaluate the active tables, write and return the report defined in the contracts. |

Support `python -m groundtruth.data --dataset raw` and `python -m groundtruth.data --dataset planted_bugs`. Print the report location and failing check names. Exit nonzero on a load error or failed check.

## Tests to write first

1. Load `raw` twice in isolation. Match every column and row count in the dataset guide, verify date and numeric types and require zero failed checks. Reject an unknown dataset or missing CSV without publishing a partial database.
2. Verify key uniqueness, required fields, foreign keys, nonnegative quantities and date ordering. Accept the 24 open POs, 289 unshipped lines and January 2026 deliveries of December orders.
3. For each product and warehouse, check prior end-of-day stock plus receipts minus shipments. Use `inventory_policy.order_up_to` as starting stock on January 1. Reconcile shipments with order lines by order date and receipts with received POs by receipt date.
4. **Find every bug listed in `data/planted_bugs/manifest.json`.** Compare the actual set of `(check, table, id)` triples for the seven checks below to all 137 expected cases, stripping `.csv` from manifest table names. A matching total alone cannot pass. Detect each defect from the rows without reading the manifest in production.
5. Re-run checks and compare results apart from the timestamp. Restore `raw` and ensure no previous failures remain. Test the CLI exit status, database and check report in a temporary location.

| Check | IDs | Evidence |
|---|---:|---|
| `duplicate_order_lines` | 60 | Repeated `order_line_id`, counted once per key |
| `missing_product_id` | 25 | Null or blank product on an order line |
| `unknown_product_id` | 15 | Nonblank product absent from `products` |
| `delivered_before_shipped` | 10 | Delivery precedes shipment |
| `negative_on_hand` | 12 | Negative end-of-day stock, keyed by date, warehouse and product |
| `received_before_ordered` | 8 | PO received before its order date |
| `unit_cost_in_cents` | 7 | PO cost about 100 times standard product cost, distinguishable from normal price changes |

Run `python -m pytest tests/data`. Additional balance violations may accompany the seven named checks. Report them separately.

**Done when** — The checks catch every planted bug
