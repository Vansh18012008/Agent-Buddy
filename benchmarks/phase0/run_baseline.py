#!/usr/bin/env python3
"""Phase 0 baseline runner for Agent Code Graph.

Runs frozen benchmark tasks in fresh git worktrees under two conditions:
- plain: standard repository exploration
- cgraphy: cgraphy 0.1.2 indexed + registered via temporary `agy mcp add`

Saves raw stream-json logs and parsed summaries under benchmarks/phase0/raw/.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BENCH_ROOT = Path(
    os.environ.get(
        "AGENT_BUDDY_BENCH_ROOT",
        str(Path(__file__).resolve().parent.parent.parent.parent / "Agent_Agent-benchmarks"),
    )
)
BENCH_REPOS = Path(os.environ.get("AGENT_BUDDY_BENCH_REPOS", str(BENCH_ROOT / "repos")))
FLASK_REPO = BENCH_REPOS / "flask"
FLASK_COMMIT = "49943b5a94413a530761350f04e896f76e8d620e"
FLASK_PYTHON = Path(os.environ.get("FLASK_PYTHON", str(BENCH_ROOT / "venv-flask" / "bin" / "python")))

TS_REPO = BENCH_REPOS / "typescript-eslint"
TS_COMMIT = "9d219b51a1d7136b89735d88e9432167a8301f38"
NODE22_BIN = os.environ.get("NODE_BIN", str(Path(shutil.which("node") or "node").parent))

CGRAPHY_BIN = BENCH_ROOT / "venv-cgraphy" / "bin" / "cgraphy"
WORKTREES_DIR = BENCH_ROOT / "worktrees"
RAW_DIR = Path(__file__).resolve().parent / "raw"

EDIT_TOOLS = {
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
    "edit_file",
    "write_file",
    "sed_file",
}


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    repo_kind: str  # "flask" or "ts"
    prompt: str
    test_cmd: list[str]
    test_cwd_rel: str = "."


TASKS: dict[str, TaskSpec] = {
    "F3": TaskSpec(
        task_id="F3",
        repo_kind="flask",
        prompt=(
            "In Flask, add a regression test that flashes messages in two categories, "
            'calls `get_flashed_messages(with_categories=True, category_filter=["error"])`, '
            "then calls it again without a filter in the same request. Assert the first "
            "result is filtered and the second still contains every original message in "
            "order. Change implementation only if the test reveals incorrect behavior."
        ),
        test_cmd=[str(FLASK_PYTHON), "-m", "pytest", "-q", "tests/test_basic.py"],
    ),
    "F4": TaskSpec(
        task_id="F4",
        repo_kind="flask",
        prompt=(
            'In Flask, add a regression test for `make_response("Accepted", "202 Accepted")`. '
            "Assert the response body and numeric status code. Change implementation only "
            "if the test reveals incorrect behavior."
        ),
        test_cmd=[str(FLASK_PYTHON), "-m", "pytest", "-q", "tests/test_basic.py"],
    ),
    "F5": TaskSpec(
        task_id="F5",
        repo_kind="flask",
        prompt=(
            "In Flask, add a regression test that pushes the same request context twice, "
            "then pops it once and verifies teardown has not run. Pop it a second time "
            "and verify request and app-context teardown each run exactly once, in that "
            "order. Change implementation only if the test reveals incorrect behavior."
        ),
        test_cmd=[str(FLASK_PYTHON), "-m", "pytest", "-q", "tests/test_reqctx.py"],
    ),
    "T1": TaskSpec(
        task_id="T1",
        repo_kind="ts",
        prompt=(
            "In typescript-eslint scope-manager, add regression coverage for `using` and "
            "`await using` declarations inside a nested block. Assert each resource binding "
            "is owned by that block, references inside resolve to it, and an outer "
            "same-named binding is resolved again after the block. Change implementation "
            "only if the test reveals incorrect scope behavior."
        ),
        test_cmd=[
            "pnpm",
            "exec",
            "vitest",
            "run",
            "--config",
            "packages/scope-manager/vitest.config.mts",
            "--reporter=dot",
            "--no-file-parallelism",
        ],
    ),
    "T2": TaskSpec(
        task_id="T2",
        repo_kind="ts",
        prompt=(
            "In typescript-eslint scope-manager, add a regression test with an outer "
            "`let value`, a nested block that declares another `value`, and an arrow "
            "function inside that block that reads `value`. Assert the arrow reference "
            "resolves to the inner binding, while a read after the block resolves to the "
            "outer binding. Change implementation only if the test reveals incorrect "
            "resolution."
        ),
        test_cmd=[
            "pnpm",
            "exec",
            "vitest",
            "run",
            "--config",
            "packages/scope-manager/vitest.config.mts",
            "--reporter=dot",
            "--no-file-parallelism",
        ],
    ),
    "T3": TaskSpec(
        task_id="T3",
        repo_kind="ts",
        prompt=(
            "In typescript-eslint `no-unused-vars`, add a valid test where a type-only "
            "import is referenced only by a `satisfies` expression, such as "
            "`import type { Shape } from './types'; const shape = { x: 1 } satisfies Shape;`. "
            "Assert the import is not reported unused. Change implementation only if the "
            "test reveals incorrect behavior."
        ),
        test_cmd=[
            "pnpm",
            "exec",
            "vitest",
            "run",
            "--config",
            "vitest.config.mts",
            "--reporter=dot",
            "--no-file-parallelism",
            "tests/rules/no-unused-vars/no-unused-vars.test.ts",
        ],
        test_cwd_rel="packages/eslint-plugin",
    ),
    "T5": TaskSpec(
        task_id="T5",
        repo_kind="ts",
        prompt=(
            "In typescript-eslint typescript-estree, add a public-parser regression test "
            "for `import defer * as dependency from './dependency'`. Assert the resulting "
            "`ImportDeclaration` has `phase: 'defer'`, the namespace specifier, source "
            "literal, and source range. Change implementation only if the test reveals "
            "incorrect conversion."
        ),
        test_cmd=[
            "pnpm",
            "exec",
            "vitest",
            "run",
            "--config",
            "vitest.config.mts",
            "--project",
            "typescript-estree (isolated)",
            "--reporter=dot",
            "--no-file-parallelism",
            "tests/lib/parse.test.ts",
        ],
        test_cwd_rel="packages/typescript-estree",
    ),
}


def build_env(repo_kind: str) -> dict[str, str]:
    env = os.environ.copy()
    if repo_kind == "ts":
        env["PATH"] = f"{NODE22_BIN}:{env.get('PATH', '')}"
        env["GITHUB_ACTIONS"] = "true"
    else:
        env["PYTHONPATH"] = "src"
    return env


def run_cmd(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)


def prepare_worktree(task: TaskSpec, condition: str) -> Path:
    repo = FLASK_REPO if task.repo_kind == "flask" else TS_REPO
    commit = FLASK_COMMIT if task.repo_kind == "flask" else TS_COMMIT
    prefix = "flask" if task.repo_kind == "flask" else "typescript-eslint"
    wt_name = f"{prefix}-{task.task_id.lower()}-{condition}"
    wt_path = WORKTREES_DIR / wt_name

    if wt_path.exists():
        run_cmd(["git", "worktree", "remove", "--force", str(wt_path)], cwd=repo)
        if wt_path.exists():
            shutil.rmtree(wt_path)
    run_cmd(["git", "worktree", "prune"], cwd=repo)

    res = run_cmd(["git", "worktree", "add", "--detach", str(wt_path), commit], cwd=repo)
    if res.returncode != 0:
        raise RuntimeError(f"Failed to create worktree {wt_path}: {res.stderr}")

    if task.repo_kind == "ts":
        env = build_env("ts")
        inst = run_cmd(["corepack", "pnpm", "install", "--frozen-lockfile"], cwd=wt_path, env=env)
        if inst.returncode != 0:
            raise RuntimeError(f"pnpm install failed in {wt_path}:\n{inst.stdout}\n{inst.stderr}")

    return wt_path


def run_single(task: TaskSpec, condition: str, timeout_s: int = 600) -> dict[str, Any]:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    wt_path = prepare_worktree(task, condition)
    env = build_env(task.repo_kind)

    index_duration_s: float | None = None
    if condition == "cgraphy":
        t0 = time.monotonic()
        idx = run_cmd([str(CGRAPHY_BIN), "index", str(wt_path)], cwd=wt_path)
        index_duration_s = round(time.monotonic() - t0, 3)
        if idx.returncode != 0:
            raise RuntimeError(f"cgraphy index failed in {wt_path}: {idx.stderr}")
        run_cmd(["agy", "mcp", "remove", "cgraphy"], cwd=wt_path)
        add = run_cmd(["agy", "mcp", "add", "cgraphy", str(CGRAPHY_BIN), "serve", str(wt_path)], cwd=wt_path)
        if add.returncode != 0:
            raise RuntimeError(f"agy mcp add failed: {add.stderr}")

    jsonl_path = RAW_DIR / f"{task.task_id}_{condition}.jsonl"
    summary_path = RAW_DIR / f"{task.task_id}_{condition}.summary.json"

    start_wall = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    t_start = time.monotonic()
    first_edit_elapsed: float | None = None
    result_obj: dict[str, Any] = {}

    cmd = [
        "agy",
        "-p",
        task.prompt,
        "--output-format",
        "stream-json",
        "--dangerously-skip-permissions",
        "--print-timeout",
        f"{timeout_s}s",
    ]

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=wt_path,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        with jsonl_path.open("w", encoding="utf-8") as jf:
            for line in proc.stdout:
                elapsed = round(time.monotonic() - t_start, 3)
                line_s = line.strip()
                if not line_s:
                    continue
                try:
                    ev = json.loads(line_s)
                except json.JSONDecodeError:
                    ev = {"raw": line_s}
                wrapped = {"elapsed_s": elapsed, "data": ev}
                jf.write(json.dumps(wrapped) + "\n")

                # Detect first edit tool call from step_update events (ignore init.tools)
                if first_edit_elapsed is None and isinstance(ev, dict) and ev.get("event") == "step_update":
                    su = ev.get("step_update", {})
                    if su.get("step_type") == "tool" and su.get("tool_name") in EDIT_TOOLS:
                        first_edit_elapsed = elapsed

                if isinstance(ev, dict) and ev.get("event") == "result":
                    result_obj = ev.get("result", {})

        stderr_out = proc.stderr.read() if proc.stderr else ""
        proc.wait()
    finally:
        if condition == "cgraphy":
            run_cmd(["agy", "mcp", "remove", "cgraphy"], cwd=wt_path)

    end_wall = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    test_cwd = wt_path / task.test_cwd_rel
    test_res = run_cmd(task.test_cmd, cwd=test_cwd, env=env)
    git_stat = run_cmd(["git", "diff", "--stat"], cwd=wt_path)
    git_status = run_cmd(["git", "status", "--short"], cwd=wt_path)

    usage = result_obj.get("usage", {})
    total_tokens = int(usage.get("total_tokens", 0) or 0)
    cache_read = int(usage.get("cache_read_tokens", 0) or 0)

    summary = {
        "task_id": task.task_id,
        "repo_kind": task.repo_kind,
        "condition": condition,
        "worktree": str(wt_path),
        "start_time": start_wall,
        "end_time": end_wall,
        "index_duration_s": index_duration_s,
        "conversation_id": result_obj.get("conversation_id"),
        "status": result_obj.get("status"),
        "exit_code": proc.returncode,
        "duration_seconds": result_obj.get("duration_seconds"),
        "time_to_first_edit_seconds": first_edit_elapsed,
        "num_turns": result_obj.get("num_turns"),
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "thinking_tokens": usage.get("thinking_tokens"),
        "cache_read_tokens": cache_read,
        "total_tokens": total_tokens,
        "cache_inclusive_tokens": total_tokens + cache_read,
        "test_exit_code": test_res.returncode,
        "test_output_tail": (test_res.stdout + "\n" + test_res.stderr).strip()[-1000:],
        "git_diff_stat": git_stat.stdout.strip(),
        "git_status_short": git_status.stdout.strip(),
        "stderr_tail": stderr_out.strip()[-500:],
    }
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Phase 0 baseline tasks.")
    parser.add_argument("--tasks", nargs="+", default=["F3", "F4", "F5", "T1", "T2", "T3", "T5"])
    parser.add_argument("--conditions", nargs="+", default=["plain", "cgraphy"])
    parser.add_argument("--cap", type=int, default=12_000_000, help="Cache-inclusive token cap")
    args = parser.parse_args()

    cumulative_cache_inclusive = 0
    for tid in args.tasks:
        if tid not in TASKS:
            print(f"Unknown task: {tid}", file=sys.stderr)
            return 2
        task = TASKS[tid]
        for cond in args.conditions:
            if cumulative_cache_inclusive >= args.cap:
                print(f"STOP: cumulative cache-inclusive tokens {cumulative_cache_inclusive} >= cap {args.cap}")
                return 1
            print(f"=== Running {tid} ({cond}) ===", flush=True)
            summary = run_single(task, cond)
            cumulative_cache_inclusive += summary["cache_inclusive_tokens"]
            print(
                f"Done {tid} ({cond}): status={summary['status']} "
                f"total={summary['total_tokens']} cache_read={summary['cache_read_tokens']} "
                f"cache_incl={summary['cache_inclusive_tokens']} "
                f"test_rc={summary['test_exit_code']} cum={cumulative_cache_inclusive}",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
