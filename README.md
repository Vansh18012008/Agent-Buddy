# Agent Buddy (Agent Code Graph)

A language-independent memory and coordination layer for coding agents. It builds a navigable property graph of a repository in SQLite using Tree-sitter plugins, attaches hash-verified agent notes and decisions to symbols and files, and serves budget-limited task context over MCP.

## Core Ideas

1. **Symbol-tied session memory:** Save agent findings on the function or file they describe, hash the underlying source code, mark notes stale when that code changes, and flag direct callers for review.
2. **Task-oriented retrieval (`context(task, budget)`):** Seed from task text matched against symbol names and notes, rank the neighborhood with personalized PageRank, and return signatures and fresh notes before full source within a token budget.
3. **Graph-aware task scheduling (bonus):** Estimate read (`R`) and write (`W`) areas from the graph to serialize conflicting work and run independent tasks concurrently in isolated Git worktrees.

## Repository Layout

- [TODO.md](TODO.md) — Project plan, data model, risks/guardrails, and phased checklist.
- [PHASE_ZERO.md](PHASE_ZERO.md) — Benchmark preparation, pinned repositories, frozen tasks, and baseline telemetry.
- [benchmarks/phase0/run_baseline.py](benchmarks/phase0/run_baseline.py) — Reproducible baseline runner for `plain` vs. `cgraphy` conditions.
- `benchmarks/phase0/raw/` — Raw `stream-json` logs (`.jsonl`) and parsed run summaries (`.summary.json`).

## Baseline Summary

20 matched runs across 10 frozen regression-test tasks (`F1`–`F5` on `pallets/flask`, `T1`–`T5` on `typescript-eslint`) comparing plain exploration against `cgraphy` 0.1.2 using the `agy` CLI (20/20 focused test suites passed):

| Language | Condition | Runs | CLI `total_tokens` | `cache_read_tokens` | Cache-inclusive | Total duration |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Python (Flask) | Plain | 5 | 299,269 | 1,231,508 | 1,530,777 | 322.8s |
| Python (Flask) | cgraphy | 5 | 276,646 | 1,222,844 | 1,499,490 | 313.9s |
| TypeScript (`typescript-eslint`) | Plain | 5 | 658,179 | 7,459,202 | 8,117,381 | 1,255.9s |
| TypeScript (`typescript-eslint`) | cgraphy | 5 | 757,632 | 10,260,889 | 11,018,521 | 1,071.4s |

## Next Up

Build the multi-language Tree-sitter code indexer (Python and JavaScript/TypeScript plugins, SQLite schema, incremental re-indexing, and focused parser tests).
