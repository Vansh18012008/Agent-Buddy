#!/usr/bin/env bash
set -euo pipefail

PY="${PYTHON_BIN:-.venv/bin/python}"

echo "=== 1. Unit & Integration Tests ==="
PYTHONPATH=. "$PY" -m pytest -v

echo "=== 2. Controlled Staleness & AST-Hash Ablation ==="
PYTHONPATH=. "$PY" benchmarks/eval_staleness_ablation.py

echo "=== 3. Git-History Staleness Replay (Agent_Agent) ==="
PYTHONPATH=. "$PY" benchmarks/eval_git_history_staleness.py

echo "=== 4. Scale & Unknown-Call Breakdown (Self + Available Bench Repos) ==="
PYTHONPATH=. "$PY" benchmarks/scale_metrics.py
PYTHONPATH=. "$PY" benchmarks/eval_unknown_calls.py

if [ -d "${AGENT_BUDDY_BENCH_REPOS:-../Agent_Agent-benchmarks/repos}/flask" ]; then
  echo "=== 5. Retrieval Recall@budget Ablation ==="
  PYTHONPATH=. "$PY" benchmarks/eval_retrieval_quality.py
else
  echo "=== 5. Skipping Retrieval Recall@budget (external bench repos not found) ==="
fi

echo "=== 6. Phase 7 & Phase 9 Dry-Run Harnesses ==="
PYTHONPATH=. "$PY" benchmarks/phase7/run_resumed_eval.py --dry-run
PYTHONPATH=. "$PY" benchmarks/phase9/run_schedule_bench.py --mode dry-run
