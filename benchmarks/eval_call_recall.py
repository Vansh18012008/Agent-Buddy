#!/usr/bin/env python3
"""Estimate internal caller-callee edge recall on pallets/flask against Python AST+MRO ground truth."""

from __future__ import annotations

import ast
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from agent_buddy.indexer import CodeIndexer
from agent_buddy.store import GraphStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BENCH_REPOS = Path(
    os.environ.get("AGENT_BUDDY_BENCH_REPOS", str(PROJECT_ROOT.parent / "Agent_Agent-benchmarks" / "repos"))
)
FLASK_REPO = BENCH_REPOS / "flask"


def _resolve_module_file(src_rel: str, module: str | None, level: int, files_by_mod: dict[str, str]) -> str | None:
    if level > 0:
        parts = Path(src_rel).with_suffix("").parts
        # e.g. src/flask/app.py -> ('src', 'flask', 'app'); package is parts[:-1]
        base = list(parts[:-level]) if level <= len(parts) else []
        if module:
            base.extend(module.split("."))
        mod_name = ".".join(p for p in base if p != "src")
        return files_by_mod.get(mod_name)
    if module:
        return files_by_mod.get(module)
    return None


def build_ast_ground_truth(repo_root: Path) -> dict[str, Any]:
    src_dir = repo_root / "src" / "flask"
    py_files = sorted(src_dir.rglob("*.py"))

    # Map module dotted name (e.g. 'flask.app', 'flask.sansio.app') -> rel_path
    files_by_mod: dict[str, str] = {}
    trees: dict[str, ast.AST] = {}
    # symbols[rel_path][qname] = sym_id
    symbols: dict[str, dict[str, str]] = {}
    # class_bases[sym_id] = list of base names
    class_bases: dict[str, list[str]] = {}
    # imports[rel_path][local_name] = (target_rel_path, target_name_or_None)
    imports: dict[str, dict[str, tuple[str, str | None]]] = {}

    for fp in py_files:
        rel = fp.relative_to(repo_root).as_posix()
        mod_parts = list(fp.relative_to(repo_root / "src").with_suffix("").parts)
        if mod_parts[-1] == "__init__":
            mod_parts = mod_parts[:-1]
        files_by_mod[".".join(mod_parts)] = rel
        tree = ast.parse(fp.read_text(encoding="utf-8", errors="replace"), filename=rel)
        trees[rel] = tree
        symbols[rel] = {}

        def _collect(node: ast.AST, scope: list[str]) -> None:
            for ch in ast.iter_child_nodes(node):
                if isinstance(ch, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    qname = ".".join([*scope, ch.name])
                    sid = f"sym:{rel}:{qname}"
                    symbols[rel].setdefault(qname, sid)
                    if isinstance(ch, ast.ClassDef):
                        bnames = []
                        for b in ch.bases:
                            if isinstance(b, ast.Name):
                                bnames.append(b.id)
                            elif isinstance(b, ast.Attribute):
                                bnames.append(b.attr)
                        class_bases[sid] = bnames
                    _collect(ch, [*scope, ch.name])

        _collect(tree, [])

    for rel, tree in trees.items():
        imp_map: dict[str, tuple[str, str | None]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                target_rel = _resolve_module_file(rel, node.module, node.level, files_by_mod)
                if target_rel:
                    for alias in node.names:
                        asname = alias.asname or alias.name
                        imp_map[asname] = (target_rel, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in files_by_mod:
                        asname = alias.asname or alias.name.split(".")[-1]
                        imp_map[asname] = (files_by_mod[alias.name], None)
        imports[rel] = imp_map

    def _resolve_class_method(rel: str, cls_name: str, method_name: str, seen: set[tuple[str, str]] | None = None) -> tuple[str | None, bool]:
        if seen is None:
            seen = set()
        if (rel, cls_name) in seen:
            return None, False
        seen.add((rel, cls_name))
        cand = f"{cls_name}.{method_name}"
        if cand in symbols.get(rel, {}):
            return symbols[rel][cand], False
        cls_sid = symbols.get(rel, {}).get(cls_name)
        if cls_sid:
            for bname in class_bases.get(cls_sid, []):
                if bname in symbols.get(rel, {}):
                    res, _ = _resolve_class_method(rel, bname, method_name, seen)
                    if res:
                        return res, True
                elif bname in imports.get(rel, {}):
                    t_rel, t_name = imports[rel][bname]
                    if t_name:
                        res, _ = _resolve_class_method(t_rel, t_name, method_name, seen)
                        if res:
                            return res, True
        return None, False

    gt_pairs: dict[tuple[str, str], str] = {}  # (caller_id, callee_id) -> category

    for rel, tree in trees.items():
        imp_map = imports[rel]

        def _visit(node: ast.AST, scope: list[str]) -> None:
            for ch in ast.iter_child_nodes(node):
                if isinstance(ch, ast.ClassDef):
                    _visit(ch, [*scope, ch.name])
                elif isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qname = ".".join([*scope, ch.name])
                    caller_id = symbols[rel].get(qname)
                    if caller_id:
                        for sub in ast.walk(ch):
                            if isinstance(sub, ast.Call):
                                f = sub.func
                                if isinstance(f, ast.Name):
                                    if f.id in symbols[rel]:
                                        gt_pairs[(caller_id, symbols[rel][f.id])] = "same_file_bare"
                                    elif f.id in imp_map:
                                        t_rel, t_name = imp_map[f.id]
                                        if t_name and t_name in symbols.get(t_rel, {}):
                                            gt_pairs[(caller_id, symbols[t_rel][t_name])] = "cross_file_import"
                                elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
                                    recv = f.value.id
                                    if recv in ("self", "cls") and len(scope) >= 1:
                                        tid, inherited = _resolve_class_method(rel, scope[-1], f.attr)
                                        if tid:
                                            cat = "inherited_self_method" if inherited else "same_class_self_method"
                                            gt_pairs[(caller_id, tid)] = cat
                                    elif recv in imp_map:
                                        t_rel, t_name = imp_map[recv]
                                        if t_name is None and f.attr in symbols.get(t_rel, {}):
                                            gt_pairs[(caller_id, symbols[t_rel][f.attr])] = "cross_file_module_attr"
                                        elif t_name and f"{t_name}.{f.attr}" in symbols.get(t_rel, {}):
                                            gt_pairs[(caller_id, symbols[t_rel][f"{t_name}.{f.attr}"])] = "cross_file_cls_attr"
                    _visit(ch, [*scope, ch.name])

        _visit(tree, [])

    return {"gt_pairs": gt_pairs}


def main() -> None:
    gt = build_ast_ground_truth(FLASK_REPO)["gt_pairs"]
    with tempfile.TemporaryDirectory(prefix="ab_recall_") as td:
        db = Path(td) / "flask.sqlite"
        CodeIndexer().index(FLASK_REPO, db, full=True)
        store = GraphStore(db, repo_id="flask_recall")
        ab_edges = {
            (r["source_id"], r["target_id"])
            for r in store.conn.execute(
                "SELECT source_id, target_id FROM edges WHERE kind = 'calls' AND confidence IN ('exact', 'heuristic') AND target_id IS NOT NULL"
            ).fetchall()
        }
        store.close()

    by_cat: dict[str, list[bool]] = {}
    for pair, cat in gt.items():
        by_cat.setdefault(cat, []).append(pair in ab_edges)

    cat_summary = {
        cat: {
            "total": len(hits),
            "found": sum(hits),
            "recall": round(sum(hits) / len(hits), 4) if hits else 0.0,
        }
        for cat, hits in sorted(by_cat.items())
    }
    total_gt = len(gt)
    total_found = sum(1 for p in gt if p in ab_edges)
    res = {
        "repo": "pallets/flask (src/flask/)",
        "ground_truth_internal_pairs": total_gt,
        "agent_buddy_found": total_found,
        "overall_recall": round(total_found / total_gt, 4) if total_gt else 0.0,
        "by_category": cat_summary,
    }
    out_path = Path(__file__).resolve().parent / "flask_call_recall.json"
    out_path.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
