#!/usr/bin/env python3
"""Replay real git history on Agent_Agent to measure staleness & caller-check rates."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from agent_buddy.indexer import CodeIndexer
from agent_buddy.models import NoteStatus
from agent_buddy.notes import NoteManager
from agent_buddy.store import GraphStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def replay_git_history(repo_root: Path, max_commits: int = 15) -> dict[str, Any]:
    commits_res = subprocess.run(
        ["git", "rev-list", "--reverse", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    commits = [c.strip() for c in commits_res.stdout.splitlines() if c.strip()][-max_commits:]

    with tempfile.TemporaryDirectory(prefix="ab_git_replay_") as td:
        wt = Path(td) / "wt"
        db = Path(td) / "graph.sqlite"
        subprocess.run(["git", "clone", "--quiet", str(repo_root), str(wt)], check=True)

        indexer = CodeIndexer()
        seeded = False
        total_notes = 0
        history: list[dict[str, Any]] = []

        for sha in commits:
            subprocess.run(["git", "checkout", "--quiet", sha], cwd=wt, check=True)
            rep = indexer.index(wt, db, full=False)
            store = GraphStore(db, repo_id="replay")
            nm = NoteManager(store)

            if not seeded and rep.total_files_seen > 0:
                # Attach notes to up to 20 initial symbols
                syms = store.conn.execute(
                    "SELECT id, qualified_name FROM nodes WHERE kind = 'Symbol' ORDER BY file_path, start_line LIMIT 20"
                ).fetchall()
                for s in syms:
                    nm.save_note(s["id"], f"Initial note for {s['qualified_name']}")
                total_notes = len(syms)
                seeded = True

            if seeded:
                notes = nm.list_notes(include_superseded=True)
                counts = {st.value: 0 for st in NoteStatus}
                for n in notes:
                    counts[n.status.value] = counts.get(n.status.value, 0) + 1
                history.append(
                    {
                        "commit": sha[:7],
                        "files_seen": rep.total_files_seen,
                        "parsed": rep.parsed_files,
                        "fresh": counts["fresh"],
                        "stale": counts["stale"],
                        "check": counts["check"],
                        "deleted_target": counts["deleted_target"],
                    }
                )
            store.close()

    res = {
        "commits_replayed": len(commits),
        "initial_notes_seeded": total_notes,
        "final_state": history[-1] if history else {},
        "timeline": history,
    }
    out_path = Path(__file__).resolve().parent / "git_history_staleness.json"
    out_path.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"commits_replayed": len(commits), "initial_notes_seeded": total_notes, "final_state": res["final_state"]}, indent=2))
    return res


if __name__ == "__main__":
    replay_git_history(PROJECT_ROOT)
