# Agent Buddy

> **Stop `CLAUDE.md` and `AGENTS.md` from silently rotting.** AST-hash-verified doc & symbol memory with call-graph staleness propagation for Git hooks, CI, and MCP.

[![CI](https://github.com/Vansh18012008/Agent-Buddy/actions/workflows/ci.yml/badge.svg)](https://github.com/Vansh18012008/Agent-Buddy/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Agent Buddy binds sections of `CLAUDE.md`, `AGENTS.md`, and `docs/**/*.md` to Tree-sitter code symbols (`sym:...`) or files (`file:...`) via invisible HTML comments, commits a lightweight `.agent-buddy-lock.json` lockfile to Git, and flags **stale docs**, **moved/deleted symbols**, and **direct callers (`check` warnings)** when implementation drifts—without committing a SQLite database or calling an LLM.

![Agent Buddy terminal demo](docs/demo.gif)

---

## 30-Second Quickstart

```bash
pip install -e .

# 1. Scan CLAUDE.md / AGENTS.md for backticked symbols and suggest (or auto-insert) anchors
agent-buddy doc-suggest .
agent-buddy doc-suggest . --apply

# 2. Index the repo and write/update .agent-buddy-lock.json (commit this file)
agent-buddy doc-sync .

# 3. Verify doc freshness (locally, in pre-push hook, or against a PR base branch)
agent-buddy check-docs .
agent-buddy check-docs . --base origin/main --format github --strict
agent-buddy check-docs . --implicit   # Zero-comment mode using backticked symbol names

# 4. Auto-repair moved symbol anchors and find undocumented high-fan-in blind spots
agent-buddy doc-fix .
agent-buddy doc-coverage .

# Optional: install .git/hooks/pre-push
agent-buddy install-hook .
```

### Anchor Syntax in Markdown

```markdown
<!-- agent-buddy: sym:src/auth.py:verify_token -->
`verify_token` rejects expired JWTs with `AuthError` and never hits the DB.

<!-- agent-buddy: sym:src/a.py:foo, sym:src/b.py:bar -->
Multiple symbols or file globs (`file:src/*.py`) can be anchored per block.

<!-- agent-buddy: sym:src/auth.py:verify_token?mode=signature -->
Signature-only mode hashes only the function/class signature header, ignoring body-only refactors.
```

### 5-Line GitHub Actions PR Check

```yaml
name: Doc Freshness
on: [pull_request]
jobs:
  check-docs:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: Vansh18012008/Agent-Buddy@main
        with:
          base: origin/${{ github.base_ref }}
```

---

## Why We Pivoted From Cold-Start Graph RAG

We originally built Agent Buddy as an MCP code-graph RAG server to cut agent token usage. Our own controlled benchmarks across `pallets/flask` (`83` files) and `typescript-eslint` (`2,882` files) showed that **cold-start graph RAG does not beat plain `grep`/`read_file`** (and in fact added `+12.4%` to `+17.5%` CLI token overhead).

However, the underlying **AST-normalized hashing + incremental call-graph engine** proved strong:
- **AST-hash stability:** Ignores comments, whitespace, and Python docstrings (`100%` TP / `0%` FP on cosmetic vs. semantic mutations).
- **Incremental = Full equivalence:** Verified identical structural edges across `35` randomized edit steps and `100/100` real `pallets/flask` commits (`0` failures).
- **Call-graph accuracy:** `91.1%` internal caller-callee recall (`163/179`) on `src/flask/` (`100%` on cross-file imports and inherited `self.` MRO calls), and `80.0%` per-commit macro precision (`95%` CI `[61.7%, 95.0%]`) on blind-labelled `check` flags across `20` Flask commits.
- **Fast incremental updates:** `14.248s` full index and `434.94ms` median (`489.16ms` p95) for 1-file body edits on `2,882`-file `typescript-eslint`.

That engine directly solves a sharper, zero-LLM problem: **keeping `CLAUDE.md`, `AGENTS.md`, ADRs, and persistent agent notes synchronized with changing code in CI and local Git hooks.**

---

## Architecture

```text
agent_buddy/
  docs_guard.py          # Anchor parser, .agent-buddy-lock.json sync, --base diff, check_docs & doc_suggest
  indexer.py             # Tree-sitter incremental indexer, MRO & cross-file call resolution
  store.py               # SQLite graph store (schema_version=4, WAL, FTS5 CamelCase split, read_only mode)
  notes.py               # Persistent Note & Decision freshness + caller `check` propagation
  retrieval.py           # Indexed NOCASE + FTS5 + 2-hop PPR context packer & impact()
  mcp_server.py          # Companion stdio MCP server (check_docs, context, impact, tests_for, notes)
  cli.py                 # CLI entrypoint (`doc-sync`, `check-docs`, `doc-suggest`, `doc-fix`, `doc-coverage`, `install-hook`, etc.)
  config.py              # `.agent-buddy.toml` / `.agent-buddy.json` loader
  plugins/
    python_plugin.py     # Python AST hashing (incl. decorators, MRO bases, import aliases)
    jsts_plugin.py       # JS/TS AST hashing (ESM, CommonJS require, heritage, callbacks)
    go_plugin.py         # Go AST hashing (structs, generic receivers, chained calls, package scope)
    rust_plugin.py       # Rust AST hashing (structs, enums, traits, impls, #[test], use)
    java_plugin.py       # Java AST hashing (classes, interfaces, enums, @Test, imports)
    cpp_plugin.py        # C/C++ AST hashing (structs, classes, functions, #include, calls)
  scheduler.py           # [Experimental] Lease-based async worktree scheduler
  viewer.py              # [Experimental] Local HTTP graph viewer
extensions/vscode/       # VS Code / Cursor extension highlighting stale/check anchors in Markdown
```

### Configuration (`.agent-buddy.toml`)

```toml
[agent_buddy]
doc_files = ["CLAUDE.md", "AGENTS.md", "docs/**/*.md"]
lock_file = ".agent-buddy-lock.json"
fail_on_check = false
exclude_dirs = ["dist", "build", "node_modules"]
min_files_for_graph = 200
```

---

## Companion MCP Server & Symbol Memory

The local SQLite store (`GraphStore`) and stdio MCP server (`agent-buddy serve <repo>`) remain available as an optional companion for coding agents:

```bash
# Register stdio MCP server with Antigravity CLI
agy mcp add agent-buddy /path/to/.venv/bin/python -m agent_buddy.cli serve /path/to/repo

# CLI symbol notes & decisions (line-shift-stable IDs)
agent-buddy note-save db.sqlite "sym:app.py:foo" "Validates input" --agent agy
agent-buddy note-list db.sqlite
agent-buddy note-refresh db.sqlite note:abc123
agent-buddy note-supersede db.sqlite note:abc123 "Updated invariant"
agent-buddy decision-save db.sqlite "sym:app.py:foo" "Keep pure" "No I/O"
```

MCP tools exposed: `context` (automatically surfaces `doc_warnings` for stale/check anchors), `check_docs`, `save_note`, `save_decision`, `list_notes`, `list_decisions`, `delete_note`, `refresh_note`, `supersede_note`, `find_symbol`, `impact`, `tests_for`, and `reindex`.

---

## Empirical Benchmarks & Ablations

### 1. Scale, Incremental & Retrieval Latency (3-Repeat Medians, [benchmarks/scale_metrics.py](benchmarks/scale_metrics.py))

| Repository | Files | Symbols | Tests | Edges | Full Index | No-op | Body-only 1-file (`p50`/`p95`/`max`, `n=30`) | Structural 1-file (worst-case) | Retrieval | DB Size |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `Agent_Agent` | 39 | 202 | 32 | 3,376 | 0.199s | 3.15ms | 13.71ms / 22.53ms / 23.82ms | 48.89ms (`close`, 60 sites) | 17.23ms | 1.92 MB |
| `pallets/flask` | 83 | 1,225 | 397 | 6,229 | 0.357s | 5.39ms | 21.14ms / 30.96ms / 36.50ms | 101.44ms (`get`, 369 sites) | 42.72ms | 3.72 MB |
| `typescript-eslint` | 2,882 | 29,557 | 1,000 | 156,595 | 14.248s | 165.25ms | 434.94ms / 489.16ms / 490.36ms | 7,294.90ms (`__privateSet`, 1,727 sites) | 410.59ms | 171.91 MB |

### 2. Staleness, Call-Graph Recall, Check-Flag Precision & Retrieval Quality (Zero-LLM)
- **Controlled Staleness & AST-Hash Study ([eval_staleness_ablation.py](benchmarks/eval_staleness_ablation.py)):** Across 4 semantic and 4 cosmetic mutations, raw-byte hashing triggers `100%` false-positive staleness on whitespace/comment edits, while AST-normalized hashing achieves **`100%` TP / `0%` FP** and flags direct callers `check`.
- **100-Commit Flask Replay & Blind `check`-Flag Precision ([eval_flask_replay.py](benchmarks/eval_flask_replay.py), [score_balanced_labels.py](benchmarks/score_balanced_labels.py)):** Replaying `100` real `pallets/flask` commits verified **`100/100`** incremental-vs-full edge equivalence (`0` failures) and emitted `167` `check` events across `20` commits. Blind hand-labelling of a cluster-balanced sample (`<= 3` per commit, `n=53`) yielded **`80.0%` per-commit macro precision** (`95%` cluster-bootstrap CI `[61.7%, 95.0%]`; pooled `77.4%`, `41/53`).
- **Internal Call-Graph Recall ([eval_call_recall.py](benchmarks/eval_call_recall.py)):** Against `179` Python `ast`+MRO ground-truth pairs in `src/flask/`, Agent Buddy achieves **`91.1%` overall recall (`163/179`)**: `100.0%` cross-file imports (`31/31`), `100.0%` inherited `self.` calls (`19/19`), `90.3%` same-class `self.` calls (`84/93`), and `80.0%` same-file bare calls (`28/35`).
- **Gold-file `Recall@budget` ([eval_retrieval_quality.py](benchmarks/eval_retrieval_quality.py)):** `1.000` recall (`0.900` MRR) on `pallets/flask` across `1k–8k` budgets; `0.200` recall on `typescript-eslint`.
- **Real-Repo Silent Doc Drift Replay ([eval_real_doc_drift.py](benchmarks/eval_real_doc_drift.py), [real_doc_drift_results.json](benchmarks/real_doc_drift_results.json)):** Replaying `check-docs --implicit` over subsequent code-only commits in 4 public GitHub repos that commit `AGENTS.md`/`CLAUDE.md` (`marcobambini/gravity`, `hyperb1iss/uchroma`, `jwwelbor/AgentMap`, `purton-tech/rust-on-nails`) found silent drift without doc updates in **3 of 4 repos**: `AgentMap` (`3/50` commits, `60` stale + `21` check out of `120` anchors at HEAD), `uchroma` (`1/3` commits, `6` caller `check` warnings out of `109` anchors), `gravity` (`1/7` commits, `1/3` stale), and `rust-on-nails` (`0/50` commits on `1` matched anchor).

### 3. Why Cold-Start Graph RAG Was Not Enough (Phases 0, 4, 7 & Track B)
- **Cold-start agent runs (Phases 0 & 4, `n=1`):** On 10 tasks across `Flask` and `typescript-eslint`, cold `agent_buddy` used `+12.4%` (`336k` vs `299k` CLI tokens) and `+17.5%` (`773k` vs `658k`) more tokens than `Plain` exploration (`5/5` passed in all conditions).
- **Resumed memory & Track B (`n=5`):** On a 4-file billing repo (`n=5` paired runs), `hash_on` used `-10.8%` fewer CLI tokens (`29,162 ± 3,521` vs. `32,702 ± 4,299`), but `t = -1.98` (`df = 4`, `p ≈ 0.12`, CI spans zero) is not statistically significant and both conditions achieved `100%` resolve rate.

---

## Experimental / Extras

The following modules are included and unit-tested, but are **not** the primary product focus:
- **Lease-based Worktree Scheduler ([scheduler.py](agent_buddy/scheduler.py)):** Coordinates concurrent agent runs in isolated Git worktrees with conflict/lease rules and out-of-scope replanning (verified via unit tests and a `0.25s` simulated dry-run in [PHASE_NINE.md](PHASE_NINE.md), not live multi-LLM runs).
- **Local Graph Viewer ([viewer.py](agent_buddy/viewer.py)):** Lightweight `ThreadingHTTPServer` UI (`agent-buddy view <db>`) for inspecting nodes, notes, and decisions.

---

## Threats to Validity & Reproduction

- **Model & CLI identity:** Agent runs used `agy` CLI 1.1.13; exact backend model strings were not exposed by CLI.
- **Go plugin scope:** [go_plugin.py](agent_buddy/plugins/go_plugin.py) is unit-tested in [PHASE_EIGHT.md](PHASE_EIGHT.md) and [test_audit_regressions.py](tests/test_audit_regressions.py), not yet benchmarked on an external Go repository.
- **One-command reproduction:** `./benchmarks/fetch_repos.sh && ./reproduce.sh` (or `PYTHONPATH=. pytest -v` for self-contained tests).
- **License:** [MIT](LICENSE)

## CI, Notebook & Phase Logs

- **Dogfooded Architecture Doc:** [AGENTS.md](AGENTS.md) + [.agent-buddy-lock.json](.agent-buddy-lock.json) (checked on every CI run via `check-docs`)
- **CI Workflow:** [.github/workflows/ci.yml](.github/workflows/ci.yml) (Python `3.11`–`3.14`)
- **Interactive Notebook:** [notebooks/Agent_Buddy_Overview.ipynb](notebooks/Agent_Buddy_Overview.ipynb)
- **Phase Logs:** [TODO.md](TODO.md) | [PHASE_ZERO.md](PHASE_ZERO.md) | [PHASE_ONE.md](PHASE_ONE.md) | [PHASE_TWO.md](PHASE_TWO.md) | [PHASE_THREE.md](PHASE_THREE.md) | [PHASE_FOUR.md](PHASE_FOUR.md) | [PHASE_FIVE.md](PHASE_FIVE.md) | [PHASE_SIX.md](PHASE_SIX.md) | [PHASE_SEVEN.md](PHASE_SEVEN.md) | [PHASE_EIGHT.md](PHASE_EIGHT.md) | [PHASE_NINE.md](PHASE_NINE.md)
