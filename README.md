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
| `Agent_Agent` | 36 | 186 | 26 | 2,822 | 0.153s | 235.3 files/s | 5.29ms | 13.07ms | 1.50 MB |
| `pallets/flask` | 83 | 1,225 | 397 | 6,233 | 0.291s | 285.2 files/s | 12.43ms | 32.18ms | 3.27 MB |
| `typescript-eslint` | 2,882 | 29,557 | 1,000 | 156,595 | 12.816s | 224.9 files/s | 442.77ms | 377.25ms | 143.79 MB |

### 5. Retrieval Quality (`Recall@budget`) & Staleness Ablations (Zero-LLM)
- **Gold-file `Recall@budget` ([eval_retrieval_quality.py](benchmarks/eval_retrieval_quality.py), [retrieval_quality.json](benchmarks/retrieval_quality.json)):** On `pallets/flask`, 2-hop PPR achieves `1.000` recall (`0.900` MRR) across `1k/2k/4k/8k` budgets vs. `0.900` (`0.800` MRR) for keyword-only matching. On `typescript-eslint` (2,882 files), cold-start keyword/PPR recall is `0.10–0.20` when natural-language task prompts do not match internal symbol names—motivating symbol-tied session notes.
- **Controlled Staleness & False-Positive Study ([eval_staleness_ablation.py](benchmarks/eval_staleness_ablation.py), [staleness_ablation.json](benchmarks/staleness_ablation.json)):** Across 4 semantic and 4 cosmetic mutations, raw-byte hashing catches `100%` of semantic changes but triggers `100%` false-positive staleness on whitespace/comment edits, whereas whitespace/comment-normalized hashing achieves `100%` true-positive and `0%` false-positive staleness. Direct callers are accurately flagged `check` while unrelated siblings remain `fresh`.

### 6. Track B: Repeated-Run Hash-Verification On vs. Off Study (`n=5`, 95% CI)
Using [run_track_b.py](benchmarks/track_b/run_track_b.py) ([track_b_summary.json](benchmarks/track_b/raw/track_b_summary.json)), we ran `5` paired trials (`10` runs) where Session 1 notes (`8%` tax) drifted to `12%` tax:
- **`hash_on` (`stale` + `check` surfaced):** `1.00` resolve rate, `29,162 ± 3,521` CLI tokens, `102,514 ± 21,357` cache-inclusive tokens, `42.7 ± 6.5 s`.
- **`hash_off` (stale notes falsely marked `fresh`):** `1.00` resolve rate, `32,702 ± 4,299` CLI tokens, `119,529 ± 20,108` cache-inclusive tokens, `48.0 ± 6.1 s`.
- **Paired comparison (`hash_on - hash_off`):** `hash_on` used fewer CLI tokens in **5/5** trials (`-3,540` CLI tokens / `-10.8%`, `-17,015` cache-inclusive / `-14.2%`, `-5.3 s`, paired `t = -1.98`, `df = 4`).

## Related Work & Positioning

- **Repo-map & graph retrieval (Aider repo map, RepoGraph, CodeRAG, `cgraphy` 0.1.2):** Aider and `cgraphy` (an MIT-licensed Tree-sitter + PageRank MCP code-graph tool used as our Phase 0/4 baseline) use PageRank over AST/call graphs for structural context. Agent Buddy differentiates by tying **mutable, hash-verified session notes and decisions** to symbols and propagating `"check"` flags to direct callers upon code drift, and auto-bypassing the graph on small cold-start repositories (`<200` files).
- **Agent scaffolds (SWE-agent, Agentless):** Focus on single-session localization and editing loops rather than persistent cross-session symbol memory with explicit staleness invalidation.
- **Agent memory (MemGPT, Reflexion, Voyager):** Store episodic or skill memories in text/vector stores without binding memory freshness to source-code content hashes and call-graph callers.

## Threats to Validity & Reproduction

- **Sample size & ceiling effect:** Initial Phase 0/4/7 agent runs use `n=1` per task-condition on `agy` CLI 1.1.13, and all 10 regression tasks hit 100% focused test pass rate (ceiling effect). Multi-run (`n >= 5`) evaluations across multiple models/agents and harder benchmarks (e.g., SWE-bench Lite) are needed for statistical claims.
- **Benchmark contamination:** `pallets/flask` and `typescript-eslint` are public repositories present in model pretraining data.
- **Scheduler evidence:** Phase 9 currently reports a deterministic `dry-run` sanity check (`0.98s` vs. `0.723s`), not live multi-LLM worker runs.
- **One-command reproduction (tests + zero-LLM ablations):** `./reproduce.sh`
- **License:** [MIT](LICENSE)

## Notebook, CI & Phase Logs

- **Interactive Walkthrough Notebook:** [notebooks/Agent_Buddy_Overview.ipynb](notebooks/Agent_Buddy_Overview.ipynb)
- **CI Workflow:** [.github/workflows/ci.yml](.github/workflows/ci.yml) (`pytest -v` on push/PR to `main`)
- **Phase Logs:** [TODO.md](TODO.md) | [PHASE_ZERO.md](PHASE_ZERO.md) | [PHASE_ONE.md](PHASE_ONE.md) | [PHASE_TWO.md](PHASE_TWO.md) | [PHASE_THREE.md](PHASE_THREE.md) | [PHASE_FOUR.md](PHASE_FOUR.md) | [PHASE_FIVE.md](PHASE_FIVE.md) | [PHASE_SIX.md](PHASE_SIX.md) | [PHASE_SEVEN.md](PHASE_SEVEN.md) | [PHASE_NINE.md](PHASE_NINE.md)
