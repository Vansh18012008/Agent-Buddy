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
import concurrent.futures
import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from agent_buddy.docs_guard import check_docs, doc_sync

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


def evaluate_repo(
    repo_src: Path,
    *,
    max_commits: int = 30,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    name = repo_src.name
    base_info: dict[str, Any] = {"repo": name}
    if meta:
        base_info["full_name"] = meta.get("full_name", name)
        base_info["language"] = meta.get("lang", "Unknown")
        base_info["stars"] = meta.get("stars", 0)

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
            return {**base_info, "error": "no commits"}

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
            return {**base_info, "error": "no AGENTS.md or CLAUDE.md at baseline"}

        db_path = Path(td) / "graph.sqlite"
        lock_file = work / ".agent-buddy-lock.json"
        lock_payload = _build_implicit_lock(work, db_path)
        anchors_count = len(lock_payload["anchors"])
        if anchors_count == 0:
            return {
                **base_info,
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
        last_report_counts: dict[str, int] = {
            "fresh": anchors_count,
            "stale": 0,
            "check": 0,
            "deleted_target": 0,
        }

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
            **base_info,
            "docs": present_docs,
            "baseline_commit": base_commit[:10],
            "anchors_matched": anchors_count,
            "commits_evaluated": len(follow_commits),
            "doc_update_commits": doc_update_commits,
            "code_only_commits": code_commits,
            "silent_drift_commits": silent_drift_commits,
            "silent_drift_rate_pct": round(100.0 * silent_drift_commits / code_commits, 1)
            if code_commits
            else 0.0,
            "final_counts": last_report_counts,
            "sample_drift_events": drift_events[:5],
        }


def _summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    with_anchors = [r for r in results if r.get("anchors_matched", 0) > 0 and r.get("code_only_commits", 0) > 0]
    total_anchors = sum(r["anchors_matched"] for r in with_anchors)
    total_commits = sum(r["code_only_commits"] for r in with_anchors)
    total_drift_commits = sum(r["silent_drift_commits"] for r in with_anchors)
    repos_with_drift = sum(1 for r in with_anchors if r["silent_drift_commits"] > 0)
    stale_head = sum(r.get("final_counts", {}).get("stale", 0) for r in with_anchors)
    check_head = sum(r.get("final_counts", {}).get("check", 0) for r in with_anchors)
    deleted_head = sum(r.get("final_counts", {}).get("deleted_target", 0) for r in with_anchors)

    by_lang: dict[str, dict[str, int]] = {}
    for r in with_anchors:
        lang = r.get("language", "Unknown")
        b = by_lang.setdefault(
            lang,
            {"repos": 0, "repos_with_drift": 0, "anchors": 0, "code_commits": 0, "drift_commits": 0},
        )
        b["repos"] += 1
        b["repos_with_drift"] += 1 if r["silent_drift_commits"] > 0 else 0
        b["anchors"] += r["anchors_matched"]
        b["code_commits"] += r["code_only_commits"]
        b["drift_commits"] += r["silent_drift_commits"]

    return {
        "repos_scanned": len(results),
        "repos_with_anchors_and_history": len(with_anchors),
        "repos_with_silent_drift": repos_with_drift,
        "repos_with_silent_drift_pct": round(100.0 * repos_with_drift / len(with_anchors), 1)
        if with_anchors
        else 0.0,
        "total_anchors_matched": total_anchors,
        "total_code_only_commits": total_commits,
        "total_silent_drift_commits": total_drift_commits,
        "overall_commit_drift_pct": round(100.0 * total_drift_commits / total_commits, 1)
        if total_commits
        else 0.0,
        "final_head_findings": {
            "stale": stale_head,
            "check": check_head,
            "deleted_target": deleted_head,
        },
        "by_language": by_lang,
    }


def _worker(args: tuple[Path, int, dict[str, Any] | None]) -> dict[str, Any]:
    repo_src, max_commits, meta = args
    try:
        return evaluate_repo(repo_src, max_commits=max_commits, meta=meta)
    except Exception as exc:
        return {"repo": repo_src.name, "error": str(exc)}


def main() -> int:
    ap = argparse.ArgumentParser(description="Measure silent doc drift across real GitHub repos")
    ap.add_argument("repos", nargs="+", type=Path)
    ap.add_argument("--max-commits", type=int, default=30)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--meta-json", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    meta_by_name: dict[str, dict[str, Any]] = {}
    if args.meta_json and args.meta_json.exists():
        for m in json.loads(args.meta_json.read_text(encoding="utf-8")):
            slug = m["full_name"].replace("/", "__")
            meta_by_name[slug] = m
            meta_by_name[m["full_name"].split("/")[-1]] = m

    tasks = [(r, args.max_commits, meta_by_name.get(r.name)) for r in args.repos]
    if args.workers > 1 and len(tasks) > 1:
        with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as ex:
            results = list(ex.map(_worker, tasks))
    else:
        results = [_worker(t) for t in tasks]

    payload = {"summary": _summarize(results), "repos": results}
    text = json.dumps(payload, indent=2)
    print(json.dumps(payload["summary"], indent=2))
    if args.out is not None:
        args.out.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
