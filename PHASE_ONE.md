# Phase 1: Multi-Language Code Map

## Status

Complete. Both Python and JS/TS Tree-sitter plugins, the SQLite graph store, incremental re-indexing, and the CLI are implemented, tested, and verified on both `pallets/flask` and `typescript-eslint`.

## Goal & Exit Check

Build a command-line indexer with a language-plugin interface and Tree-sitter parsing for Python and JavaScript/TypeScript, storing a typed property graph in SQLite with incremental re-indexing.

**Exit check:** both plugins produce a repeatable, inspectable graph through the shared model, and tests cover their known static-analysis limits.

## Architecture

Keep language-specific Tree-sitter extraction completely separate from the shared graph model and SQLite store:

```text
agent_buddy/
  __init__.py
  models.py              # Shared File, Symbol, Test, Edge, ParseResult types
  store.py               # SQLite typed graph store (schema_version, repo_id, incremental ops)
  indexer.py             # Directory walker, exclusions, full + incremental indexing, linking
  cli.py                 # CLI: index, stats, inspect
  plugins/
    __init__.py
    base.py              # LanguagePlugin interface
    python_plugin.py     # Tree-sitter Python extractor
    jsts_plugin.py       # Tree-sitter JS/JSX/TS/TSX extractor
tests/
  test_python_plugin.py
  test_jsts_plugin.py
  test_indexer_incremental.py
```

## Shared Data Model

- **Metadata:** `schema_version` (integer, starting at `1`), `repo_id` (deterministic hash or configured name + root path), `indexed_at`.
- **Nodes** (typed `kind` in `nodes` table):
  - `File`: `id` (`file:<rel_path>`), `path`, `language`, `content_hash` (SHA-256), `has_syntax_errors`.
  - `Symbol`: `id` (`sym:<rel_path>:<qualified_name>` with `#N` disambiguator for duplicates), `qualified_name`, `name`, `kind` (`module`, `class`, `function`, `method`, `interface`, `type`), `signature`, `file_path`, `start_line`, `end_line`, `content_hash`.
  - `Test`: `id` (`test:<rel_path>:<qualified_name>` with `#N` disambiguator), `name`, `qualified_name`, `file_path`, `start_line`, `end_line`, `last_result` (`unknown` in Phase 1).
- **Edges** (typed `kind` in `edges` table, with `confidence` (`exact`, `heuristic`, `unknown`) and `target_raw` for unresolved/dynamic targets):
  - `contains`: `File -> Symbol/Test` and `Symbol (class/function) -> Symbol (method/nested function)`
  - `imports`: `File -> File` (or `unknown` target when external/unresolved)
  - `calls`: `Symbol/Test -> Symbol` (with `confidence="unknown"` and `target_raw` recorded when dynamic or unresolved)
  - `tests`: `Test -> Symbol` (associated via static call or explicit heuristic/naming match, with `confidence` recorded rather than inventing certain links)

## Exclusion & Incremental Rules

- **Default exclusions:** `.git`, `.hg`, `.svn`, `.venv`, `venv`, `env`, `node_modules`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `dist`, `build`, `coverage`, `.next`, `.turbo`, `.agent-buddy`.
- **Full index:** Walk non-excluded files matching registered plugin extensions, parse, resolve cross-file edges, and write to SQLite.
- **Incremental re-index:** Compare file `content_hash` against stored `files` table:
  - Unchanged files: skip re-parsing.
  - Changed files: delete prior nodes/outgoing edges for that `file_path`, re-parse, and re-insert.
  - Deleted files: remove `files` row, owned `nodes`, and incident `edges`.

## Known Static-Analysis Limits (Documented & Tested)

- Dynamic calls (`getattr(...)()`, `obj[key]()`, computed member calls, higher-order callbacks) cannot be statically resolved and are recorded as `calls` edges with `confidence="unknown"` and `target_raw` preserved.
- Cross-file `imports` to third-party packages or unresolvable relative paths are recorded with `confidence="unknown"` rather than inventing target `File` nodes.
- Files with syntax errors still emit partial Tree-sitter symbols where recoverable and set `has_syntax_errors=True` on the `File` node.
- Test-to-symbol `tests` links use direct static calls (`exact`) or test-name/import heuristics (`heuristic`) and never claim `exact` certainty without a static call.

## Verification Log

- **Unit & integration tests:** `PYTHONPATH=. .venv/bin/python -m pytest -v` — **7 passed in 0.07s** (`tests/test_python_plugin.py`, `tests/test_jsts_plugin.py`, `tests/test_indexer_incremental.py`), covering nested functions, methods, imports, static vs. dynamic calls, syntax errors, test-node extraction, exclusions, and changed/deleted file incremental re-indexing.
- **Flask (`49943b5a`):** Indexed `83` files (`0` syntax errors), `1,225` symbols, `397` tests, `6,233` edges (`599` exact calls, `475` heuristic calls, `2,408` unknown calls, `1,622` contains, `299` exact imports, `349` unknown imports, `229` exact tests, `252` heuristic tests). Inspected `Flask.url_for` (`src/flask/app.py:1145-1265`) and `url_for` (`src/flask/helpers.py:200-251`) against source.
- **typescript-eslint (`9d219b51`):** Indexed `2,882` files (`274` with intentional fixture syntax errors flagged), `29,557` symbols, `1,000` tests, `156,595` edges (`30,706` exact calls, `3,958` heuristic calls, `84,789` unknown calls, `30,557` contains, `3,129` exact imports, `2,215` unknown imports, `535` exact tests, `706` heuristic tests) in ~14s. Inspected `ScopeManager` (`packages/scope-manager/src/ScopeManager.ts:38-282`) including nested functions `ScopeManager.variables.recurse` (`89-92`) and `ScopeManager.acquire.predicate` (`115-123`).
