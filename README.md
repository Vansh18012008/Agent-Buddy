# Agent Buddy (Agent Code Graph)

A language-independent code graph, hash-verified session memory, and graph-aware task scheduler for coding agents. It builds a typed property graph in SQLite using Tree-sitter plugins (**Python**, **JavaScript/TypeScript**, and **Go**), attaches hash-verified notes and decisions to symbols and files, serves budget-limited task context over MCP, visualizes the graph in a local web UI, and coordinates non-conflicting tasks in isolated Git worktrees.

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
echo "$PWD" > .venv/lib64/python3.14/site-packages/agent_buddy.pth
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
30 matched runs across 10 frozen regression-test tasks (`F1`–`F5` on `pallets/flask`, `T1`–`T5` on `typescript-eslint`) using `agy` CLI 1.1.13 (`n=1` per task-condition; full logs in [PHASE_ZERO.md](PHASE_ZERO.md) and [PHASE_FOUR.md](PHASE_FOUR.md)):

| Language | Condition | CLI `total_tokens` | Cache-inclusive | Duration | Focused tests |
| --- | --- | ---: | ---: | ---: | --- |
| Python (Flask) | Plain | 299,269 | 1,530,777 | 322.8s | 5/5 passed |
| Python (Flask) | cgraphy | 276,646 | 1,499,490 | 313.9s | 5/5 passed |
| Python (Flask) | **agent_buddy** | 336,384 | 2,058,666 | 401.3s | 5/5 passed |
| TypeScript (`typescript-eslint`) | Plain | 658,179 | 8,117,381 | 1,255.9s | 5/5 passed |
| TypeScript (`typescript-eslint`) | cgraphy | 757,632 | 11,018,521 | 1,071.4s | 5/5 passed |
| TypeScript (`typescript-eslint`) | **agent_buddy** | 773,399 | 9,473,836 | 1,621.1s | 5/5 passed |

### 2. Resumed-Memory Study on `typescript-eslint` (Phase 7)
Pre-populating Session 1 notes (`T1`, `T5`) in [PHASE_SEVEN.md](PHASE_SEVEN.md):
- **`T5` (`parse.test.ts`):** `resumed_agent_buddy` used `172,359` CLI total (`2,842,420` cache-inclusive, `TTFE=209.9s`) — **34.2% fewer cache-inclusive tokens than `plain`** (`4.32M`) and **14.5% fewer than cold `agent_buddy`** (`3.32M`), while cutting TTFE by `65.2s`.
- **`T1` (`ScopeManager`):** `resumed_agent_buddy` used `203,907` CLI total (`3,680,082` cache-inclusive, `TTFE=217.7s`), passing all focused tests.

### 3. Scheduling Dry-Run Benchmark (Phase 9)
3 independent tasks with `0.25s` simulated model wait in [PHASE_NINE.md](PHASE_NINE.md): `sequential` (`0.964s`, `0` conflicts) vs. `scheduled_w2` (`0.688s`, `0` conflicts).

### 4. Scale, Incremental & Retrieval Metrics ([benchmarks/scale_metrics.py](benchmarks/scale_metrics.py))
Measured on `Agent_Agent`, `pallets/flask`, and `typescript-eslint` (`budget=4000`, saved in [benchmarks/scale_metrics.json](benchmarks/scale_metrics.json)):

| Repository | Files | Symbols | Tests | Edges | Full index | Throughput | No-op incremental | Retrieval median | DB size |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `Agent_Agent` | 31 | 171 | 18 | 2,213 | 0.073s | 424.7 files/s | 2.27ms | 8.81ms | 1.19 MB |
| `pallets/flask` | 83 | 1,225 | 397 | 6,233 | 0.182s | 456.0 files/s | 6.88ms | 41.95ms | 3.27 MB |
| `typescript-eslint` | 2,882 | 29,557 | 1,000 | 156,595 | 7.833s | 367.9 files/s | 212.12ms | 2,064.81ms | 143.79 MB |

## Notebook, CI & Phase Logs

- **Interactive Walkthrough Notebook:** [notebooks/Agent_Buddy_Overview.ipynb](notebooks/Agent_Buddy_Overview.ipynb)
- **CI Workflow:** [.github/workflows/ci.yml](.github/workflows/ci.yml) (`pytest -v` on push/PR to `main`)
- **Phase Logs:** [TODO.md](TODO.md) | [PHASE_ZERO.md](PHASE_ZERO.md) | [PHASE_ONE.md](PHASE_ONE.md) | [PHASE_TWO.md](PHASE_TWO.md) | [PHASE_THREE.md](PHASE_THREE.md) | [PHASE_FOUR.md](PHASE_FOUR.md) | [PHASE_FIVE.md](PHASE_FIVE.md) | [PHASE_SIX.md](PHASE_SIX.md) | [PHASE_SEVEN.md](PHASE_SEVEN.md) | [PHASE_NINE.md](PHASE_NINE.md)
