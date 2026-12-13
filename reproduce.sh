#!/usr/bin/env bash
set -euo pipefail

PY="${PYTHON_BIN:-.venv/bin/python}"

echo "=== 1. Unit & Integration Tests ==="
PYTHONPATH=. "$PY" -m pytest -v

echo "=== 2. Retrieval Recall@budget Ablation (1k, 2k, 4k, 8k) ==="
PYTHONPATH=. "$PY" benchmarks/eval_retrieval_quality.py

echo "=== 3. Controlled Staleness & False-Positive Study ==="
PYTHONPATH=. "$PY" benchmarks/eval_staleness_ablation.py

echo "=== 4. Scale & Latency Metrics ==="
PYTHONPATH=. "$PY" benchmarks/scale_metrics.py

echo "=== 5. Phase 7 & Phase 9 Dry-Run Harnesses ==="
PYTHONPATH=. "$PY" benchmarks/phase7/run_resumed_eval.py --dry-run
PYTHONPATH=. "$PY" benchmarks/phase9/run_schedule_bench.py --mode dry-run
