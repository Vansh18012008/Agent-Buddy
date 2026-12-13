# Phase 9: Simulated Dry-Run Scheduling Benchmark

## Status

Dry-run sanity check implemented (`--mode dry-run`). Live multi-LLM worker runs are not yet performed and remain gated on `--allow-live` and API-key concurrency > 1.

## Results (`--mode dry-run`, 3 independent tasks with 0.25s simulated model wait)

- `PYTHONPATH=. .venv/bin/python benchmarks/phase9/run_schedule_bench.py --mode dry-run`:
  - `sequential` (`max_workers=1`): `0.964s` wall-clock, `750` tokens, `3/3` completed, `0` merge conflicts.
  - `scheduled_w2` (`max_workers=2`): `0.688s` wall-clock, `750` tokens, `3/3` completed, `0` merge conflicts.
