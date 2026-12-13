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

## Large Monorepo Resumed-Memory Study (`typescript-eslint`, `T1` and `T5`)

Runner: [run_ts_resumed_eval.py](benchmarks/phase7/run_ts_resumed_eval.py) (pre-populated Session 1 notes on `ScopeManager`/`BlockScope`/`es6-block-scope` for `T1` and `parse`/`convert` for `T5`). Raw logs in `benchmarks/phase7/raw/`.

| Task | Condition | CLI `total_tokens` | `cache_read_tokens` | Cache-inclusive | TTFE | TBFE | Focused test |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| T1 | Plain (Phase 0) | 139,753 | 1,546,560 | 1,686,313 | 151.7s | — | Passed |
| T1 | Cold `agent_buddy` (Phase 4) | 141,898 | 1,649,899 | 1,791,797 | 136.8s | 106,124 | Passed |
| T1 | **Resumed `agent_buddy`** | 203,907 | 3,476,175 | 3,680,082 | 217.7s | 163,632 | Passed |
| T5 | Plain (Phase 0) | 232,429 | 4,084,438 | 4,316,867 | 275.1s | — | Passed |
| T5 | Cold `agent_buddy` (Phase 4) | 190,381 | 3,133,899 | 3,324,280 | 239.1s | 171,970 | Passed |
| T5 | **Resumed `agent_buddy`** | **172,359** | **2,670,061** | **2,842,420** | **209.9s** | **131,987** | Passed |

- **Takeaway:** On `T5` (deep parser/AST conversion task), pre-populated Session 1 notes reduced cache-inclusive tokens by **34.2% vs. `plain`** (`2.84M` vs. `4.32M`) and **14.5% vs. cold `agent_buddy`** (`2.84M` vs. `3.32M`), while cutting time-to-first-edit from `275.1s` to `209.9s` (`-65.2s`). `T1` used more tokens due to extra verification turns (`n=1` variability; `T5` hit the 600s CLI print timeout after completing its edit and passing its focused test).
