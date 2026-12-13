#!/usr/bin/env python3
"""Evaluate silent documentation drift across real GitHub repos with AGENTS.md / CLAUDE.md.

For each repository:
1. Finds the latest commit that added or modified AGENTS.md / CLAUDE.md while leaving
   subsequent commits to evaluate (or falls back to the earliest commit in the clone).
2. Extracts unambiguous backticked symbol/file anchors via `doc_suggest` and locks their
   AST hashes + callee hashes at that baseline commit.
3. Walks forward commit-by-commit to HEAD:
   - If a commit edits AGENTS.md / CLAUDE.md, the baseline lockfile is refreshed.
   - Otherwise, `check_docs(..., implicit=True)` is run against the baseline lockfile.
   - Any commit introducing new `stale`, `deleted_target`, or `check` findings without
     updating the doc is counted as a silent-drift commit.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from agent_buddy.docs_guard import check_docs, doc_suggest, doc_sync

DOC_NAMES = ("AGENTS.md", "CLAUDE.md")


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout


def _changed_files(repo: Path, commit: str) -> list[str]:
    out = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", commit)
    return [line.strip() for line in out.splitlines() if line.strip()]


def _build_implicit_lock(work: Path, db_path: Path) -> dict[str, Any]:
    doc_sync(work, db_path, implicit=True)
    lock_file = work / ".agent-buddy-lock.json"
    if not lock_file.exists():
        return {"version": 1, "anchors": {}}
    return json.loads(lock_file.read_text(encoding="utf-8"))


def evaluate_repo(repo_src: Path, *, max_commits: int = 50) -> dict[str, Any]:
    name = repo_src.name
    with tempfile.TemporaryDirectory() as td:
        work = Path(td) / name
        subprocess.run(
            ["git", "clone", "--quiet", str(repo_src), str(work)],
            check=True,
            capture_output=True,
        )

        commits = [
            c.strip()
            for c in _git(work, "rev-list", "--reverse", "HEAD").splitlines()
            if c.strip()
        ]
        if not commits:
            return {"repo": name, "error": "no commits"}

        doc_commits: list[int] = []
        for idx, c in enumerate(commits):
            changed = set(_changed_files(work, c))
            if any(d in changed for d in DOC_NAMES):
                doc_commits.append(idx)

        start_idx = 0
        for idx in reversed(doc_commits):
            if len(commits) - 1 - idx >= 3:
                start_idx = idx
                break

        tail_commits = commits[start_idx : start_idx + max_commits + 1]
        base_commit = tail_commits[0]
        follow_commits = tail_commits[1:]

        _git(work, "checkout", "--quiet", base_commit)
        present_docs = [d for d in DOC_NAMES if (work / d).exists()]
        if not present_docs:
            return {"repo": name, "error": "no AGENTS.md or CLAUDE.md at baseline"}

        db_path = Path(td) / "graph.sqlite"
        lock_file = work / ".agent-buddy-lock.json"
        lock_payload = _build_implicit_lock(work, db_path)
        anchors_count = len(lock_payload["anchors"])
        if anchors_count == 0:
            return {
                "repo": name,
                "docs": present_docs,
                "baseline_commit": base_commit[:10],
                "anchors_matched": 0,
                "commits_evaluated": len(follow_commits),
                "note": "0 unambiguous symbol/file anchors matched in doc",
            }

        prev_drifted: set[str] = set()
        silent_drift_commits = 0
        doc_update_commits = 0
        drift_events: list[dict[str, Any]] = []
        last_report_counts: dict[str, int] = {"fresh": anchors_count, "stale": 0, "check": 0, "deleted_target": 0}

        for c in follow_commits:
            changed = set(_changed_files(work, c))
            doc_touched = any(d in changed for d in DOC_NAMES)
            if lock_file.exists():
                lock_file.unlink()
            _git(work, "checkout", "--quiet", c)

            if doc_touched:
                doc_update_commits += 1
                lock_payload = _build_implicit_lock(work, db_path)
                prev_drifted = set()
                continue

            lock_file.write_text(json.dumps(lock_payload, indent=2), encoding="utf-8")
            rep = check_docs(work, db_path, implicit=True)
            last_report_counts = dict(rep.counts)

            cur_drifted = {
                f"{f.anchor_key}:{f.status}"
                for f in rep.findings
                if f.status in {"stale", "deleted_target", "check"}
            }
            newly_drifted = cur_drifted - prev_drifted
            if newly_drifted:
                silent_drift_commits += 1
                subject = _git(work, "log", "-1", "--pretty=%s", c).strip()
                drift_events.append(
                    {
                        "commit": c[:10],
                        "subject": subject[:80],
                        "new_findings": sorted(newly_drifted)[:10],
                    }
                )
            prev_drifted = cur_drifted

        code_commits = len(follow_commits) - doc_update_commits
        return {
            "repo": name,
            "docs": present_docs,
            "baseline_commit": base_commit[:10],
            "anchors_matched": anchors_count,
            "commits_evaluated": len(follow_commits),
            "doc_update_commits": doc_update_commits,
            "code_only_commits": code_commits,
            "silent_drift_commits": silent_drift_commits,
            "silent_drift_rate_pct": round(100.0 * silent_drift_commits / code_commits, 1) if code_commits else 0.0,
            "final_counts": last_report_counts,
            "sample_drift_events": drift_events[:5],
        }


def main() -> int:
    ap = argparse.ArgumentParser(description="Measure silent doc drift across real GitHub repos")
    ap.add_argument("repos", nargs="+", type=Path)
    ap.add_argument("--max-commits", type=int, default=50)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    results = [evaluate_repo(r, max_commits=args.max_commits) for r in args.repos]
    payload = {"repos": results}
    text = json.dumps(payload, indent=2)
    print(text)
    if args.out is not None:
        args.out.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
