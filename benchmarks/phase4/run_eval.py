#!/usr/bin/env python3
"""Phase 4 evaluation runner for Agent Buddy (graph + memory over MCP)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from benchmarks.phase0.run_baseline import (
    EDIT_TOOLS,
    FLASK_PYTHON,
    TASKS as P0_TASKS,
    TaskSpec,
    build_env,
    prepare_worktree,
    run_cmd,
)

AGENT_BUDDY_PY = "/home/Vansh_1801/Desktop/Agent_Agent/.venv/bin/python"
RAW_DIR = Path(__file__).resolve().parent / "raw"

ALL_TASKS: dict[str, TaskSpec] = {
    "F1": TaskSpec(
        task_id="F1",
        repo_kind="flask",
        prompt=(
            "In Flask, add a regression test for `url_for` anchor encoding with a space "
            "and non-ASCII text, preserving the route and query. Change implementation only "
            "if the test reveals incorrect behavior."
        ),
        test_cmd=[str(FLASK_PYTHON), "-m", "pytest", "-q", "tests/test_helpers.py"],
    ),
    "F2": TaskSpec(
        task_id="F2",
        repo_kind="flask",
        prompt=(
            'In Flask, add a regression test for `send_file(io.BytesIO(b"payload"), '
            'as_attachment=True, download_name="report.txt")`. Assert the response body '
            "and that `Content-Disposition` is an attachment using `report.txt`. Change "
            "implementation only if the test reveals incorrect behavior."
        ),
        test_cmd=[str(FLASK_PYTHON), "-m", "pytest", "-q", "tests/test_helpers.py"],
    ),
    **P0_TASKS,
    "T4": TaskSpec(
        task_id="T4",
        repo_kind="ts",
        prompt=(
            "In typescript-eslint typescript-estree, add a public-parser regression test "
            "for `import.defer('./dependency')`. Assert the result is an `ImportExpression` "
            "with `phase: 'defer'`, the correct source literal, and correct source range. "
            "Change implementation only if the test reveals incorrect conversion."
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


def run_agent_buddy_task(task: TaskSpec, timeout_s: int = 600) -> dict[str, Any]:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    wt_path = prepare_worktree(task, "agent_buddy")
    env = build_env(task.repo_kind)
    db_path = wt_path / ".agent-buddy" / "graph.sqlite"

    t0 = time.monotonic()
    idx = run_cmd(
        [AGENT_BUDDY_PY, "-m", "agent_buddy.cli", "index", str(wt_path), "--db", str(db_path), "--full"],
        cwd=wt_path,
    )
    index_duration_s = round(time.monotonic() - t0, 3)
    if idx.returncode != 0:
        raise RuntimeError(f"agent-buddy index failed in {wt_path}: {idx.stderr}")

    run_cmd(["agy", "mcp", "remove", "agent-buddy"], cwd=wt_path)
    add = run_cmd(
        [
            "agy",
            "mcp",
            "add",
            "agent-buddy",
            AGENT_BUDDY_PY,
            "-m",
            "agent_buddy.cli",
            "serve",
            str(wt_path),
            "--db",
            str(db_path),
        ],
        cwd=wt_path,
    )
    if add.returncode != 0:
        raise RuntimeError(f"agy mcp add failed: {add.stderr}")

    jsonl_path = RAW_DIR / f"{task.task_id}_agent_buddy.jsonl"
    summary_path = RAW_DIR / f"{task.task_id}_agent_buddy.summary.json"

    start_wall = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    t_start = time.monotonic()
    first_edit_elapsed: float | None = None
    tokens_before_first_edit: int = 0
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
                jf.write(json.dumps({"elapsed_s": elapsed, "data": ev}) + "\n")

                if isinstance(ev, dict) and ev.get("event") == "step_update":
                    su = ev.get("step_update", {})
                    if first_edit_elapsed is None:
                        u = su.get("usage")
                        if isinstance(u, dict):
                            tokens_before_first_edit += int(u.get("total_tokens", 0) or 0)
                        if su.get("step_type") == "tool" and su.get("tool_name") in EDIT_TOOLS:
                            first_edit_elapsed = elapsed

                if isinstance(ev, dict) and ev.get("event") == "result":
                    result_obj = ev.get("result", {})

        stderr_out = proc.stderr.read() if proc.stderr else ""
        proc.wait()
    finally:
        run_cmd(["agy", "mcp", "remove", "agent-buddy"], cwd=wt_path)

    end_wall = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    test_res = run_cmd(task.test_cmd, cwd=wt_path / task.test_cwd_rel, env=env)
    git_stat = run_cmd(["git", "diff", "--stat"], cwd=wt_path)
    git_status = run_cmd(["git", "status", "--short"], cwd=wt_path)

    usage = result_obj.get("usage", {})
    total_tokens = int(usage.get("total_tokens", 0) or 0)
    cache_read = int(usage.get("cache_read_tokens", 0) or 0)

    summary = {
        "task_id": task.task_id,
        "repo_kind": task.repo_kind,
        "condition": "agent_buddy",
        "worktree": str(wt_path),
        "start_time": start_wall,
        "end_time": end_wall,
        "index_duration_s": index_duration_s,
        "conversation_id": result_obj.get("conversation_id"),
        "status": result_obj.get("status"),
        "exit_code": proc.returncode,
        "duration_seconds": result_obj.get("duration_seconds"),
        "time_to_first_edit_seconds": first_edit_elapsed,
        "tokens_before_first_edit": tokens_before_first_edit if first_edit_elapsed is not None else None,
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
    parser = argparse.ArgumentParser(description="Run Phase 4 Agent Buddy evaluation.")
    parser.add_argument("--tasks", nargs="+", default=["F1", "F2", "F3", "F4", "F5", "T1", "T2", "T3", "T4", "T5"])
    parser.add_argument("--cap", type=int, default=12_000_000, help="Cache-inclusive token cap")
    args = parser.parse_args()

    cum = 0
    for tid in args.tasks:
        if tid not in ALL_TASKS:
            print(f"Unknown task: {tid}", file=sys.stderr)
            return 2
        if cum >= args.cap:
            print(f"STOP: cumulative cache-inclusive tokens {cum} >= cap {args.cap}")
            return 1
        print(f"=== Running {tid} (agent_buddy) ===", flush=True)
        s = run_agent_buddy_task(ALL_TASKS[tid])
        cum += s["cache_inclusive_tokens"]
        print(
            f"Done {tid} (agent_buddy): status={s['status']} total={s['total_tokens']} "
            f"cache_read={s['cache_read_tokens']} cache_incl={s['cache_inclusive_tokens']} "
            f"ttfe={s['time_to_first_edit_seconds']}s test_rc={s['test_exit_code']} cum={cum}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
