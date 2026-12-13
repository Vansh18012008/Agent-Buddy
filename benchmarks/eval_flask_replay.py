#!/usr/bin/env python3
"""Replay Flask commit history: verify incremental==full equivalence and collect check flags with callee diffs."""

from __future__ import annotations

import difflib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from agent_buddy.indexer import CodeIndexer
from agent_buddy.models import NoteStatus
from agent_buddy.notes import NoteManager
from agent_buddy.store import GraphStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BENCH_REPOS = Path(
    os.environ.get("AGENT_BUDDY_BENCH_REPOS", str(PROJECT_ROOT.parent / "Agent_Agent-benchmarks" / "repos"))
)
FLASK_REPO = BENCH_REPOS / "flask"


def _edge_set(db_path: Path) -> set[tuple[str, str, str | None, str, str]]:
    store = GraphStore(db_path, repo_id="eq")
    try:
        rows = store.conn.execute(
            "SELECT kind, source_id, target_id, confidence, target_raw FROM edges "
            "WHERE kind IN ('contains', 'imports', 'calls', 'tests')"
        ).fetchall()
        return {
            (r["kind"], r["source_id"], r["target_id"], r["confidence"], r["target_raw"])
            for r in rows
        }
    finally:
        store.close()


def _read_slice(wt: Path, rel_path: str, start_line: int | None, end_line: int | None) -> list[str]:
    if not rel_path or start_line is None or end_line is None:
        return []
    fp = wt / rel_path
    if not fp.exists():
        return []
    lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[max(0, start_line - 1) : min(len(lines), end_line)]


def _snapshot_symbols(store: GraphStore, wt: Path) -> dict[str, dict[str, Any]]:
    rows = store.conn.execute(
        "SELECT id, qualified_name, file_path, start_line, end_line, content_hash FROM nodes WHERE kind = 'Symbol'"
    ).fetchall()
    snap: dict[str, dict[str, Any]] = {}
    file_cache: dict[str, list[str]] = {}
    for r in rows:
        fp = r["file_path"]
        if fp not in file_cache:
            p = wt / fp
            file_cache[fp] = p.read_text(encoding="utf-8", errors="replace").splitlines() if p.exists() else []
        lines = file_cache[fp]
        s = r["start_line"]
        e = r["end_line"]
        snippet = lines[max(0, s - 1) : min(len(lines), e)] if (s is not None and e is not None) else []
        snap[r["id"]] = {
            "qualified_name": r["qualified_name"],
            "file_path": fp,
            "content_hash": r["content_hash"],
            "lines": snippet,
        }
    return snap


def replay_flask(repo_root: Path, max_commits: int = 100) -> dict[str, Any]:
    commits_res = subprocess.run(
        ["git", "rev-list", "--first-parent", "--reverse", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    commits = [c.strip() for c in commits_res.stdout.splitlines() if c.strip()][-max_commits:]
    if len(commits) < 2:
        raise RuntimeError(f"Expected >= 2 commits in {repo_root}, found {len(commits)}")

    with tempfile.TemporaryDirectory(prefix="ab_flask_replay_") as td:
        wt = Path(td) / "wt"
        inc_db = Path(td) / "inc.sqlite"
        subprocess.run(["git", "clone", "--quiet", str(repo_root), str(wt)], check=True)

        indexer = CodeIndexer()
        equivalence_failures: list[dict[str, Any]] = []
        check_events: list[dict[str, Any]] = []
        seeded_notes: dict[str, str] = {}
        prev_symbols: dict[str, dict[str, Any]] = {}
        prev_edges_by_caller: dict[str, list[tuple[str, str]]] = {}

        for idx, sha in enumerate(commits):
            subprocess.run(["git", "checkout", "--quiet", sha], cwd=wt, check=True)
            subj = subprocess.run(
                ["git", "log", "-1", "--format=%s", sha],
                cwd=wt,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()

            if idx == 0:
                indexer.index(wt, inc_db, full=True)
            else:
                indexer.index(wt, inc_db, full=False)

            full_db = Path(td) / f"full_{idx}.sqlite"
            indexer.index(wt, full_db, full=True)
            inc_edges = _edge_set(inc_db)
            full_edges = _edge_set(full_db)
            if inc_edges != full_edges:
                equivalence_failures.append(
                    {
                        "step": idx,
                        "commit": sha[:8],
                        "missing_in_inc": len(full_edges - inc_edges),
                        "extra_in_inc": len(inc_edges - full_edges),
                    }
                )
            full_db.unlink(missing_ok=True)

            store = GraphStore(inc_db, repo_id="flask_replay")
            nm = NoteManager(store)
            cur_symbols = _snapshot_symbols(store, wt)

            if idx == 0:
                caller_rows = store.conn.execute(
                    """
                    SELECT DISTINCT n.id, n.qualified_name
                    FROM nodes n
                    JOIN edges e ON e.source_id = n.id
                    WHERE n.kind = 'Symbol'
                      AND e.kind = 'calls'
                      AND e.confidence IN ('exact', 'heuristic')
                    ORDER BY n.file_path, n.start_line
                    """
                ).fetchall()
                for r in caller_rows:
                    note = nm.save_note(r["id"], f"Caller contract note for {r['qualified_name']}")
                    seeded_notes[r["id"]] = note.id
                store.commit()
            else:
                notes = nm.list_notes(include_superseded=True)
                for n in notes:
                    if n.status == NoteStatus.CHECK:
                        # Check both pre-commit and post-commit outgoing call edges whose target symbol hash actually changed
                        seen_callees: set[str] = set()
                        changed_callees: list[dict[str, Any]] = []
                        candidate_edges = list(prev_edges_by_caller.get(n.target_id, []))
                        for er in store.conn.execute(
                            "SELECT target_id, confidence FROM edges WHERE source_id = ? AND kind = 'calls' AND confidence IN ('exact', 'heuristic') AND target_id IS NOT NULL",
                            (n.target_id,),
                        ).fetchall():
                            candidate_edges.append((er["target_id"], er["confidence"]))

                        for tid, conf in candidate_edges:
                            if tid in seen_callees:
                                continue
                            seen_callees.add(tid)
                            old_info = prev_symbols.get(tid)
                            new_info = cur_symbols.get(tid)
                            if old_info is None:
                                continue
                            old_h = old_info["content_hash"]
                            new_h = new_info["content_hash"] if new_info else None
                            if old_h != new_h:
                                diff_lines = list(
                                    difflib.unified_diff(
                                        old_info["lines"],
                                        new_info["lines"] if new_info else [],
                                        fromfile=f"a/{old_info['file_path']}:{old_info['qualified_name']}",
                                        tofile=f"b/{new_info['file_path'] if new_info else 'DELETED'}",
                                        lineterm="",
                                    )
                                )
                                changed_callees.append(
                                    {
                                        "callee_id": tid,
                                        "callee_name": old_info["qualified_name"],
                                        "callee_file": old_info["file_path"],
                                        "confidence": conf,
                                        "diff": "\n".join(diff_lines[:80]),
                                    }
                                )

                        caller_info = cur_symbols.get(n.target_id) or prev_symbols.get(n.target_id)
                        check_events.append(
                            {
                                "commit": sha[:8],
                                "commit_subject": subj,
                                "caller_id": n.target_id,
                                "caller_file": caller_info["file_path"] if caller_info else "",
                                "caller_name": caller_info["qualified_name"] if caller_info else "",
                                "caller_code": "\n".join((caller_info["lines"] if caller_info else [])[:50]),
                                "changed_callees": changed_callees,
                            }
                        )
                        nm.refresh_note(n.id)
                    elif n.status == NoteStatus.STALE:
                        nm.refresh_note(n.id)
                store.commit()

            prev_symbols = cur_symbols
            prev_edges_by_caller = {}
            for er in store.conn.execute(
                "SELECT source_id, target_id, confidence FROM edges WHERE kind = 'calls' AND confidence IN ('exact', 'heuristic') AND target_id IS NOT NULL"
            ).fetchall():
                prev_edges_by_caller.setdefault(er["source_id"], []).append((er["target_id"], er["confidence"]))
            store.close()

    res = {
        "repo": "pallets/flask",
        "commits_replayed": len(commits),
        "equivalence_verified_commits": len(commits),
        "equivalence_failures": equivalence_failures,
        "equivalence_passed": len(equivalence_failures) == 0,
        "initial_caller_notes_seeded": len(seeded_notes),
        "total_check_events": len(check_events),
        "commits_with_check": len({e["commit"] for e in check_events}),
        "check_events": check_events,
    }
    out_path = Path(__file__).resolve().parent / "flask_replay.json"
    out_path.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "commits_replayed": res["commits_replayed"],
                "equivalence_passed": res["equivalence_passed"],
                "initial_caller_notes_seeded": res["initial_caller_notes_seeded"],
                "total_check_events": res["total_check_events"],
                "commits_with_check": res["commits_with_check"],
            },
            indent=2,
        )
    )
    return res


if __name__ == "__main__":
    replay_flask(FLASK_REPO)
