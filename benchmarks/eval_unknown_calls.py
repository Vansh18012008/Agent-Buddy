#!/usr/bin/env python3
"""Break down 'unknown' call edges and measure caller fan-in distribution."""

from __future__ import annotations

import json
import os
import statistics
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from agent_buddy.indexer import CodeIndexer
from agent_buddy.store import GraphStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BENCH_REPOS = Path(os.environ.get("AGENT_BUDDY_BENCH_REPOS", str(PROJECT_ROOT.parent / "Agent_Agent-benchmarks" / "repos")))

BUILTINS_AND_TEST_HELPERS = frozenset(
    {
        "len", "isinstance", "issubclass", "hasattr", "setattr", "str", "int", "float", "bool",
        "list", "dict", "set", "tuple", "range", "enumerate", "zip", "sorted", "min", "max",
        "sum", "any", "all", "print", "repr", "type", "super", "next", "iter", "open", "round",
        "expect", "describe", "it", "test", "beforeEach", "afterEach", "vi", "jest",
        "Object", "Array", "Map", "Set", "Promise", "Math", "JSON", "Number", "String", "Boolean",
        "Error", "TypeError", "ValueError", "KeyError", "RuntimeError", "console",
    }
)


import re

def classify_unknown(target_raw: str) -> str:
    raw = (target_raw or "").strip()
    if not raw:
        return "dynamic_or_computed"
    # Static string-literal bracket member access like console['error'] or _0x27['has']
    if re.search(r"\[\s*['\"][^'\"]+['\"]\s*\]", raw) and "=>" not in raw:
        return "string_bracket_member"
    # Chained calls like `foo().bar` or `expect(x).toBe` have `(` before `.`
    if "(" in raw and "." in raw and "[" not in raw and "=>" not in raw:
        return "chained_member_call"
    if any(ch in raw for ch in ("[", "=>", "lambda")) or raw.startswith(("getattr(", "eval(", "exec(", "__import__(")):
        return "dynamic_or_computed"
    if "(" in raw:
        return "dynamic_or_computed"
    root_ident = raw.split(".")[0]
    if root_ident in BUILTINS_AND_TEST_HELPERS:
        return "builtin_or_test_api"
    if "." in raw:
        return "unresolved_member_call"
    return "unresolved_bare_call"


def analyze_repo(name: str, repo_path: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ab_unk_") as td:
        db = Path(td) / "graph.sqlite"
        CodeIndexer().index(repo_path, db, full=True)
        store = GraphStore(db, repo_id=name)
        try:
            unk_rows = store.conn.execute(
                "SELECT target_raw FROM edges WHERE kind = 'calls' AND confidence = 'unknown'"
            ).fetchall()
            cats = Counter(classify_unknown(r["target_raw"]) for r in unk_rows)

            fanin_rows = store.conn.execute(
                """
                SELECT target_id, COUNT(DISTINCT source_id) AS callers
                FROM edges
                WHERE kind = 'calls' AND confidence IN ('exact', 'heuristic') AND target_id IS NOT NULL
                GROUP BY target_id
                """
            ).fetchall()
            fanins = sorted(r["callers"] for r in fanin_rows)
            p95 = fanins[int(0.95 * (len(fanins) - 1))] if fanins else 0
            return {
                "repo": name,
                "unknown_calls_total": len(unk_rows),
                "unknown_breakdown": dict(cats),
                "known_called_symbols": len(fanins),
                "caller_fanin_median": statistics.median(fanins) if fanins else 0,
                "caller_fanin_p95": p95,
                "caller_fanin_max": max(fanins) if fanins else 0,
            }
        finally:
            store.close()


def main() -> int:
    targets = [
        ("Agent_Agent", PROJECT_ROOT),
        ("pallets/flask", BENCH_REPOS / "flask"),
        ("typescript-eslint", BENCH_REPOS / "typescript-eslint"),
    ]
    out: list[dict[str, Any]] = []
    for name, path in targets:
        if not path.exists():
            print(f"WARNING: skipping missing repo '{name}' at {path}", file=sys.stderr)
            continue
        out.append(analyze_repo(name, path))
    out_path = Path(__file__).resolve().parent / "unknown_calls_breakdown.json"
    out_path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
