#!/usr/bin/env python3
"""Retrieval quality evaluation: Recall@budget and MRR across 1k/2k/4k/8k budgets.

Compares Agent Buddy's 2-hop Personalized PageRank against a graph-free
keyword-only baseline on the 10 frozen tasks (F1-F5, T1-T5).
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from benchmarks.phase4.run_eval import ALL_TASKS
from agent_buddy.indexer import CodeIndexer
from agent_buddy.models import NodeKind
from agent_buddy.retrieval import ContextRetriever, approx_tokens, tokenize_query
from agent_buddy.store import GraphStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BENCH_REPOS = Path(
    os.environ.get("AGENT_BUDDY_BENCH_REPOS", str(PROJECT_ROOT.parent / "Agent_Agent-benchmarks" / "repos"))
)
FLASK_REPO = BENCH_REPOS / "flask"
TS_REPO = BENCH_REPOS / "typescript-eslint"

GOLD_FILES: dict[str, set[str]] = {
    "F1": {"src/flask/helpers.py", "tests/test_helpers.py"},
    "F2": {"src/flask/helpers.py", "tests/test_helpers.py"},
    "F3": {"src/flask/helpers.py", "tests/test_basic.py"},
    "F4": {"src/flask/app.py", "tests/test_basic.py"},
    "F5": {"src/flask/ctx.py", "tests/test_reqctx.py"},
    "T1": {
        "packages/scope-manager/src/ScopeManager.ts",
        "packages/scope-manager/tests/eslint-scope/es6-block-scope.test.ts",
    },
    "T2": {
        "packages/scope-manager/src/ScopeManager.ts",
        "packages/scope-manager/tests/eslint-scope/es6-block-scope.test.ts",
    },
    "T3": {
        "packages/eslint-plugin/src/rules/no-unused-vars.ts",
        "packages/eslint-plugin/tests/rules/no-unused-vars/no-unused-vars.test.ts",
    },
    "T4": {
        "packages/typescript-estree/src/convert.ts",
        "packages/typescript-estree/tests/lib/parse.test.ts",
    },
    "T5": {
        "packages/typescript-estree/src/convert.ts",
        "packages/typescript-estree/tests/lib/parse.test.ts",
    },
}


def keyword_only_files(store: GraphStore, query: str, budget: int) -> list[str]:
    """Graph-free keyword baseline: rank symbols by token match only within budget."""
    tokens = tokenize_query(query)
    rows = store.conn.execute(
        "SELECT name, qualified_name, signature, file_path, start_line, end_line FROM nodes WHERE kind = ?",
        (NodeKind.SYMBOL.value,),
    ).fetchall()
    scored: list[tuple[float, dict[str, Any]]] = []
    for r in rows:
        hay = f"{r['name']} {r['qualified_name']}".lower()
        sig = (r["signature"] or "").lower()
        sc = 0.0
        for t in tokens:
            if t == r["name"].lower():
                sc += 4.0
            elif len(t) >= 3 and t in hay:
                sc += 2.0
            elif len(t) >= 3 and t in sig:
                sc += 1.0
        if sc > 0:
            scored.append((sc, dict(r)))
    scored.sort(key=lambda x: x[0], reverse=True)

    used = 0
    files: list[str] = []
    for _, sym in scored[:15]:
        cost = approx_tokens(f"{sym['file_path']} {sym['qualified_name']} {sym['signature'] or ''}")
        if used + cost > budget:
            break
        used += cost
        if sym["file_path"] not in files:
            files.append(sym["file_path"])
    return files


def ppr_files(retriever: ContextRetriever, query: str, budget: int) -> list[str]:
    ctx = retriever.get_context(query, budget=budget)
    files: list[str] = []
    for item in [*ctx["signatures"], *ctx["related_tests"], *ctx["code_snippets"]]:
        fp = item["file_path"]
        if fp not in files:
            files.append(fp)
    return files


def evaluate_repo(repo_kind: str, repo_path: Path, task_ids: list[str], budgets: list[int]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix=f"ab_ret_{repo_kind}_") as td:
        db = Path(td) / "graph.sqlite"
        CodeIndexer().index(repo_path, db, full=True)
        store = GraphStore(db, repo_id=repo_kind)
        ret = ContextRetriever(store, repo_path)

        out: dict[str, Any] = {}
        try:
            for b in budgets:
                ppr_recalls: list[float] = []
                kw_recalls: list[float] = []
                ppr_mrrs: list[float] = []
                kw_mrrs: list[float] = []

                for tid in task_ids:
                    prompt = ALL_TASKS[tid].prompt
                    gold = GOLD_FILES[tid]

                    pf = ppr_files(ret, prompt, b)
                    kf = keyword_only_files(store, prompt, b)

                    ppr_recalls.append(len(gold & set(pf)) / len(gold))
                    kw_recalls.append(len(gold & set(kf)) / len(gold))

                    p_rr = next((1.0 / (i + 1) for i, f in enumerate(pf) if f in gold), 0.0)
                    k_rr = next((1.0 / (i + 1) for i, f in enumerate(kf) if f in gold), 0.0)
                    ppr_mrrs.append(p_rr)
                    kw_mrrs.append(k_rr)

                out[str(b)] = {
                    "ppr_file_recall": round(sum(ppr_recalls) / len(ppr_recalls), 3),
                    "keyword_file_recall": round(sum(kw_recalls) / len(kw_recalls), 3),
                    "ppr_mrr": round(sum(ppr_mrrs) / len(ppr_mrrs), 3),
                    "keyword_mrr": round(sum(kw_mrrs) / len(kw_mrrs), 3),
                }
        finally:
            store.close()
        return out


def main() -> int:
    budgets = [1000, 2000, 4000, 8000]
    res: dict[str, Any] = {}
    if FLASK_REPO.exists():
        res["flask"] = evaluate_repo("flask", FLASK_REPO, ["F1", "F2", "F3", "F4", "F5"], budgets)
    if TS_REPO.exists():
        res["typescript_eslint"] = evaluate_repo("ts", TS_REPO, ["T1", "T2", "T3", "T4", "T5"], budgets)

    out_path = Path(__file__).resolve().parent / "retrieval_quality.json"
    out_path.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
