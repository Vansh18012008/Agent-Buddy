#!/usr/bin/env python3
"""Collect scale, incremental-indexing, and retrieval metrics on large repositories."""

from __future__ import annotations

import json
import math
import os
import random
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


def measure_repo(name: str, repo_root: Path, queries: list[str], repeats: int = 3) -> dict[str, Any]:
    full_times: list[float] = []
    noop_times: list[float] = []
    one_change_times: list[float] = []
    structural_times: list[float] = []
    structural_symbol = ""
    structural_call_sites = 0
    stats: dict[str, Any] = {}
    query_metrics: list[dict[str, Any]] = []
    full_rep = None
    noop_rep = None
    db_mb = 0.0

    for rep_idx in range(repeats):
        with tempfile.TemporaryDirectory(prefix="ab_scale_") as td:
            db_path = Path(td) / "graph.sqlite"
            indexer = CodeIndexer()

            t0 = time.perf_counter()
            full_rep = indexer.index(repo_root, db_path, full=True)
            full_times.append(round(time.perf_counter() - t0, 3))
            db_mb = round(db_path.stat().st_size / (1024 * 1024), 3)

            t1 = time.perf_counter()
            noop_rep = indexer.index(repo_root, db_path, full=False)
            noop_times.append(round((time.perf_counter() - t1) * 1000, 2))

            # Measure 1-file-changed incremental re-index across up to 30 sampled files on last repeat
            if rep_idx == repeats - 1:
                s_tmp = GraphStore(db_path, repo_id=name)
                all_files = [
                    r["file_path"]
                    for r in s_tmp.conn.execute("SELECT file_path FROM files ORDER BY file_path").fetchall()
                ]
                s_tmp.close()
                sampled = random.Random(42).sample(all_files, min(30, len(all_files)))
                for fpath in sampled:
                    s_tmp = GraphStore(db_path, repo_id=name)
                    s_tmp.conn.execute(
                        "UPDATE files SET content_hash = 'dirty', mtime_ns = 0 WHERE file_path = ?",
                        (fpath,),
                    )
                    s_tmp.conn.commit()
                    s_tmp.close()
                    t2 = time.perf_counter()
                    indexer.index(repo_root, db_path, full=False)
                    one_change_times.append(round((time.perf_counter() - t2) * 1000, 2))

                # Measure worst-case structural edit (remove/re-add highest-fan-in symbol name)
                s_tmp = GraphStore(db_path, repo_id=name)
                top_row = s_tmp.conn.execute(
                    """
                    SELECT n.id, n.name, n.file_path, cs.cnt
                    FROM nodes n
                    JOIN (
                        SELECT short_name, COUNT(*) AS cnt
                        FROM call_sites
                        WHERE short_name != ''
                        GROUP BY short_name
                    ) cs ON cs.short_name = n.name
                    WHERE n.kind = 'Symbol'
                    ORDER BY cs.cnt DESC
                    LIMIT 1
                    """
                ).fetchone()
                s_tmp.close()
                if top_row is not None:
                    structural_symbol = str(top_row["name"])
                    structural_call_sites = int(top_row["cnt"])
                    target_sym_id = str(top_row["id"])
                    target_fpath = str(top_row["file_path"])
                    for _ in range(3):
                        s_tmp = GraphStore(db_path, repo_id=name)
                        s_tmp.conn.execute("DELETE FROM nodes WHERE id = ?", (target_sym_id,))
                        s_tmp.conn.execute(
                            "UPDATE files SET content_hash = 'dirty', mtime_ns = 0 WHERE file_path = ?",
                            (target_fpath,),
                        )
                        s_tmp.conn.commit()
                        s_tmp.close()
                        t3 = time.perf_counter()
                        indexer.index(repo_root, db_path, full=False)
                        structural_times.append(round((time.perf_counter() - t3) * 1000, 2))

            if rep_idx == repeats - 1:
                store = GraphStore(db_path, repo_id=name)
                try:
                    stats = store.stats()
                    retriever = ContextRetriever(store, repo_root)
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

    assert full_rep is not None and noop_rep is not None
    full_s = round(statistics.median(full_times), 3)
    noop_ms = round(statistics.median(noop_times), 2)
    sorted_one = sorted(one_change_times)
    one_p50_ms = round(statistics.median(sorted_one), 2) if sorted_one else 0.0
    one_p95_ms = (
        sorted_one[max(0, math.ceil(0.95 * len(sorted_one)) - 1)] if sorted_one else 0.0
    )
    one_max_ms = max(sorted_one) if sorted_one else 0.0
    latencies = [qm["latency_ms"] for qm in query_metrics]
    symbols_count = stats["nodes"].get("Symbol", 0)
    tests_count = stats["nodes"].get("Test", 0)
    total_edges = sum(e["count"] for e in stats["edges"])

    return {
        "repo": name,
        "repeats": repeats,
        "files": full_rep.total_files_seen,
        "symbols": symbols_count,
        "tests": tests_count,
        "total_edges": total_edges,
        "files_with_syntax_errors": stats["files_with_syntax_errors"],
        "full_index_seconds": full_s,
        "full_index_all_runs": full_times,
        "files_per_second": round(full_rep.total_files_seen / max(0.001, full_s), 1),
        "symbols_per_second": round(symbols_count / max(0.001, full_s), 1),
        "noop_incremental_ms": noop_ms,
        "one_file_changed_ms": one_p50_ms,
        "one_file_p50_ms": one_p50_ms,
        "one_file_p95_ms": one_p95_ms,
        "one_file_max_ms": one_max_ms,
        "one_file_sample_count": len(sorted_one),
        "structural_edit_symbol": structural_symbol,
        "structural_edit_call_sites": structural_call_sites,
        "structural_edit_median_ms": round(statistics.median(structural_times), 2) if structural_times else 0.0,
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
