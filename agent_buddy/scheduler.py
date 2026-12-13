"""Graph-aware asyncio task scheduler with conflict rules, leases, and worktree merge gate."""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from agent_buddy.adapters import AgentAdapter, AgentResult
from agent_buddy.config import load_config
from agent_buddy.indexer import CodeIndexer
from agent_buddy.retrieval import ContextRetriever
from agent_buddy.store import GraphStore


class TaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    NEEDS_REPLAN = "needs_replan"


@dataclass
class ScheduledTask:
    """A unit of coding work with predicted read/write areas and dependencies."""

    id: str
    goal: str
    read_areas: set[str] = field(default_factory=set)
    write_areas: set[str] = field(default_factory=set)
    depends_on: list[str] = field(default_factory=list)
    owner: str | None = None
    status: TaskStatus = TaskStatus.PENDING
    test_cmd: list[str] | None = None
    retries: int = 0
    max_retries: int = 1


@dataclass
class LockLease:
    """Expiring lease over a task's read/write areas."""

    task_id: str
    owner: str
    read_areas: frozenset[str]
    write_areas: frozenset[str]
    expires_at: float


class LeaseManager:
    """Tracks expiring area locks and reclaims abandoned leases."""

    def __init__(self) -> None:
        self._leases: dict[str, LockLease] = {}

    def reclaim_expired(self, now: float | None = None) -> list[str]:
        t = time.monotonic() if now is None else now
        expired = [tid for tid, lease in self._leases.items() if lease.expires_at <= t]
        for tid in expired:
            del self._leases[tid]
        return expired

    def can_acquire(self, task: ScheduledTask, now: float | None = None) -> bool:
        self.reclaim_expired(now)
        for lease in self._leases.values():
            if lease.task_id == task.id:
                continue
            if task.write_areas & lease.write_areas:
                return False
            if (task.write_areas & lease.read_areas) or (lease.write_areas & task.read_areas):
                return False
        return True

    def acquire(
        self,
        task: ScheduledTask,
        owner: str,
        ttl_seconds: float = 300.0,
        now: float | None = None,
    ) -> LockLease | None:
        t = time.monotonic() if now is None else now
        if not self.can_acquire(task, now=t):
            return None
        lease = LockLease(
            task_id=task.id,
            owner=owner,
            read_areas=frozenset(task.read_areas),
            write_areas=frozenset(task.write_areas),
            expires_at=t + ttl_seconds,
        )
        self._leases[task.id] = lease
        return lease

    def release(self, task_id: str) -> None:
        self._leases.pop(task_id, None)

    def active_leases(self) -> dict[str, LockLease]:
        self.reclaim_expired()
        return dict(self._leases)


def has_conflict(a: ScheduledTask, b: ScheduledTask) -> bool:
    """Return True if tasks a and b cannot safely execute concurrently.

    - W/W overlap: never runs together
    - W/R overlap: serialized (write may affect reader's assumptions/interface)
    - R/R overlap or disjoint: allowed
    """
    if a.write_areas & b.write_areas:
        return True
    if (a.write_areas & b.read_areas) or (b.write_areas & a.read_areas):
        return True
    return False


def critical_path_depths(tasks: list[ScheduledTask]) -> dict[str, int]:
    """Compute the longest downstream dependency chain waiting on each task."""
    dependents: dict[str, list[str]] = {t.id: [] for t in tasks}
    for t in tasks:
        for dep in t.depends_on:
            if dep in dependents:
                dependents[dep].append(t.id)

    memo: dict[str, int] = {}
    visiting: set[str] = set()

    def depth(tid: str) -> int:
        if tid in memo:
            return memo[tid]
        if tid in visiting:
            raise ValueError(f"Dependency cycle detected involving task '{tid}'")
        visiting.add(tid)
        children = dependents.get(tid, [])
        d = 0 if not children else 1 + max(depth(c) for c in children)
        visiting.remove(tid)
        memo[tid] = d
        return d

    for t in tasks:
        depth(t.id)
    return memo


def predict_areas_from_graph(
    store: GraphStore,
    repo_root: Path,
    task_goal: str,
    *,
    budget: int = 2000,
) -> tuple[set[str], set[str]]:
    """Predict read and write file areas from the code graph for a task goal."""
    ctx = ContextRetriever(store, repo_root).get_context(task_goal, budget=budget)
    read_files = {s["file_path"] for s in ctx["signatures"]} | {
        t["file_path"] for t in ctx["related_tests"]
    }
    write_files = {c["file_path"] for c in ctx["code_snippets"][:1]}
    return read_files, write_files


@dataclass(frozen=True)
class TaskRunOutcome:
    """Outcome of a single scheduled task."""

    task_id: str
    status: TaskStatus
    owner: str | None
    elapsed_seconds: float
    total_tokens: int
    tests_passed: bool | None
    merge_conflict: bool
    changed_files: tuple[str, ...] = ()
    error: str = ""


@dataclass(frozen=True)
class ScheduleReport:
    """Aggregate report for a scheduled batch run."""

    wall_clock_seconds: float
    max_workers_used: int
    total_tokens: int
    completed: int
    failed: int
    needs_replan: int
    merge_conflicts: int
    outcomes: list[TaskRunOutcome]


_SAFE_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _validate_task_id(task_id: str) -> None:
    if not _SAFE_TASK_ID_RE.match(task_id) or ".." in task_id:
        raise ValueError(f"Unsafe or invalid task id: {task_id!r}")


def _run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True)


def _changed_files_in_worktree(wt_path: Path) -> list[str]:
    res = _run_git(["status", "--porcelain", "-uall", "-z"], cwd=wt_path)
    files: list[str] = []
    entries = res.stdout.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        status_xy = entry[:2]
        path_part = entry[3:]
        # Renames/copies in -z emit two NUL-separated paths: XY <new>\0<old>
        if status_xy[0] in {"R", "C"} and i < len(entries):
            i += 1
        if path_part.startswith(".agent-buddy/"):
            continue
        files.append(path_part)
    return sorted(set(files))


class AsyncTaskScheduler:
    """Coordinates concurrent agent sessions in isolated Git worktrees."""

    def __init__(
        self,
        repo_root: Path,
        db_path: Path,
        adapter: AgentAdapter,
        *,
        max_workers: int = 1,
        lease_ttl_seconds: float = 300.0,
        worker_timeout_seconds: int = 300,
    ) -> None:
        self.repo_root = repo_root.resolve()
        self.db_path = db_path.resolve()
        self.adapter = adapter
        # Respect personal Pro 1-worker default unless both config and adapter allow higher
        self.max_workers = max(1, min(max_workers, adapter.max_parallel))
        self.lease_ttl_seconds = lease_ttl_seconds
        self.worker_timeout_seconds = worker_timeout_seconds
        self.leases = LeaseManager()
        self._merge_lock = asyncio.Lock()
        cfg = load_config(self.repo_root)
        self._indexer = CodeIndexer(exclude_dirs=cfg.exclude_dirs)

    def _known_areas_by_agent(self) -> dict[str, set[str]]:
        """Map agent_name -> set of file_paths where the agent has fresh notes."""
        store = GraphStore(self.db_path, repo_id=self.repo_root.name)
        try:
            rows = store.conn.execute(
                """
                SELECT DISTINCT n.agent_name, nd.file_path
                FROM notes n
                JOIN nodes nd ON nd.id = n.target_id
                WHERE n.status = 'fresh' AND n.agent_name IS NOT NULL
                """
            ).fetchall()
            out: dict[str, set[str]] = {}
            for r in rows:
                out.setdefault(r["agent_name"], set()).add(r["file_path"])
            return out
        finally:
            store.close()

    def _pick_owner(
        self,
        task: ScheduledTask,
        idle_workers: list[str],
        affinity: dict[str, set[str]],
    ) -> str:
        if task.owner and task.owner in idle_workers:
            return task.owner
        task_areas = task.read_areas | task.write_areas
        best_worker = idle_workers[0]
        best_overlap = -1
        for w in idle_workers:
            overlap = len(task_areas & affinity.get(w, set()))
            if overlap > best_overlap:
                best_overlap = overlap
                best_worker = w
        return best_worker

    async def run_all(self, tasks: list[ScheduledTask]) -> ScheduleReport:
        by_id: dict[str, ScheduledTask] = {}
        for t in tasks:
            _validate_task_id(t.id)
            if t.id in by_id:
                raise ValueError(f"Duplicate task id: {t.id!r}")
            by_id[t.id] = t
        for t in tasks:
            for d in t.depends_on:
                if d not in by_id:
                    raise ValueError(f"Unknown dependency {d!r} for task {t.id!r}")
        t_start = time.monotonic()
        depths = critical_path_depths(tasks)
        affinity = self._known_areas_by_agent() if self.db_path.exists() else {}

        idle_workers = [f"worker-{i + 1}" for i in range(self.max_workers)]
        active_futures: dict[asyncio.Task[TaskRunOutcome], tuple[ScheduledTask, str]] = {}
        outcomes: list[TaskRunOutcome] = []

        while True:
            # Reclaim expired leases, preserve already-done outcomes, or cancel hung futures
            for expired_tid in self.leases.reclaim_expired():
                already_completed = False
                for fut, (ftask, fowner) in list(active_futures.items()):
                    if ftask.id == expired_tid:
                        active_futures.pop(fut)
                        idle_workers.append(fowner)
                        if fut.done() and not fut.cancelled():
                            try:
                                outcomes.append(fut.result())
                            except Exception as exc:
                                ftask.status = TaskStatus.FAILED
                                outcomes.append(
                                    TaskRunOutcome(
                                        task_id=ftask.id,
                                        status=TaskStatus.FAILED,
                                        owner=fowner,
                                        elapsed_seconds=0.0,
                                        total_tokens=0,
                                        tests_passed=None,
                                        merge_conflict=False,
                                        error=str(exc),
                                    )
                                )
                            already_completed = True
                        else:
                            fut.cancel()
                        break
                if already_completed:
                    continue
                et = by_id.get(expired_tid)
                if et and et.status == TaskStatus.RUNNING:
                    if et.retries < et.max_retries:
                        et.retries += 1
                        et.status = TaskStatus.PENDING
                    else:
                        et.status = TaskStatus.FAILED
                        outcomes.append(
                            TaskRunOutcome(
                                task_id=et.id,
                                status=TaskStatus.FAILED,
                                owner=et.owner or "",
                                elapsed_seconds=0.0,
                                total_tokens=0,
                                tests_passed=None,
                                merge_conflict=False,
                                error="Lease expired and max_retries exhausted",
                            )
                        )

            # Fail downstream tasks whose upstream dependency failed or needs replan
            changed_upstream = True
            while changed_upstream:
                changed_upstream = False
                for t in tasks:
                    if t.status != TaskStatus.PENDING:
                        continue
                    failed_deps = [
                        d
                        for d in t.depends_on
                        if by_id[d].status in {TaskStatus.FAILED, TaskStatus.NEEDS_REPLAN}
                    ]
                    if failed_deps:
                        t.status = TaskStatus.FAILED
                        outcomes.append(
                            TaskRunOutcome(
                                task_id=t.id,
                                status=TaskStatus.FAILED,
                                owner="",
                                elapsed_seconds=0.0,
                                total_tokens=0,
                                tests_passed=None,
                                merge_conflict=False,
                                error=f"Upstream dependency failed: {failed_deps[0]}",
                            )
                        )
                        changed_upstream = True

            ready = [
                t
                for t in tasks
                if t.status == TaskStatus.PENDING
                and all(by_id[d].status == TaskStatus.COMPLETED for d in t.depends_on)
            ]
            ready.sort(key=lambda t: depths.get(t.id, 0), reverse=True)

            for task in ready:
                if not idle_workers:
                    break
                if not self.leases.can_acquire(task):
                    continue
                owner = self._pick_owner(task, idle_workers, affinity)
                lease = self.leases.acquire(task, owner=owner, ttl_seconds=self.lease_ttl_seconds)
                if lease is None:
                    continue
                idle_workers.remove(owner)
                task.owner = owner
                task.status = TaskStatus.RUNNING
                fut = asyncio.create_task(self._execute_task(task, owner))
                active_futures[fut] = (task, owner)

            if not active_futures:
                break

            now_m = time.monotonic()
            soonest = min(
                (max(0.05, l.expires_at - now_m) for l in self.leases._leases.values()),
                default=self.lease_ttl_seconds,
            )
            done, _ = await asyncio.wait(
                active_futures.keys(),
                timeout=min(0.5, soonest),
                return_when=asyncio.FIRST_COMPLETED,
            )
            for fut in done:
                task, owner = active_futures.pop(fut)
                try:
                    outcome = fut.result()
                except Exception as exc:
                    task.status = TaskStatus.FAILED
                    outcome = TaskRunOutcome(
                        task_id=task.id,
                        status=TaskStatus.FAILED,
                        owner=owner,
                        elapsed_seconds=0.0,
                        total_tokens=0,
                        tests_passed=None,
                        merge_conflict=False,
                        error=str(exc),
                    )
                outcomes.append(outcome)
                idle_workers.append(owner)
                self.leases.release(task.id)

        wall = round(time.monotonic() - t_start, 3)
        return ScheduleReport(
            wall_clock_seconds=wall,
            max_workers_used=self.max_workers,
            total_tokens=sum(o.total_tokens for o in outcomes),
            completed=sum(1 for o in outcomes if o.status == TaskStatus.COMPLETED),
            failed=sum(1 for o in outcomes if o.status == TaskStatus.FAILED),
            needs_replan=sum(1 for o in outcomes if o.status == TaskStatus.NEEDS_REPLAN),
            merge_conflicts=sum(1 for o in outcomes if o.merge_conflict),
            outcomes=outcomes,
        )

    async def _execute_task(self, task: ScheduledTask, owner: str) -> TaskRunOutcome:
        _validate_task_id(task.id)
        t0 = time.monotonic()
        wt_root = (self.repo_root / ".agent-buddy" / "worktrees").resolve()
        wt_root.mkdir(parents=True, exist_ok=True)
        wt_attempt_id = f"{task.id}-r{task.retries}"
        wt_path = (wt_root / wt_attempt_id).resolve()
        if not wt_path.is_relative_to(wt_root) or wt_path == wt_root:
            raise ValueError(f"Worktree path escapes worktree root: {wt_path}")
        branch = f"agent-buddy/{wt_attempt_id}"

        if wt_path.exists():
            _run_git(["worktree", "remove", "--force", str(wt_path)], cwd=self.repo_root)
            if wt_path.exists():
                shutil.rmtree(wt_path)
        _run_git(["branch", "-D", branch], cwd=self.repo_root)

        add_res = _run_git(["worktree", "add", "-b", branch, str(wt_path)], cwd=self.repo_root)
        if add_res.returncode != 0:
            task.status = TaskStatus.FAILED
            return TaskRunOutcome(
                task_id=task.id,
                status=TaskStatus.FAILED,
                owner=owner,
                elapsed_seconds=round(time.monotonic() - t0, 3),
                total_tokens=0,
                tests_passed=None,
                merge_conflict=False,
                error=add_res.stderr.strip(),
            )

        tokens = 0
        tests_passed: bool | None = None
        merge_conflict = False
        changed: list[str] = []

        try:
            res: AgentResult = await asyncio.to_thread(
                self.adapter.run, task.goal, wt_path, self.worker_timeout_seconds
            )
            if res.token_usage:
                tokens = int(res.token_usage.get("total_tokens", 0) or 0)

            if res.status not in {"SUCCESS", "OK"} or res.exit_code != 0:
                task.status = TaskStatus.FAILED
                return TaskRunOutcome(
                    task_id=task.id,
                    status=TaskStatus.FAILED,
                    owner=owner,
                    elapsed_seconds=round(time.monotonic() - t0, 3),
                    total_tokens=tokens,
                    tests_passed=None,
                    merge_conflict=False,
                    error=res.answer,
                )

            changed = _changed_files_in_worktree(wt_path)

            # Out-of-scope edit check: pause and replan if worker edited outside predicted write_areas
            if task.write_areas and any(f not in task.write_areas for f in changed):
                task.status = TaskStatus.NEEDS_REPLAN
                return TaskRunOutcome(
                    task_id=task.id,
                    status=TaskStatus.NEEDS_REPLAN,
                    owner=owner,
                    elapsed_seconds=round(time.monotonic() - t0, 3),
                    total_tokens=tokens,
                    tests_passed=None,
                    merge_conflict=False,
                    changed_files=tuple(changed),
                    error=f"Edited outside write_areas {sorted(task.write_areas)}: {changed}",
                )

            # Test before merging
            if task.test_cmd:
                t_res = await asyncio.to_thread(
                    subprocess.run,
                    task.test_cmd,
                    cwd=wt_path,
                    text=True,
                    capture_output=True,
                )
                tests_passed = t_res.returncode == 0
                if not tests_passed:
                    task.status = TaskStatus.FAILED
                    return TaskRunOutcome(
                        task_id=task.id,
                        status=TaskStatus.FAILED,
                        owner=owner,
                        elapsed_seconds=round(time.monotonic() - t0, 3),
                        total_tokens=tokens,
                        tests_passed=False,
                        merge_conflict=False,
                        changed_files=tuple(changed),
                        error=t_res.stderr.strip() or t_res.stdout.strip(),
                    )

            # Commit in worktree if there are changes, then merge one at a time
            if changed:
                add_c = _run_git(["add", "--", *changed], cwd=wt_path)
                if add_c.returncode != 0:
                    task.status = TaskStatus.FAILED
                    return TaskRunOutcome(
                        task_id=task.id,
                        status=TaskStatus.FAILED,
                        owner=owner,
                        elapsed_seconds=round(time.monotonic() - t0, 3),
                        total_tokens=tokens,
                        tests_passed=tests_passed,
                        merge_conflict=False,
                        changed_files=tuple(changed),
                        error=add_c.stderr.strip() or add_c.stdout.strip(),
                    )
                com_c = _run_git(["commit", "-m", f"agent-buddy: {task.id}"], cwd=wt_path)
                if com_c.returncode != 0:
                    task.status = TaskStatus.FAILED
                    return TaskRunOutcome(
                        task_id=task.id,
                        status=TaskStatus.FAILED,
                        owner=owner,
                        elapsed_seconds=round(time.monotonic() - t0, 3),
                        total_tokens=tokens,
                        tests_passed=tests_passed,
                        merge_conflict=False,
                        changed_files=tuple(changed),
                        error=com_c.stderr.strip() or com_c.stdout.strip(),
                    )

                async with self._merge_lock:
                    m_res = _run_git(["merge", "--no-ff", "-m", f"Merge {branch}", branch], cwd=self.repo_root)
                    if m_res.returncode != 0:
                        _run_git(["merge", "--abort"], cwd=self.repo_root)
                        merge_conflict = True
                        task.status = TaskStatus.FAILED
                        return TaskRunOutcome(
                            task_id=task.id,
                            status=TaskStatus.FAILED,
                            owner=owner,
                            elapsed_seconds=round(time.monotonic() - t0, 3),
                            total_tokens=tokens,
                            tests_passed=tests_passed,
                            merge_conflict=True,
                            changed_files=tuple(changed),
                            error=m_res.stderr.strip(),
                        )
                    await asyncio.to_thread(
                        self._indexer.index, self.repo_root, self.db_path, full=False
                    )

            task.status = TaskStatus.COMPLETED
            return TaskRunOutcome(
                task_id=task.id,
                status=TaskStatus.COMPLETED,
                owner=owner,
                elapsed_seconds=round(time.monotonic() - t0, 3),
                total_tokens=tokens,
                tests_passed=tests_passed,
                merge_conflict=False,
                changed_files=tuple(changed),
            )
        finally:
            _run_git(["worktree", "remove", "--force", str(wt_path)], cwd=self.repo_root)
            _run_git(["branch", "-D", branch], cwd=self.repo_root)
