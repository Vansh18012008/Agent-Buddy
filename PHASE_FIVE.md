# Phase 5: Graph-Aware Scheduling (Bonus)

## Status

Complete. Graph-aware `asyncio` scheduler, conflict rules, expiring lock leases, isolated Git worktree execution, pre-merge testing, out-of-scope edit detection, and sequential vs. scheduled tests are implemented and passing.

## Goal & Exit Check

Represent tasks with predicted read (`R`) and write (`W`) areas, dependencies, owner, and status; apply explicit conflict rules and expiring lock leases; run non-conflicting tasks in isolated Git worktrees via `asyncio` (defaulting to `max_workers=1` on personal Pro login, configurable for API-key usage); test before merging sequentially; and compare sequential vs. scheduled execution.

**Exit check:** scheduling improves elapsed time on suitable tasks without unacceptable conflict, quality, or token costs.

## Architecture (`agent_buddy/scheduler.py`)

- **Task representation (`ScheduledTask`):** `id`, `goal`, `read_areas` (`R`), `write_areas` (`W`), `depends_on`, `status` (`pending`, `running`, `completed`, `failed`, `needs_replan`), `owner`.
- **Conflict Rules (`has_conflict(a, b)`):**
  - `W/W` overlap (`a.W & b.W`): **conflict** (never run together).
  - `W/R` overlap (`(a.W & b.R) | (b.W & a.R)`): **conflict** (serialized when a write can affect the reader's assumptions/interface).
  - `R/R` overlap (`a.R & b.R`): **allowed**.
  - Disjoint areas: **allowed**.
- **Priority & Affinity:**
  - Prioritize ready tasks by longest downstream dependency chain (`critical_path_depth`).
  - Prefer assigning an idle worker/agent that already has fresh notes/history in the task's `read_areas | write_areas`.
- **Expiring Lock Leases & Out-of-Scope Guard:**
  - Acquire leases with `ttl_seconds`; expired leases are reclaimed and abandoned tasks return to `pending` (or `failed` if retries exhausted).
  - After a worker finishes in its isolated Git worktree, inspect `git status --short` / `git diff --name-only` against `task.write_areas`. If an edit falls outside `write_areas`, pause (`status = "needs_replan"`) instead of merging.
- **Worktree & Merge Gate:**
  - Each worker runs in its own `git worktree` (e.g. `.agent-buddy/worktrees/<task_id>`).
  - Run the configured test command in the worktree before merging.
  - Merge one at a time into the target branch (`git merge --no-ff` / fast-forward), re-index the graph incrementally (`CodeIndexer.index`), and release task locks.
- **Concurrency:**
  - `asyncio` orchestrator capping concurrent workers at `min(configured_max_workers, adapter.max_parallel)` (default `1` for personal Pro login).

## Verification Log

- **Full test suite:** `PYTHONPATH=. .venv/bin/python -m pytest -v` — **15 passed in 2.55s** (including `tests/test_scheduler.py` covering `W/W` and `W/R` serialization, `R/R` concurrency, expiring lock leases, critical-path prioritization, out-of-scope `needs_replan` guard, and sequential `max_workers=1` vs. scheduled `max_workers=2` execution on independent and overlapping task sets with `0` merge conflicts).
