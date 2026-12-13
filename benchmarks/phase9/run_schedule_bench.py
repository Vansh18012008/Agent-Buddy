#!/usr/bin/env python3
"""Phase 9: Sequential vs. graph-scheduled multi-worker benchmark."""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from agent_buddy.adapters import AgentAdapter, AgentResult, AntigravityAdapter
from agent_buddy.indexer import CodeIndexer
from agent_buddy.scheduler import AsyncTaskScheduler, ScheduledTask


class _LocalBenchmarkAdapter(AgentAdapter):
    """Deterministic adapter simulating concurrent model wait times."""

    def __init__(self, max_parallel: int = 2, delay_s: float = 0.25) -> None:
        self.max_parallel = max_parallel
        self.delay_s = delay_s

    def run(self, task: str, workdir: Path, timeout: int = 300) -> AgentResult:
        time.sleep(self.delay_s)
        if "mod_a" in task:
            (workdir / "mod_a.py").write_text("def fn_a():\n    return 10\n", encoding="utf-8")
        elif "mod_b" in task:
            (workdir / "mod_b.py").write_text("def fn_b():\n    return 20\n", encoding="utf-8")
        elif "mod_c" in task:
            (workdir / "mod_c.py").write_text("def fn_c():\n    return 30\n", encoding="utf-8")
        return AgentResult(
            status="SUCCESS",
            answer="ok",
            session_id="bench",
            token_usage={"total_tokens": 250},
        )


def _init_bench_repo(repo: Path) -> None:
    if repo.exists():
        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Bench"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "bench@example.com"], cwd=repo, check=True, capture_output=True)
    (repo / "mod_a.py").write_text("def fn_a():\n    return 1\n", encoding="utf-8")
    (repo / "mod_b.py").write_text("def fn_b():\n    return 2\n", encoding="utf-8")
    (repo / "mod_c.py").write_text("def fn_c():\n    return 3\n", encoding="utf-8")
    (repo / "shared.py").write_text("def shared():\n    return 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def run_benchmark(workdir: Path, *, mode: str = "dry-run", workers: int = 2) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for label, max_w in (("sequential", 1), (f"scheduled_w{workers}", workers)):
        repo = workdir / label
        _init_bench_repo(repo)
        db = repo / ".agent-buddy" / "graph.sqlite"
        CodeIndexer().index(repo, db, full=True)

        tasks = [
            ScheduledTask("t_a", "Update mod_a to return 10", read_areas={"shared.py"}, write_areas={"mod_a.py"}),
            ScheduledTask("t_b", "Update mod_b to return 20", read_areas={"shared.py"}, write_areas={"mod_b.py"}),
            ScheduledTask("t_c", "Update mod_c to return 30", read_areas={"shared.py"}, write_areas={"mod_c.py"}),
        ]
        adapter: AgentAdapter = (
            AntigravityAdapter(max_parallel=max_w, skip_permissions=True)
            if mode == "agy"
            else _LocalBenchmarkAdapter(max_parallel=max_w)
        )
        rep = asyncio.run(AsyncTaskScheduler(repo, db, adapter, max_workers=max_w).run_all(tasks))
        results[label] = {
            "wall_clock_seconds": rep.wall_clock_seconds,
            "max_workers_used": rep.max_workers_used,
            "total_tokens": rep.total_tokens,
            "completed": rep.completed,
            "failed": rep.failed,
            "merge_conflicts": rep.merge_conflicts,
        }
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 9 scheduling benchmark.")
    parser.add_argument("--workdir", type=Path, default=Path("/tmp/agent_buddy_phase9"))
    parser.add_argument("--mode", choices=["dry-run", "agy"], default="dry-run")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--allow-live", action="store_true", help="Required for --mode agy")
    args = parser.parse_args()

    if args.mode == "agy" and not args.allow_live:
        print("Refusing live agy multi-worker run without --allow-live.")
        return 2

    out = run_benchmark(args.workdir, mode=args.mode, workers=args.workers)
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
