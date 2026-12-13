# Phase 7: Cross-Session Resumed-Memory Evaluation

## Status

Harness implemented and verified in `--dry-run` mode (`fresh` / `stale` / `check` drift states confirmed).

## Harness Design (`benchmarks/phase7/run_resumed_eval.py`)

- **Session 1:** Indexes a multi-module Python repository (`tax.py`, `discounts.py`, `invoice.py`, `test_invoice.py`) and saves notes + a constraining `Decision` on `compute_tax`, `apply_coupon`, and `finalize_invoice`.
- **Controlled Code Drift:** Updates `compute_tax` default rate (`0.08` -> `0.10`) and runs incremental re-indexing:
  - `compute_tax` note -> `stale`
  - `finalize_invoice` (direct caller) note -> `check`
  - `apply_coupon` (unrelated) note -> `fresh`
- **Session 2:** Compares `plain` vs. `agent_buddy` MCP on adding a resumed regression test for `finalize_invoice(100.0, 'SAVE10')`.

## Verification Log

- `PYTHONPATH=. .venv/bin/python benchmarks/phase7/run_resumed_eval.py --dry-run` confirmed `n_tax_status: "stale"`, `n_disc_status: "fresh"`, `n_inv_status: "check"`.
- Live pair (`PYTHONPATH=. .venv/bin/python benchmarks/phase7/run_resumed_eval.py`):
  - `plain`: `74.05s`, `37,995` CLI total (`95,685` cache-read, `133,680` cache-inclusive); added `SAVE10` test passed (`1 passed, 1 pre-existing drifted test failed` on `108.0 != 110.0`).
  - `agent_buddy`: `70.75s`, `48,503` CLI total (`152,522` cache-read, `201,025` cache-inclusive); added `SAVE10` test passed (`1 passed, 1 pre-existing drifted test failed` on `108.0 != 110.0`).
  - **Finding:** On a 4-file toy repo, MCP overhead (+10.5k CLI tokens) exceeds plain search, consistent with Phase 4's small-repo finding; `agent_buddy` completed 3.3s faster and accurately surfaced `stale`/`check`/`fresh` states.
