# Decision log

- 2026-12-13 — Use DuckDB as the database so the same SQL can run locally on CSV data without a hosted service.
- 2026-12-13 — Use simulated 2025 operations for Mesquite Supply Co., a fictional distributor, built by `scripts/generate_data.py` with seed 2025 so the published baseline is reproducible without exposing real business records.
- 2026-12-13 — Keep `scripts/` outside component ownership. Nobody edits it because the generator establishes the provenance of both datasets.
- 2026-12-13 — Count a stockout when `inventory_daily.on_hand_units = 0` at end of day because each row represents one product at one warehouse on one day.
- 2026-12-13 — Measure on-time delivery per shipped line to match the official 90.77% baseline. Retain the 84.47% order-level alternative for questions about ambiguity.
- 2026-12-13 — Use inventory date, customer order date and PO receipt date for monthly slices so stock snapshots, order cohorts and received purchases each use their own business event.
- 2026-12-13 — Apply bound filters before aggregation, including both sides of turnover, so recomputing a slice preserves the correct denominators.
- 2026-12-13 — Store rates as fractions and keep unrounded answers so display rounding cannot change the SQL key. Return null when a ratio has no denominator.
- 2026-12-13 — Keep the checked clean answer key even for planted-bug runs so a correct query over damaged data can be distinguished from an agent error.
- 2026-12-13 — Keep benchmark values out of metric descriptions because agents can read them through both catalog tools before running SQL.
- 2026-12-13 — Save the bank, check report, model rates and versions with each run and keep graded history in a separate results database so a data reload cannot erase the evidence for a score.
- 2026-12-13 — Estimate model cost at the configured standard token rates so comparisons use consistent units. Local inference carries zero API charges.
- 2026-12-13 — Select the first configured judge other than the responding model and record its ID so no model grades its own response.
- 2026-12-13 — Require a matching answer and an explanation score of at least 3 out of 4 so a correct number with an invented explanation still counts as a miss.
- 2026-12-13 — Give repeat runs on the same UTC date a numeric suffix so consistency trials retain three separate answer sets.
- 2026-12-13 — Give Reporting the workflow exception in the thread plan because the nightly job coordinates the reporting and alert steps. All other workers stay in their packages and matching tests.
