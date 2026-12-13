# Phase 4: Evaluate Memory Against Baselines

## Status

Complete. All 10 frozen tasks (`F1`–`F5` on Flask, `T1`–`T5` on `typescript-eslint`) ran under `agent_buddy` and were compared against Phase 0 `plain` and `cgraphy` baselines. Focused tests passed in 10/10 runs (`T4` hit the 600s print timeout after completing its edit and passing its focused test).

## Evaluation Protocol

- **Agent & model:** `agy` CLI 1.1.13 (`-p --output-format stream-json --dangerously-skip-permissions --print-timeout 600s`), matching Phase 0.
- **Pinned commits:** Flask `49943b5a94413a530761350f04e896f76e8d620e`, `typescript-eslint` `9d219b51a1d7136b89735d88e9432167a8301f38`.
- **Condition (`agent_buddy`):**
  1. Create a fresh detached worktree at the pinned commit.
  2. Pre-index with `agent-buddy index <worktree> --db <worktree>/.agent-buddy/graph.sqlite --full` (recording indexing duration).
  3. Register `agy mcp add agent-buddy ... serve <worktree> --db <worktree>/.agent-buddy/graph.sqlite`, run the frozen task prompt, and remove the MCP registration afterward.
  4. Record `input_tokens`, `output_tokens`, `thinking_tokens`, `cache_read_tokens`, `total_tokens`, `cache_inclusive_tokens`, `tokens_before_first_edit`, `time_to_first_edit_seconds`, `duration_seconds`, `test_exit_code`, and changed files.
- **Quota at start (2026-12-12 22:54 IST):** `83%` weekly remaining, `46%` five-hour remaining.

## Results & Analysis

### Agent-Buddy Per-Task Results (`F1`–`F5`, `T1`–`T5`)

| Task | Status | Input | Output | Thinking | CLI `total_tokens` | `cache_read_tokens` | Cache-inclusive | Duration | TTFE | TBFE | Index time | Focused test |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| F1 | SUCCESS | 66,532 | 6,284 | 4,091 | 72,816 | 393,435 | 466,251 | 88.9s | 79.7s | 60,804 | 1.0s | Passed |
| F2 | SUCCESS | 61,339 | 5,072 | 2,738 | 66,411 | 306,802 | 373,213 | 91.1s | 86.5s | 56,458 | 1.0s | Passed |
| F3 | SUCCESS | 55,277 | 6,645 | 4,630 | 61,922 | 302,598 | 364,520 | 73.4s | 61.4s | 50,197 | 1.0s | Passed |
| F4 | SUCCESS | 59,514 | 3,370 | 1,502 | 62,884 | 279,685 | 342,569 | 66.8s | 58.7s | 54,490 | 1.0s | Passed |
| F5 | SUCCESS | 67,021 | 5,330 | 3,246 | 72,351 | 439,762 | 512,113 | 81.1s | 72.7s | 63,446 | 1.1s | Passed |
| **Flask subtotal** | 5/5 | 309,683 | 26,701 | 16,207 | **336,384** | **1,722,282** | **2,058,666** | **401.3s** | — | — | **5.2s** | 5/5 passed |
| T1 | SUCCESS | 125,717 | 16,181 | 8,662 | 141,898 | 1,649,899 | 1,791,797 | 430.3s | 136.8s | 106,124 | 14.0s | Passed |
| T2 | SUCCESS | 112,449 | 12,535 | 8,197 | 124,984 | 1,415,010 | 1,539,994 | 188.1s | 162.4s | 109,741 | 14.1s | Passed |
| T3 | SUCCESS | 81,914 | 7,971 | 4,316 | 89,885 | 693,497 | 783,382 | 119.4s | 103.6s | 81,600 | 14.0s | Passed |
| T4 | ERROR (timeout) | 208,698 | 17,553 | 11,988 | 226,251 | 1,808,132 | 2,034,383 | 596.5s | 182.0s | 126,332 | 14.0s | Passed |
| T5 | SUCCESS | 171,482 | 18,899 | 11,305 | 190,381 | 3,133,899 | 3,324,280 | 283.8s | 239.1s | 171,970 | 14.1s | Passed |
| **TS subtotal** | 4/5 + 1 timeout | 700,260 | 73,139 | 44,468 | **773,399** | **8,700,437** | **9,473,836** | **1,621.1s** | — | — | **70.1s** | 5/5 passed |

*(TTFE = time to first edit; TBFE = CLI `total_tokens` before first edit.)*

### Three-Way Comparison (n = 5 per language per condition; `agy` CLI 1.1.13)

| Language | Condition | CLI `total_tokens` | `cache_read_tokens` | Cache-inclusive | Total duration | Focused tests |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| Python (Flask) | Plain | 299,269 | 1,231,508 | 1,530,777 | 322.8s | 5/5 passed |
| Python (Flask) | cgraphy | 276,646 | 1,222,844 | 1,499,490 | 313.9s | 5/5 passed |
| Python (Flask) | **agent_buddy** | 336,384 | 1,722,282 | 2,058,666 | 401.3s | 5/5 passed |
| TypeScript (`typescript-eslint`) | Plain | 658,179 | 7,459,202 | 8,117,381 | 1,255.9s | 5/5 passed |
| TypeScript (`typescript-eslint`) | cgraphy | 757,632 | 10,260,889 | 11,018,521 | 1,071.4s | 5/5 passed |
| TypeScript (`typescript-eslint`) | **agent_buddy** | 773,399 | 8,700,437 | 9,473,836 | 1,621.1s | 5/5 passed |

### Hypothesis Decision & Limitations

1. **Cold-start single-session tasks do not show a net token win over `plain` exploration:**
   - On **Flask** (83 files), `agent_buddy` used **+12.4% more CLI tokens** (`+34.5%` cache-inclusive) and **+24.3% longer duration** than `plain`. On small repositories, MCP tool overhead outweighs graph lookup because `plain` search locates target files in 1–2 calls.
   - On **TypeScript** (`typescript-eslint`, 2,882 files), `agent_buddy` used **14.0% fewer cache-inclusive tokens than `cgraphy`** (`9.47M` vs. `11.02M`) and **indexed 4.5x faster** (`14.0s` vs. `62.8s`), and beat `plain` on `T5` (`3.32M` vs. `4.32M` cache-inclusive, `283.8s` vs. `603.1s`), but overall used **+17.5% CLI tokens** (`+16.7%` cache-inclusive) compared with `plain`.
2. **Why & what this means:**
   - These 10 tasks started with an **empty notes database** (no prior session notes or decisions), so the evaluation measured cold graph retrieval rather than cross-session resumed memory.
   - **Recommendation:** Allow bypassing the graph on small repositories (`<~200` files), and evaluate cross-session resumed tasks (pre-populated with fresh/stale notes) separately rather than claiming a cold-start token win.
   - **Sample size & variability:** `n=1` per task-condition pair (`10` tasks × `3` conditions = `30` runs); `T4 (agent_buddy)` hit the 600s CLI print timeout during post-edit verification (`test_rc=0`), and `F1`/`F2`/`T4` Phase 0 runs did not record `TTFE`/`TBFE`. Raw logs are saved under `benchmarks/phase4/raw/`.
