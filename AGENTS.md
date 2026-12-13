# Agent Buddy Architecture & Invariants

This file is verified on every CI run by `agent-buddy check-docs . --format github` against `.agent-buddy-lock.json`.

## Storage & Schema (`GraphStore`)
<!-- agent-buddy: sym:agent_buddy/store.py:GraphStore -->
- `GraphStore` manages SQLite persistence (`SCHEMA_VERSION = 4`), WAL mode, `idx_nodes_name_nocase`, and `nodes_fts` with CamelCase/snake_case token expansion (`_fts_field`).
- Read-only CLI/viewer commands (`stats`, `inspect`, `view`) must open `GraphStore(..., read_only=True)` so mistyped paths never create blank `.sqlite` files.

## Indexing & Call Resolution (`CodeIndexer`)
<!-- agent-buddy: sym:agent_buddy/indexer.py:CodeIndexer -->
- `CodeIndexer` uses Tree-sitter plugins (`PythonPlugin`, `JavaScriptTypeScriptPlugin`, `GoPlugin`, `RustPlugin`, `JavaPlugin`, `CppPlugin`) with AST-normalized token hashing (ignoring comments, formatting whitespace, and Python docstrings) and line-shift-stable symbol IDs (`sym:<path>:<qname>`).
- Incremental indexing must produce identical structural edges (`contains`, `imports`, `calls`, `tests`) to a full rebuild, verified across randomized edits and 100 real `pallets/flask` commits.

## Memory & Freshness (`NoteManager`)
<!-- agent-buddy: sym:agent_buddy/notes.py:NoteManager -->
- `NoteManager` keeps `notes`, `decisions`, `nodes`, and `edges` synchronized on `save_note`, `refresh_note`, `supersede_note`, and `reconcile_freshness`.
- Move recovery only re-attaches non-deleted notes onto newly added symbols, and direct callers of changed targets receive `check` flags.

## Retrieval & Doc Guard (`ContextRetriever`, `check_docs`)
<!-- agent-buddy: sym:agent_buddy/retrieval.py:ContextRetriever, sym:agent_buddy/docs_guard.py:check_docs -->
- `ContextRetriever` uses FTS5 + `idx_nodes_name_nocase` + 2-hop Personalized PageRank without scanning the full `nodes` table.
- `check_docs` verifies `<!-- agent-buddy: ... -->` anchors against `.agent-buddy-lock.json` and optional `--base <ref>` git diffs, flagging `stale`, `deleted_target`, and caller `check` warnings.
