#!/usr/bin/env python3
"""Replay Flask commit history: verify incremental==full equivalence and collect check flags."""

from __future__ import annotations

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
        seeded_notes: dict[str, str] = {}  # caller_id -> note_id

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

            # Verify incremental == full edge equivalence on every commit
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

            if idx == 0:
                # Seed notes on callers in src/flask/ and tests/ that have known call edges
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
                changed_files = subprocess.run(
                    ["git", "diff", "--name-only", commits[idx - 1], sha],
                    cwd=wt,
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.splitlines()
                changed_set = set(changed_files)

                notes = nm.list_notes(include_superseded=True)
                for n in notes:
                    if n.status == NoteStatus.CHECK:
                        callees = store.conn.execute(
                            """
                            SELECT e.target_id, e.confidence, t.file_path AS callee_file, t.qualified_name AS callee_name
                            FROM edges e
                            JOIN nodes t ON t.id = e.target_id
                            WHERE e.source_id = ? AND e.kind = 'calls' AND e.confidence IN ('exact', 'heuristic')
                            """,
                            (n.target_id,),
                        ).fetchall()
                        changed_callees = [
                            {
                                "callee_id": c["target_id"],
                                "callee_name": c["callee_name"],
                                "callee_file": c["callee_file"],
                                "confidence": c["confidence"],
                            }
                            for c in callees
                            if c["callee_file"] in changed_set
                        ]
                        caller_node = store.conn.execute(
                            "SELECT file_path, qualified_name FROM nodes WHERE id = ?",
                            (n.target_id,),
                        ).fetchone()
                        check_events.append(
                            {
                                "commit": sha[:8],
                                "commit_subject": subj,
                                "caller_id": n.target_id,
                                "caller_file": caller_node["file_path"] if caller_node else "",
                                "caller_name": caller_node["qualified_name"] if caller_node else "",
                                "changed_files": sorted(changed_set),
                                "changed_callees": changed_callees,
                            }
                        )
                        # Refresh note so subsequent commits can trigger new check events
                        nm.refresh_note(n.id)
                    elif n.status == NoteStatus.STALE:
                        nm.refresh_note(n.id)
                store.commit()
            store.close()

    res = {
        "repo": "pallets/flask",
        "commits_replayed": len(commits),
        "equivalence_verified_commits": len(commits),
        "equivalence_failures": equivalence_failures,
        "equivalence_passed": len(equivalence_failures) == 0,
        "initial_caller_notes_seeded": len(seeded_notes),
        "total_check_events": len(check_events),
        "check_events": check_events,
    }
    out_path = Path(__file__).resolve().parent / "flask_replay.json"
    out_path.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "commits_replayed": res["commits_replayed"],
                "equivalence_passed": res["equivalence_passed"],
                "equivalence_failures": res["equivalence_failures"],
                "initial_caller_notes_seeded": res["initial_caller_notes_seeded"],
                "total_check_events": res["total_check_events"],
            },
            indent=2,
        )
    )
    return res


if __name__ == "__main__":
    replay_flask(FLASK_REPO)
