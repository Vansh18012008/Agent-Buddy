#!/usr/bin/env python3
"""Phase 7b: Multi-task resumed-memory study on typescript-eslint (T1 and T5).

Pre-populates Session 1 notes and decisions on key scope-manager and
typescript-estree symbols, then runs T1 and T5 under `agent_buddy` MCP
for comparison against Phase 0 `plain` and Phase 4 cold `agent_buddy`.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from benchmarks.phase0.run_baseline import EDIT_TOOLS, TaskSpec, build_env, prepare_worktree, run_cmd
from benchmarks.phase4.run_eval import ALL_TASKS
from agent_buddy.notes import NoteManager
from agent_buddy.store import GraphStore

AGENT_BUDDY_PY = "/home/Vansh_1801/Desktop/Agent_Agent/.venv/bin/python"
RAW_DIR = Path(__file__).resolve().parent / "raw"

SEED_NOTES: dict[str, list[tuple[str, str]]] = {
    "T1": [
        ("ScopeManager", "Entry point for scope analysis; acquires BlockScope for nested blocks."),
        ("BlockScope", "Owns block-scoped lexical bindings (let/const/using) inside nested blocks."),
        ("es6-block-scope", "Existing scope-manager tests in packages/scope-manager/tests/eslint-scope/es6-block-scope.test.ts."),
    ],
    "T5": [
        ("parse", "Public parser in packages/typescript-estree/src/parser.ts; tests live in packages/typescript-estree/tests/lib/parse.test.ts."),
        ("convert", "AST converter in packages/typescript-estree/src/convert.ts; maps TS ImportDeclaration phase='defer'."),
    ],
}


def seed_session_notes(db_path: Path, task_id: str) -> int:
    store = GraphStore(db_path, repo_id="typescript-eslint")
    nm = NoteManager(store)
    count = 0
    try:
        for query, note_text in SEED_NOTES.get(task_id, []):
            matches = store.find_symbols(query, limit=3)
            for m in matches:
                if m["kind"] in {"File", "Symbol"}:
                    nm.save_note(m["id"], note_text, agent_name="session-1", session_id="s1")
                    count += 1
                    break
    finally:
        store.close()
    return count


def run_ts_resumed_task(task: TaskSpec, timeout_s: int = 600) -> dict[str, Any]:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    wt_path = prepare_worktree(task, "resumed_buddy")
    env = build_env("ts")
    db_path = wt_path / ".agent-buddy" / "graph.sqlite"

    t0 = time.monotonic()
    idx = run_cmd(
        [AGENT_BUDDY_PY, "-m", "agent_buddy.cli", "index", str(wt_path), "--db", str(db_path), "--full"],
        cwd=wt_path,
    )
    index_duration_s = round(time.monotonic() - t0, 3)
    if idx.returncode != 0:
        raise RuntimeError(f"index failed: {idx.stderr}")

    seeded_notes = seed_session_notes(db_path, task.task_id)

    run_cmd(["agy", "mcp", "remove", "agent-buddy"], cwd=wt_path)
    add = run_cmd(
        [
            "agy", "mcp", "add", "agent-buddy",
            AGENT_BUDDY_PY, "-m", "agent_buddy.cli", "serve", str(wt_path), "--db", str(db_path),
        ],
        cwd=wt_path,
    )
    if add.returncode != 0:
        raise RuntimeError(f"agy mcp add failed: {add.stderr}")

    jsonl_path = RAW_DIR / f"{task.task_id}_resumed_buddy.jsonl"
    summary_path = RAW_DIR / f"{task.task_id}_resumed_buddy.summary.json"
    t_start = time.monotonic()
    first_edit_elapsed: float | None = None
    tokens_before_first_edit = 0
    result_obj: dict[str, Any] = {}

    cmd = [
        "agy", "-p", task.prompt,
        "--output-format", "stream-json",
        "--dangerously-skip-permissions",
        "--print-timeout", f"{timeout_s}s",
    ]

    try:
        proc = subprocess.Popen(cmd, cwd=wt_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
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
        proc.wait()
    finally:
        run_cmd(["agy", "mcp", "remove", "agent-buddy"], cwd=wt_path)

    test_res = run_cmd(task.test_cmd, cwd=wt_path / task.test_cwd_rel, env=env)
    usage = result_obj.get("usage", {})
    total_tokens = int(usage.get("total_tokens", 0) or 0)
    cache_read = int(usage.get("cache_read_tokens", 0) or 0)

    summary = {
        "task_id": task.task_id,
        "condition": "resumed_agent_buddy",
        "seeded_notes": seeded_notes,
        "index_duration_s": index_duration_s,
        "status": result_obj.get("status"),
        "duration_seconds": result_obj.get("duration_seconds"),
        "time_to_first_edit_seconds": first_edit_elapsed,
        "tokens_before_first_edit": tokens_before_first_edit if first_edit_elapsed is not None else None,
        "total_tokens": total_tokens,
        "cache_read_tokens": cache_read,
        "cache_inclusive_tokens": total_tokens + cache_read,
        "test_exit_code": test_res.returncode,
    }
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Phase 7b TS resumed-memory study.")
    parser.add_argument("--tasks", nargs="+", default=["T1", "T5"])
    args = parser.parse_args()
    for tid in args.tasks:
        print(f"=== Running {tid} (resumed_agent_buddy) ===", flush=True)
        s = run_ts_resumed_task(ALL_TASKS[tid])
        print(json.dumps(s), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
