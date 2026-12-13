"""Tests for Phase 5: graph-aware conflict rules, leases, worktrees, and scheduling."""

import asyncio
import subprocess
import time
from pathlib import Path

from agent_buddy.adapters import AgentAdapter, AgentResult
from agent_buddy.indexer import CodeIndexer
from agent_buddy.scheduler import (
    AsyncTaskScheduler,
    LeaseManager,
    ScheduledTask,
    TaskStatus,
    critical_path_depths,
    has_conflict,
)


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    (repo / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    (repo / "b.py").write_text("def b():\n    return 2\n", encoding="utf-8")
    (repo / "shared.py").write_text("def s():\n    return 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


class _SimulatedAdapter(AgentAdapter):
    """Deterministic mock adapter that simulates model wait and edits target files."""

    def __init__(self, max_parallel: int = 2, delay_s: float = 0.25) -> None:
        self.max_parallel = max_parallel
        self.delay_s = delay_s

    def run(self, task: str, workdir: Path, timeout: int = 300) -> AgentResult:
        time.sleep(self.delay_s)
        if "edit_a" in task:
            (workdir / "a.py").write_text("def a():\n    return 10\n", encoding="utf-8")
        elif "edit_b" in task:
            (workdir / "b.py").write_text("def b():\n    return 20\n", encoding="utf-8")
        elif "edit_shared" in task:
            (workdir / "shared.py").write_text("def s():\n    return 99\n", encoding="utf-8")
        elif "rogue" in task:
            (workdir / "b.py").write_text("def b():\n    return -1\n", encoding="utf-8")
        return AgentResult(
            status="SUCCESS",
            answer="done",
            session_id="sim",
            token_usage={"total_tokens": 100},
        )


def test_conflict_rules_leases_and_priority() -> None:
    t_ww_1 = ScheduledTask("1", "g", read_areas={"shared.py"}, write_areas={"a.py"})
    t_ww_2 = ScheduledTask("2", "g", read_areas={"other.py"}, write_areas={"a.py"})
    t_wr = ScheduledTask("3", "g", read_areas={"a.py"}, write_areas={"b.py"})
    t_rr = ScheduledTask("4", "g", read_areas={"shared.py"}, write_areas={"c.py"})

    assert has_conflict(t_ww_1, t_ww_2) is True  # W/W
    assert has_conflict(t_ww_1, t_wr) is True    # W/R
    assert has_conflict(t_ww_1, t_rr) is False   # R/R allowed

    # Expiring lock lease
    lm = LeaseManager()
    assert lm.acquire(t_ww_1, owner="w1", ttl_seconds=10.0, now=100.0) is not None
    assert lm.acquire(t_ww_2, owner="w2", ttl_seconds=10.0, now=105.0) is None
    assert lm.reclaim_expired(now=111.0) == ["1"]
    assert lm.acquire(t_ww_2, owner="w2", ttl_seconds=10.0, now=111.0) is not None

    # Critical path depth
    chain = [
        ScheduledTask("root", "g"),
        ScheduledTask("mid", "g", depends_on=["root"]),
        ScheduledTask("leaf", "g", depends_on=["mid"]),
        ScheduledTask("solo", "g"),
    ]
    depths = critical_path_depths(chain)
    assert depths["root"] == 2
    assert depths["mid"] == 1
    assert depths["leaf"] == 0
    assert depths["solo"] == 0


def test_out_of_scope_edit_triggers_needs_replan(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    db = repo / ".agent-buddy" / "graph.sqlite"
    CodeIndexer().index(repo, db, full=True)

    task = ScheduledTask("t_rogue", "rogue", write_areas={"a.py"})
    sched = AsyncTaskScheduler(repo, db, _SimulatedAdapter(max_parallel=1, delay_s=0.05), max_workers=1)
    rep = asyncio.run(sched.run_all([task]))

    assert rep.needs_replan == 1
    assert rep.completed == 0
    assert "def b():\n    return 2\n" == (repo / "b.py").read_text(encoding="utf-8")


def test_sequential_vs_scheduled_independent_and_overlapping(tmp_path: Path) -> None:
    # 1. Independent tasks: scheduled (max_workers=2) is faster than sequential (max_workers=1)
    repo_seq = tmp_path / "repo_seq"
    repo_par = tmp_path / "repo_par"
    _init_git_repo(repo_seq)
    _init_git_repo(repo_par)
    db_seq = repo_seq / ".agent-buddy" / "graph.sqlite"
    db_par = repo_par / ".agent-buddy" / "graph.sqlite"
    CodeIndexer().index(repo_seq, db_seq, full=True)
    CodeIndexer().index(repo_par, db_par, full=True)

    tasks_seq = [
        ScheduledTask("t1", "edit_a", read_areas={"shared.py"}, write_areas={"a.py"}),
        ScheduledTask("t2", "edit_b", read_areas={"shared.py"}, write_areas={"b.py"}),
    ]
    tasks_par = [
        ScheduledTask("t1", "edit_a", read_areas={"shared.py"}, write_areas={"a.py"}),
        ScheduledTask("t2", "edit_b", read_areas={"shared.py"}, write_areas={"b.py"}),
    ]

    seq_rep = asyncio.run(
        AsyncTaskScheduler(repo_seq, db_seq, _SimulatedAdapter(max_parallel=2, delay_s=0.25), max_workers=1).run_all(tasks_seq)
    )
    par_rep = asyncio.run(
        AsyncTaskScheduler(repo_par, db_par, _SimulatedAdapter(max_parallel=2, delay_s=0.25), max_workers=2).run_all(tasks_par)
    )

    assert seq_rep.completed == 2 and seq_rep.merge_conflicts == 0
    assert par_rep.completed == 2 and par_rep.merge_conflicts == 0
    assert par_rep.wall_clock_seconds < seq_rep.wall_clock_seconds
    assert "return 10" in (repo_par / "a.py").read_text(encoding="utf-8")
    assert "return 20" in (repo_par / "b.py").read_text(encoding="utf-8")

    # 2. Overlapping W/R tasks: serialized even when max_workers=2, zero conflicts
    repo_ov = tmp_path / "repo_ov"
    _init_git_repo(repo_ov)
    db_ov = repo_ov / ".agent-buddy" / "graph.sqlite"
    CodeIndexer().index(repo_ov, db_ov, full=True)

    ov_tasks = [
        ScheduledTask("w", "edit_shared", write_areas={"shared.py"}),
        ScheduledTask("r", "edit_a", read_areas={"shared.py"}, write_areas={"a.py"}),
    ]
    ov_rep = asyncio.run(
        AsyncTaskScheduler(repo_ov, db_ov, _SimulatedAdapter(max_parallel=2, delay_s=0.2), max_workers=2).run_all(ov_tasks)
    )
    assert ov_rep.completed == 2 and ov_rep.merge_conflicts == 0
    assert ov_rep.wall_clock_seconds >= 0.4
