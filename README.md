# Agent Buddy

**Content-hash-verified persistent symbol memory and caller staleness propagation for coding agents** (MIT Licensed).

Agent Buddy builds a multi-language Tree-sitter property graph in SQLite (**Python**, **JavaScript/TypeScript**, and **Go**), attaches source-hash-verified notes and architectural decisions to individual symbols and files, propagates `"check"` warnings to direct callers when callees change, and serves budget-limited task context over MCP. It also includes a local web graph viewer and an experimental `asyncio` worktree scheduler.

## Architecture

```text
agent_buddy/
  models.py              # Shared File, Symbol, Test, Note, Decision, Edge types
  store.py               # SQLite typed graph store (schema_version=2, incremental ops)
  indexer.py             # Directory walker, exclusions, full + incremental indexing, linking
  notes.py               # Note & Decision manager, hash staleness, caller 'check' flagging
  retrieval.py           # Personalized PageRank context(task, budget) engine (MCP-free)
  mcp_server.py          # Stdio FastMCP server (context, save_note, save_decision, refresh, supersede)
  adapters.py            # AgentAdapter, AntigravityAdapter (agy), CopilotAdapter
  scheduler.py           # AsyncTaskScheduler, W/W & W/R conflict rules, LeaseManager, worktrees
  viewer.py              # Local HTTP graph viewer & /api/graph JSON endpoint
  config.py              # .agent-buddy.toml / .agent-buddy.json loader
  cli.py                 # CLI: index, stats, inspect, context, note-*, decision-*, serve, view
  plugins/
    base.py              # LanguagePlugin interface
    python_plugin.py     # Tree-sitter Python extractor
    jsts_plugin.py       # Tree-sitter JS/JSX/TS/TSX extractor
    go_plugin.py         # Tree-sitter Go extractor
```

## Installation

Requires Python 3.11+:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install tree-sitter tree-sitter-python tree-sitter-javascript tree-sitter-typescript tree-sitter-go "mcp>=1.2,<2.0" pytest
# Option A: install editable if setuptools is present
.venv/bin/python -m pip install --no-build-isolation --no-deps -e .
# Option B: add repo to site-packages without setuptools (portable across Python 3.11+)
.venv/bin/python -c "import site, pathlib; (pathlib.Path(site.getsitepackages()[0]) / 'agent_buddy.pth').write_text(str(pathlib.Path.cwd()) + '\n')"
```

## Configuration

Optional `.agent-buddy.toml` (or `.agent-buddy.json`) at the repository root configures exclusions, SQLite storage path, default context budget, and worker cap:

```toml
exclude_dirs = ["generated", "tmp_out"]
db_path = ".agent-buddy/graph.sqlite"
context_budget = 4000
max_workers = 1
```

Default exclusions always skip `.git`, `.hg`, `.svn`, `.venv`, `venv`, `env`, `node_modules`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `dist`, `build`, `coverage`, `.next`, `.turbo`, and `.agent-buddy`. Keep `max_workers = 1` on a personal Pro login; raise it only for eligible API-key usage.

## CLI, Viewer & MCP Usage

```bash
# Full or incremental index
.venv/bin/python -m agent_buddy.cli index /path/to/repo --full
.venv/bin/python -m agent_buddy.cli index /path/to/repo

# Inspect graph stats, files, or symbols
.venv/bin/python -m agent_buddy.cli stats /path/to/repo/.agent-buddy/graph.sqlite
.venv/bin/python -m agent_buddy.cli inspect /path/to/repo/.agent-buddy/graph.sqlite --symbol my_func

# Retrieve budget-limited task context without MCP
.venv/bin/python -m agent_buddy.cli context /path/to/repo "Fix my_func edge case" --budget 4000

# Launch the local interactive web graph viewer (http://127.0.0.1:8765/)
.venv/bin/python -m agent_buddy.cli view /path/to/repo/.agent-buddy/graph.sqlite --port 8765

# Register stdio MCP server with Antigravity CLI
agy mcp add agent-buddy /path/to/.venv/bin/python -m agent_buddy.cli serve /path/to/repo
```

## Note Freshness & Decisions

Notes and Decisions are stored with the target `File` or `Symbol` content hash and optional `agent_name`/`session_id` provenance:

```bash
.venv/bin/python -m agent_buddy.cli note-save db.sqlite "sym:app.py:foo:10" "Validates input" --agent agy
.venv/bin/python -m agent_buddy.cli note-list db.sqlite
.venv/bin/python -m agent_buddy.cli note-refresh db.sqlite note:abc123
.venv/bin/python -m agent_buddy.cli note-supersede db.sqlite note:abc123 "Updated invariant"
.venv/bin/python -m agent_buddy.cli decision-save db.sqlite "sym:app.py:foo:10" "Keep pure" "No I/O"
```

When code changes on re-index:
- Notes on modified targets are marked `stale`.
- Notes on deleted targets are marked `deleted_target`.
- Fresh notes on direct callers of changed/deleted symbols are flagged `check` rather than declared false.

## Graph-Aware Scheduling (Bonus)

`agent_buddy/scheduler.py` coordinates concurrent tasks with `asyncio`:
- **Conflict rules:** `W/W` overlap never runs together; `W/R` overlap is serialized; `R/R` and disjoint areas run concurrently.
- **Isolation & safety:** Each worker runs in its own Git worktree, edits outside `write_areas` pause with `needs_replan`, tests run before sequential merging, and expiring lock leases (`LeaseManager`) reclaim abandoned tasks.

## Known Static-Analysis Limits

- **Dynamic calls:** `getattr(...)()`, computed member calls (`handlers[key]()`), and `eval` are recorded as `calls` edges with `confidence="unknown"` and `target_raw` preserved rather than inventing edges.
- **External / unresolvable imports:** Third-party packages and unresolvable paths are recorded as `imports` with `confidence="unknown"`.
- **Syntax errors:** Files with parse errors set `has_syntax_errors=True` on the `File` node while still emitting recoverable symbols.
- **Test links:** `tests` edges carry `exact` (direct static call) or `heuristic` (global name match) confidence.

## Evaluation Summary

### 1. Cold-Start 10-Task Matrix (Phases 0 & 4)
30 matched runs across 10 frozen regression-test tasks (`F1`–`F5` on `pallets/flask`, `T1`–`T5` on `typescript-eslint`) using `agy` CLI 1.1.13 (`n=1` per task-condition; full logs in [PHASE_ZERO.md](PHASE_ZERO.md) and [PHASE_FOUR.md](PHASE_FOUR.md)). *Note: Phases 4 and 7 agent-run comparisons used graphs built prior to the call-resolver fix (`64af9db`).*

| Language | Condition | CLI `total_tokens` | Cache-inclusive | Duration | Focused tests |
| --- | --- | ---: | ---: | ---: | --- |
| Python (Flask) | Plain | 299,269 | 1,530,777 | 322.8s | 5/5 passed |
| Python (Flask) | cgraphy | 276,646 | 1,499,490 | 313.9s | 5/5 passed |
| Python (Flask) | **agent_buddy** | 336,384 | 2,058,666 | 401.3s | 5/5 passed |
| TypeScript (`typescript-eslint`) | Plain | 658,179 | 8,117,381 | 1,255.9s | 5/5 passed |
| TypeScript (`typescript-eslint`) | cgraphy | 757,632 | 11,018,521 | 1,071.4s | 5/5 passed |
| TypeScript (`typescript-eslint`) | **agent_buddy** | 773,399 | 9,473,836 | 1,621.1s | 5/5 passed |

**Cold-start finding:** Without prior session notes, `agent_buddy` used **+12.4% more CLI tokens on Flask** and **+17.5% more CLI tokens on `typescript-eslint`** than `Plain` exploration (and took longer overall), confirming that cold-start graph/MCP overhead does not beat `Plain` search.

### 2. Resumed-Memory Study on `typescript-eslint` (Phase 7)
Using **author-written** Session 1 notes (`T1`, `T5`) in [PHASE_SEVEN.md](PHASE_SEVEN.md) (Session 1 indexing/note-writing cost is not charged against Session 2):
- **`T5` (`parse.test.ts`):** `resumed_agent_buddy` used `172,359` CLI total (`2,842,420` cache-inclusive, `TTFE=209.9s`) vs. `Plain` (`232,429` CLI / `4,316,867` cache-inclusive, `TTFE=275.1s`) and cold `agent_buddy` (`190,381` CLI / `3,324,280` cache-inclusive). Note: `T5 plain` ran `603.1s` (past the `600s` print timeout), so its upper bound may be censored.
- **`T1` (`ScopeManager`):** `resumed_agent_buddy` used `203,907` CLI total (`3,680,082` cache-inclusive, `TTFE=217.7s`), which is **2.18× worse in cache-inclusive tokens** than `Plain` (`1,686,313`) due to extra verification turns (`n=1`).

### 3. Simulated Dry-Run Scheduling Sanity Check (Phase 9)
3 independent tasks with `0.25s` simulated model wait in [PHASE_NINE.md](PHASE_NINE.md): `sequential` (`0.964s`, `0` conflicts) vs. `scheduled_w2` (`0.688s`, `0` conflicts). No live multi-LLM scheduling runs have been executed yet.

### 4. Scale, Incremental & Retrieval Metrics (3-Repeat Medians, [benchmarks/scale_metrics.py](benchmarks/scale_metrics.py))
Measured across 3 repeats per repository (`budget=4000`, saved in [benchmarks/scale_metrics.json](benchmarks/scale_metrics.json)):

| Repository | Files | Symbols | Tests | Edges | Median full index | No-op | Body-only 1-file (`p50`/`p95`/`max`, `n=30`) | Structural 1-file (worst-case) | Retrieval median | DB size |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `Agent_Agent` | 39 | 202 | 32 | 3,376 | 0.199s | 3.15ms | 13.71ms / 22.53ms / 23.82ms | 48.89ms (`close`, 60 sites) | 17.23ms | 1.92 MB |
| `pallets/flask` | 83 | 1,225 | 397 | 6,229 | 0.357s | 5.39ms | 21.14ms / 30.96ms / 36.50ms | 101.44ms (`get`, 369 sites) | 42.72ms | 3.72 MB |
| `typescript-eslint` | 2,882 | 29,557 | 1,000 | 156,595 | 14.248s | 165.25ms | 434.94ms / 489.16ms / 490.36ms | 7,294.90ms (`__privateSet`, 1,727 sites) | 410.59ms | 171.91 MB |

*(Note: Eliminating per-file FTS5 fallback scans on fresh loads, batching `nodes`/`nodes_fts` inserts with `executemany`, and using `PRAGMA synchronous=NORMAL` restored `typescript-eslint` full indexing to `14.248s`. Body-only edits skip cross-file caller re-resolution (`434.94ms` p50 on `typescript-eslint`), whereas structural edits to high-fan-in symbols re-resolve all matching `call_sites` (`7.29s` worst-case for `__privateSet` with 1,727 sites). Relational `call_sites`, `file_imports`, and `fts_map` tables trade `+28 MB` (`171.91 MB` vs `~144 MB`) for fast incremental updates, and incremental-vs-full edge equivalence is verified across `test_incremental_equals_full_across_edit_sequence`, a 35-step randomized suite `test_randomized_incremental_equals_full_35_steps`, and 100 real `pallets/flask` commits (`100/100` identical).)*

### 5. Retrieval Quality, Staleness & Unknown-Call Ablations (Zero-LLM)
- **Gold-file `Recall@budget` ([eval_retrieval_quality.py](benchmarks/eval_retrieval_quality.py), [retrieval_quality.json](benchmarks/retrieval_quality.json)):** On `pallets/flask`, 2-hop PPR achieves `1.000` recall (`0.900` MRR) across `1k/2k/4k/8k` budgets vs. `0.900` (`0.800` MRR) for keyword-only matching. On `typescript-eslint`, with SQLite FTS5 + file-path seeding, 2-hop PPR achieves `0.200–0.300` recall across `1k–8k` budgets (up from `0.100–0.200`, though query-vocabulary mismatch on `10` tasks dominates small differences).
- **Controlled Staleness & AST-Hash Study ([eval_staleness_ablation.py](benchmarks/eval_staleness_ablation.py), [staleness_ablation.json](benchmarks/staleness_ablation.json)):** Across 4 semantic and 4 cosmetic mutations, raw-byte hashing catches `100%` of semantic changes but triggers `100%` false-positive staleness on whitespace/comment edits, whereas both regex-normalized and Tree-sitter AST-normalized hashing achieve `100%` true-positive and `0%` false-positive staleness. Direct callers are flagged `check` while unrelated siblings remain `fresh`.
- **Git-History Replay, Blind `check`-Flag Precision & Call-Graph Recall ([eval_flask_replay.py](benchmarks/eval_flask_replay.py), [score_balanced_labels.py](benchmarks/score_balanced_labels.py), [eval_call_recall.py](benchmarks/eval_call_recall.py)):** Replaying 15 commits on `Agent_Agent` with 20 seeded notes yielded `11` `fresh`, `7` `stale`, `2` `check`, `0` `deleted_target` ([git_history_staleness.json](benchmarks/git_history_staleness.json)). Replaying 100 real `pallets/flask` commits with `312` seeded caller notes verified `100/100` incremental-vs-full edge equivalence and emitted `167` `check` events across `20` commits ([flask_replay.json](benchmarks/flask_replay.json), down from `257` events across `29` commits before AST-token hashing and builtin exclusions). Blind hand-labelling of a cluster-balanced sample (`<= 3` events per commit, `n=53` across all `20` commits, inspecting each callee's own AST diff + caller code in [flask_check_balanced_labelled.json](benchmarks/flask_check_balanced_labelled.json)) yielded **`80.0%` per-commit macro precision** (`95%` cluster-bootstrap CI `[61.7%, 95.0%]`; pooled `77.4%`, `41/53`, CI `[57.9%, 94.2%]`), with `9` non-behavioral typing/formatting FPs and `3` false-edge FPs. Against an `ast`+MRO ground truth of `179` internal caller-callee pairs in `src/flask/` ([flask_call_recall.json](benchmarks/flask_call_recall.json)), Agent Buddy achieves **`78.2%` overall recall (`140/179`)**: `93.5%` on cross-file imports (`29/31`), `90.3%` on same-class `self.` calls (`84/93`), `74.3%` on same-file bare calls (`26/35`), and `0.0%` on inherited `self.` calls (`0/19`, as MRO inheritance is not yet modelled).
- **Unknown-Call Breakdown & Caller Fan-In ([eval_unknown_calls.py](benchmarks/eval_unknown_calls.py), [unknown_calls_breakdown.json](benchmarks/unknown_calls_breakdown.json)):** Of `2,469` unknown calls in Flask (`71%` of calls), `1,627` are `unresolved_member_call`, `401` `builtin_or_test_api`, `273` `unresolved_bare_call`, `78` `chained_member_call`, `47` `string_bracket_member`, and `43` true `dynamic_or_computed` (caller fan-in median `1.0`, p95 `13`, max `45`). Of `84,936` unknown calls in `typescript-eslint` (`71%` of calls), `56,986` (`67.1%`) are `string_bracket_member` (`obj['method']` in obfuscated/minified test fixtures), `13,555` `unresolved_bare_call`, `8,145` `unresolved_member_call`, `5,033` `builtin_or_test_api`, `133` `chained_member_call`, and `1,084` (`1.3%`) true `dynamic_or_computed` (caller fan-in median `1.0`, p95 `5`, max `409`).

### 6. Track B: Repeated-Run Hash-Verification On vs. Off Study (`n=5`, 95% CI)
Using [run_track_b.py](benchmarks/track_b/run_track_b.py) ([track_b_summary.json](benchmarks/track_b/raw/track_b_summary.json)), we ran `5` paired trials (`10` runs) on a 4-file billing repo where Session 1 notes (`8%` tax) drifted to `12%` tax:
- **`hash_on` (`stale` + `check` surfaced):** `1.00` resolve rate, `29,162 ± 3,521` CLI tokens, `102,514 ± 21,357` cache-inclusive tokens, `42.7 ± 6.5 s`.
- **`hash_off` (stale notes falsely marked `fresh`):** `1.00` resolve rate, `32,702 ± 4,299` CLI tokens, `119,529 ± 20,108` cache-inclusive tokens, `48.0 ± 6.1 s`.
- **Interpretation:** Both conditions achieved `100%` resolve rate because the agent's `pytest` loop self-corrected against the source code, so this experiment does **not** show error prevention. `hash_on` used fewer CLI tokens in `5/5` pairs (`-3,540` CLI tokens / `-10.8%`, `-5.3 s`), but `t = -1.98` (`df = 4`, `p ≈ 0.12`, 95% CI spans zero; sign-test `p = 0.0625`) is **not statistically significant** at `n=5`.

## Related Work & Positioning

- **Repo-map & graph retrieval (Aider repo map, RepoGraph, CodeRAG, `cgraphy` 0.1.2):** Aider and `cgraphy` (an MIT-licensed Tree-sitter + PageRank MCP code-graph tool used as our Phase 0/4 baseline) use PageRank over AST/call graphs for structural context. Agent Buddy differentiates by tying **mutable, hash-verified session notes and decisions** to symbols and propagating `"check"` flags to direct callers upon code drift, and auto-bypassing the graph on small cold-start repositories (`<200` files).
- **Agent scaffolds (SWE-agent, Agentless):** Focus on single-session localization and editing loops rather than persistent cross-session symbol memory with explicit staleness invalidation.
- **Agent memory (MemGPT, Reflexion, Voyager):** Store episodic or skill memories in text/vector stores without binding memory freshness to source-code content hashes and call-graph callers.

## Threats to Validity & Reproduction

- **Model & CLI identity:** All agent runs used `agy` CLI 1.1.13 (`agy models` timed out in Phase 0 so the exact backend model string was not exposed by CLI; the interactive IDE session used Gemini 4 Hydrogen (Medium)).
- **Sample size & ceiling effect:** Phase 0/4/7 agent runs use `n=1` per task-condition and hit `100%` focused test pass rate; Track B uses `n=5` on a 4-file repo (`p ≈ 0.12`, `100%` resolve rate). Multi-run (`n >= 5`) evaluations across multiple models/agents on harder benchmarks (e.g., SWE-bench Lite) and non-locally-verifiable invariants are needed before making statistical or error-prevention claims.
- **Go plugin scope:** [go_plugin.py](agent_buddy/plugins/go_plugin.py) is unit-tested in [PHASE_EIGHT.md](PHASE_EIGHT.md) and has not yet been evaluated on an external Go repository.
- **Benchmark contamination:** `pallets/flask` and `typescript-eslint` are public repositories present in model pretraining data.
- **Scheduler evidence:** Phase 9 reports a deterministic `dry-run` sanity check (`0.964s` → `0.688s`), not live multi-LLM worker runs.
- **One-command reproduction (from a clean clone):** `./benchmarks/fetch_repos.sh && ./reproduce.sh` (or `./reproduce.sh` alone for self-contained tests and ablations)
- **License:** [MIT](LICENSE)

## Notebook, CI & Phase Logs

- **Interactive Walkthrough Notebook:** [notebooks/Agent_Buddy_Overview.ipynb](notebooks/Agent_Buddy_Overview.ipynb)
- **CI Workflow:** [.github/workflows/ci.yml](.github/workflows/ci.yml) (`pytest -v` on Python `3.11`, `3.12`, `3.13`, `3.14`)
- **Phase Logs:** [TODO.md](TODO.md) | [PHASE_ZERO.md](PHASE_ZERO.md) | [PHASE_ONE.md](PHASE_ONE.md) | [PHASE_TWO.md](PHASE_TWO.md) | [PHASE_THREE.md](PHASE_THREE.md) | [PHASE_FOUR.md](PHASE_FOUR.md) | [PHASE_FIVE.md](PHASE_FIVE.md) | [PHASE_SIX.md](PHASE_SIX.md) | [PHASE_SEVEN.md](PHASE_SEVEN.md) | [PHASE_EIGHT.md](PHASE_EIGHT.md) | [PHASE_NINE.md](PHASE_NINE.md)
