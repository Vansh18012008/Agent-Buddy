# Phase 6: Package and Share

## Status

Complete.

## Deliverables

- **Configuration ([agent_buddy/config.py](agent_buddy/config.py)):** `.agent-buddy.toml` / `.agent-buddy.json` support for `exclude_dirs`, `db_path`, `context_budget`, and `max_workers`, wired into `cli.py` and `mcp_server.py`.
- **Documentation ([README.md](README.md)):** Installation, configuration, CLI indexing, note freshness, MCP setup, known static-analysis limits, and reproducible evaluation results/limitations.
- **Self-testing & Regression Suite:**
  - `PYTHONPATH=. .venv/bin/python -m pytest -v` — **16 passed in 2.48s** (including `tests/test_config.py`).
  - Self-indexed `Agent_Agent` (`24` files, `1,765` edges) and verified `context("AsyncTaskScheduler run_all", budget=800)` ranks `AsyncTaskScheduler.run_all` first.
  - Verified on both `pallets/flask` and `typescript-eslint` in Phases 1 and 4.
- **Decision on additional plugins / viewer:** Deferred until resumed-session memory evaluation shows a clear contribution beyond cold-start baselines.
