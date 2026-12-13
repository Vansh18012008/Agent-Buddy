# Agent Buddy (Agent Code Graph)

A language-independent code graph, hash-verified session memory, and graph-aware task scheduler for coding agents. It builds a typed property graph in SQLite using Tree-sitter plugins (Python and JavaScript/TypeScript), attaches hash-verified notes and decisions to symbols and files, and exposes budget-limited task context over MCP.

## Installation

Requires Python 3.11+:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install tree-sitter tree-sitter-python tree-sitter-javascript tree-sitter-typescript "mcp>=1.2,<2.0" pytest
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

## CLI & Indexing

```bash
# Full or incremental index
.venv/bin/python -m agent_buddy.cli index /path/to/repo --full
.venv/bin/python -m agent_buddy.cli index /path/to/repo

# Inspect graph stats, files, or symbols
.venv/bin/python -m agent_buddy.cli stats /path/to/repo/.agent-buddy/graph.sqlite
.venv/bin/python -m agent_buddy.cli inspect /path/to/repo/.agent-buddy/graph.sqlite --symbol my_func

# Retrieve budget-limited task context without MCP
.venv/bin/python -m agent_buddy.cli context /path/to/repo "Fix my_func edge case" --budget 4000
```

## Note Freshness & Decisions

Notes and architectural Decisions are stored with the target `File` or `Symbol` content hash and optional `agent_name`/`session_id` provenance:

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

## MCP Server Setup

Run the stdio MCP server (`context`, `save_note`, `save_decision`, `refresh_note`, `supersede_note`, `reindex`):

```bash
agy mcp add agent-buddy /path/to/.venv/bin/python -m agent_buddy.cli serve /path/to/repo
```

## Known Static-Analysis Limits

- **Dynamic calls:** `getattr(...)()`, computed member calls (`handlers[key]()`), and `eval` are recorded as `calls` edges with `confidence="unknown"` and `target_raw` preserved rather than inventing edges.
- **External / unresolvable imports:** Third-party packages and unresolvable paths are recorded as `imports` with `confidence="unknown"`.
- **Syntax errors:** Files with parse errors set `has_syntax_errors=True` on the `File` node while still emitting recoverable symbols.
- **Test links:** `tests` edges carry `exact` (direct static call) or `heuristic` (global name match) confidence.

## Evaluation Results & Limitations

30 matched runs across 10 frozen regression-test tasks (`F1`–`F5` on `pallets/flask`, `T1`–`T5` on `typescript-eslint`) using `agy` CLI 1.1.13 (`n=1` per task-condition; full details in [PHASE_ZERO.md](PHASE_ZERO.md) and [PHASE_FOUR.md](PHASE_FOUR.md)):

| Language | Condition | CLI `total_tokens` | Cache-inclusive | Duration | Focused tests |
| --- | --- | ---: | ---: | ---: | --- |
| Python (Flask) | Plain | 299,269 | 1,530,777 | 322.8s | 5/5 passed |
| Python (Flask) | cgraphy | 276,646 | 1,499,490 | 313.9s | 5/5 passed |
| Python (Flask) | **agent_buddy** | 336,384 | 2,058,666 | 401.3s | 5/5 passed |
| TypeScript (`typescript-eslint`) | Plain | 658,179 | 8,117,381 | 1,255.9s | 5/5 passed |
| TypeScript (`typescript-eslint`) | cgraphy | 757,632 | 11,018,521 | 1,071.4s | 5/5 passed |
| TypeScript (`typescript-eslint`) | **agent_buddy** | 773,399 | 9,473,836 | 1,621.1s | 5/5 passed |

- **Takeaway:** On cold-start single-session tasks (empty notes DB), `agent_buddy` does not beat `plain` exploration overall and incurs net overhead on small repositories like Flask (83 files). On `typescript-eslint` (2,882 files), `agent_buddy` used 14.0% fewer cache-inclusive tokens than `cgraphy` and indexed 4.5x faster (`14.0s` vs. `62.8s`).

## Phase Logs

- [TODO.md](TODO.md) | [PHASE_ZERO.md](PHASE_ZERO.md) | [PHASE_ONE.md](PHASE_ONE.md) | [PHASE_TWO.md](PHASE_TWO.md) | [PHASE_THREE.md](PHASE_THREE.md) | [PHASE_FOUR.md](PHASE_FOUR.md) | [PHASE_FIVE.md](PHASE_FIVE.md) | [PHASE_SIX.md](PHASE_SIX.md)
