#!/usr/bin/env python3
"""Collect scale, incremental-indexing, and retrieval metrics on large repositories."""

from __future__ import annotations

import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from agent_buddy.indexer import CodeIndexer
from agent_buddy.retrieval import ContextRetriever
from agent_buddy.store import GraphStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BENCH_REPOS = Path(os.environ.get("AGENT_BUDDY_BENCH_REPOS", str(PROJECT_ROOT.parent / "Agent_Agent-benchmarks" / "repos")))

REPOS: list[tuple[str, Path, list[str]]] = [
    (
        "Agent_Agent",
        PROJECT_ROOT,
        ["AsyncTaskScheduler run_all", "NoteManager refresh_note", "ContextRetriever get_context"],
    ),
    (
        "pallets/flask",
        BENCH_REPOS / "flask",
        ["url_for anchor", "send_file download_name", "get_flashed_messages", "make_response", "RequestContext push pop"],
    ),
    (
        "typescript-eslint",
        BENCH_REPOS / "typescript-eslint",
        ["ScopeManager BlockScope", "UsingDeclaration scope", "no-unused-vars satisfies", "import defer parse", "ImportExpression convert"],
    ),
]


def measure_repo(name: str, repo_root: Path, queries: list[str]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ab_scale_") as td:
        db_path = Path(td) / "graph.sqlite"
        indexer = CodeIndexer()

        # 1. Cold full index
        t0 = time.perf_counter()
        full_rep = indexer.index(repo_root, db_path, full=True)
        full_s = round(time.perf_counter() - t0, 3)
        db_mb = round(db_path.stat().st_size / (1024 * 1024), 3)

        # 2. Incremental no-op index
        t1 = time.perf_counter()
        noop_rep = indexer.index(repo_root, db_path, full=False)
        noop_ms = round((time.perf_counter() - t1) * 1000, 2)

        # 3. Graph stats & retrieval benchmarks
        store = GraphStore(db_path, repo_id=name)
        try:
            stats = store.stats()
            retriever = ContextRetriever(store, repo_root)
            query_metrics: list[dict[str, Any]] = []
            for q in queries:
                qt0 = time.perf_counter()
                ctx = retriever.get_context(q, budget=4000)
                q_ms = round((time.perf_counter() - qt0) * 1000, 2)
                query_metrics.append(
                    {
                        "query": q,
                        "latency_ms": q_ms,
                        "seed_count": ctx["seed_count"],
                        "signatures": len(ctx["signatures"]),
                        "related_tests": len(ctx["related_tests"]),
                        "code_snippets": len(ctx["code_snippets"]),
                        "used_tokens": ctx["used_tokens"],
                        "omitted_count": ctx["omitted_count"],
                    }
                )
        finally:
            store.close()

        latencies = [qm["latency_ms"] for qm in query_metrics]
        symbols_count = stats["nodes"].get("Symbol", 0)
        tests_count = stats["nodes"].get("Test", 0)
        total_edges = sum(e["count"] for e in stats["edges"])

        return {
            "repo": name,
            "files": full_rep.total_files_seen,
            "symbols": symbols_count,
            "tests": tests_count,
            "total_edges": total_edges,
            "files_with_syntax_errors": stats["files_with_syntax_errors"],
            "full_index_seconds": full_s,
            "files_per_second": round(full_rep.total_files_seen / max(0.001, full_s), 1),
            "symbols_per_second": round(symbols_count / max(0.001, full_s), 1),
            "noop_incremental_ms": noop_ms,
            "noop_skipped": noop_rep.skipped_unchanged,
            "db_size_mb": db_mb,
            "edges_breakdown": stats["edges"],
            "retrieval_median_ms": round(statistics.median(latencies), 2) if latencies else 0.0,
            "retrieval_max_ms": max(latencies) if latencies else 0.0,
            "queries": query_metrics,
        }


def main() -> int:
    results = []
    for name, path, qs in REPOS:
        if not path.exists():
            print(f"WARNING: skipping missing repo '{name}' at {path} (set AGENT_BUDDY_BENCH_REPOS to override)", file=sys.stderr)
            continue
        results.append(measure_repo(name, path, qs))
    out_path = Path(__file__).resolve().parent / "scale_metrics.json"
    out_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
