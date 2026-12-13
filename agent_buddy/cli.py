"""Command-line interface for Agent Buddy code graph indexer."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent_buddy.config import load_config
from agent_buddy.docs_guard import (
    check_docs,
    doc_coverage,
    doc_fix,
    doc_suggest,
    doc_sync,
    format_coverage,
    format_report,
)
from agent_buddy.indexer import CodeIndexer
from agent_buddy.mcp_server import serve_stdio
from agent_buddy.models import NoteStatus
from agent_buddy.notes import NoteManager
from agent_buddy.retrieval import ContextRetriever
from agent_buddy.store import GraphStore
from agent_buddy.viewer import serve_viewer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-buddy", description="Multi-language code graph CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_idx = sub.add_parser("index", help="Index a repository into SQLite.")
    p_idx.add_argument("repo", type=Path, help="Repository root path")
    p_idx.add_argument("--db", type=Path, default=None, help="SQLite DB path")
    p_idx.add_argument("--full", action="store_true", help="Force full re-index")
    p_idx.add_argument("--exclude", nargs="*", default=[], help="Additional directory names to exclude")

    p_stats = sub.add_parser("stats", help="Show graph statistics.")
    p_stats.add_argument("db", type=Path, help="SQLite DB path")

    p_insp = sub.add_parser("inspect", help="Inspect nodes and edges for a file or symbol query.")
    p_insp.add_argument("db", type=Path, help="SQLite DB path")
    p_insp.add_argument("--file", dest="file_path", default=None, help="Relative file path to inspect")
    p_insp.add_argument("--symbol", dest="symbol_query", default=None, help="Symbol name/qname query")

    p_ns = sub.add_parser("note-save", help="Save a fresh note on a File or Symbol node.")
    p_ns.add_argument("db", type=Path, help="SQLite DB path")
    p_ns.add_argument("target_id", help="Target File or Symbol node ID")
    p_ns.add_argument("text", help="Note text")
    p_ns.add_argument("--agent", default=None, help="Agent name")
    p_ns.add_argument("--session", default=None, help="Session ID")

    p_nl = sub.add_parser("note-list", help="List notes with optional filters.")
    p_nl.add_argument("db", type=Path, help="SQLite DB path")
    p_nl.add_argument("--target", default=None, help="Filter by target_id")
    p_nl.add_argument(
        "--status",
        default=None,
        choices=[s.value for s in NoteStatus],
        help="Filter by status",
    )
    p_nl.add_argument("--include-superseded", action="store_true", help="Include superseded notes")

    p_nr = sub.add_parser("note-refresh", help="Refresh a note to the target's current hash.")
    p_nr.add_argument("db", type=Path, help="SQLite DB path")
    p_nr.add_argument("note_id", help="Note ID")
    p_nr.add_argument("--text", default=None, help="Optional updated text")

    p_nsup = sub.add_parser("note-supersede", help="Supersede an existing note with a new one.")
    p_nsup.add_argument("db", type=Path, help="SQLite DB path")
    p_nsup.add_argument("old_note_id", help="Existing Note ID")
    p_nsup.add_argument("new_text", help="Replacement note text")
    p_nsup.add_argument("--agent", default=None, help="Agent name")
    p_nsup.add_argument("--session", default=None, help="Session ID")

    p_ds = sub.add_parser("decision-save", help="Save a Decision constraining a File or Symbol.")
    p_ds.add_argument("db", type=Path, help="SQLite DB path")
    p_ds.add_argument("target_id", help="Target File or Symbol node ID")
    p_ds.add_argument("choice", help="Decision choice")
    p_ds.add_argument("rationale", help="Decision rationale")
    p_ds.add_argument("--agent", default=None, help="Agent name")
    p_ds.add_argument("--session", default=None, help="Session ID")

    p_dl = sub.add_parser("decision-list", help="List decisions.")
    p_dl.add_argument("db", type=Path, help="SQLite DB path")
    p_dl.add_argument("--target", default=None, help="Filter by target_id")

    p_ctx = sub.add_parser("context", help="Retrieve budget-limited task context without MCP.")
    p_ctx.add_argument("repo", type=Path, help="Repository root path")
    p_ctx.add_argument("task", help="Task description")
    p_ctx.add_argument("--db", type=Path, default=None, help="SQLite DB path")
    p_ctx.add_argument("--budget", type=int, default=None, help="Approximate token budget (defaults to config)")
    p_ctx.add_argument("--auto-reindex", action="store_true", help="Incrementally re-index before retrieving context")
    p_ctx.add_argument("--force", action="store_true", help="Force graph retrieval even on small cold-start repos")

    p_srv = sub.add_parser("serve", help="Run the stdio MCP server for a repository.")
    p_srv.add_argument("repo", type=Path, help="Repository root path")
    p_srv.add_argument("--db", type=Path, default=None, help="SQLite DB path")

    p_view = sub.add_parser("view", help="Serve the local HTTP graph viewer.")
    p_view.add_argument("db", type=Path, help="SQLite DB path")
    p_view.add_argument("--host", default="127.0.0.1", help="Bind host")
    p_view.add_argument("--port", type=int, default=8765, help="Bind port")

    p_dsync = sub.add_parser("doc-sync", help="Index repo and write/update .agent-buddy-lock.json.")
    p_dsync.add_argument("repo", type=Path, help="Repository root path")
    p_dsync.add_argument("--db", type=Path, default=None, help="SQLite DB path")
    p_dsync.add_argument("--implicit", action="store_true", help="Also lock unambiguous backticked symbols without HTML comments")

    p_cdocs = sub.add_parser("check-docs", help="Check anchored docs (CLAUDE.md, AGENTS.md) for staleness.")
    p_cdocs.add_argument("repo", type=Path, help="Repository root path")
    p_cdocs.add_argument("--db", type=Path, default=None, help="SQLite DB path")
    p_cdocs.add_argument("--base", dest="base_ref", default=None, help="Git base ref for PR diff checks (e.g., origin/main)")
    p_cdocs.add_argument("--format", dest="fmt", choices=["text", "json", "github"], default="text", help="Output format")
    p_cdocs.add_argument("--strict", action="store_true", help="Exit 1 on caller check warnings too")
    p_cdocs.add_argument("--implicit", action="store_true", help="Also check unambiguous backticked symbols without HTML comments")

    p_dsugg = sub.add_parser("doc-suggest", help="Suggest <!-- agent-buddy: ... --> anchors for markdown docs.")
    p_dsugg.add_argument("repo", type=Path, help="Repository root path")
    p_dsugg.add_argument("--db", type=Path, default=None, help="SQLite DB path")
    p_dsugg.add_argument("--apply", action="store_true", help="Automatically insert suggested anchor comments into markdown files")
    p_dsugg.add_argument("--dry-run", action="store_true", help="Preview anchor insertions as a unified diff without writing")

    p_dfix = sub.add_parser("doc-fix", help="Rewrite moved symbol anchors in markdown docs and re-sync lockfile.")
    p_dfix.add_argument("repo", type=Path, help="Repository root path")
    p_dfix.add_argument("--db", type=Path, default=None, help="SQLite DB path")
    p_dfix.add_argument("--dry-run", action="store_true", help="Preview anchor rewrites without writing")

    p_dcov = sub.add_parser("doc-coverage", help="Report doc coverage and top undocumented high-fan-in symbols.")
    p_dcov.add_argument("repo", type=Path, help="Repository root path")
    p_dcov.add_argument("--db", type=Path, default=None, help="SQLite DB path")
    p_dcov.add_argument("--top", type=int, default=10, help="Number of blind-spot symbols to show")
    p_dcov.add_argument("--implicit", action="store_true", help="Count unambiguous backticked symbols as covered")
    p_dcov.add_argument("--format", dest="fmt", choices=["text", "json"], default="text", help="Output format")

    p_hook = sub.add_parser("install-hook", help="Install a .git/hooks/pre-push hook running check-docs.")
    p_hook.add_argument("repo", type=Path, help="Repository root path")
    p_hook.add_argument("--strict", action="store_true", help="Pass --strict to check-docs in the hook")
    p_hook.add_argument("--force", action="store_true", help="Overwrite an existing non-Agent-Buddy pre-push hook")

    args = parser.parse_args(argv)

    if args.command == "index":
        repo_root = args.repo.resolve()
        cfg = load_config(repo_root)
        db_path = cfg.resolve_db_path(repo_root, args.db)
        excludes = [*cfg.exclude_dirs, *args.exclude]
        indexer = CodeIndexer(exclude_dirs=excludes)
        report = indexer.index(repo_root=repo_root, db_path=db_path, full=args.full)
        print(json.dumps(report.__dict__, indent=2))
        return 0

    if args.command == "doc-sync":
        res = doc_sync(repo_root=args.repo, db_path=args.db, implicit=args.implicit)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "check-docs":
        rep = check_docs(
            repo_root=args.repo,
            db_path=args.db,
            base_ref=args.base_ref,
            strict=True if args.strict else None,
            implicit=args.implicit,
        )
        print(format_report(rep, fmt=args.fmt))
        return rep.exit_code

    if args.command == "doc-suggest":
        suggs = doc_suggest(
            repo_root=args.repo,
            db_path=args.db,
            apply=args.apply,
            dry_run=args.dry_run,
        )
        if args.dry_run and isinstance(suggs, dict) and suggs.get("diff"):
            print(suggs["diff"])
        else:
            print(json.dumps(suggs, indent=2))
        return 0

    if args.command == "doc-fix":
        res = doc_fix(repo_root=args.repo, db_path=args.db, dry_run=args.dry_run)
        if args.dry_run and res.get("diff"):
            print(res["diff"])
        else:
            print(json.dumps(res, indent=2))
        return 0

    if args.command == "doc-coverage":
        cov = doc_coverage(
            repo_root=args.repo,
            db_path=args.db,
            top=args.top,
            implicit=args.implicit,
        )
        print(format_coverage(cov, fmt=args.fmt))
        return 0

    if args.command == "install-hook":
        import subprocess

        repo_root = args.repo.resolve()
        if not repo_root.is_dir():
            print(f"Repository directory not found: {repo_root}", file=sys.stderr)
            return 2
        gp = subprocess.run(
            ["git", "rev-parse", "--git-path", "hooks/pre-push"],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
        if gp.returncode != 0 or not gp.stdout.strip():
            print(f"Not a git repository: {repo_root}", file=sys.stderr)
            return 2
        raw_hook = Path(gp.stdout.strip())
        hook_path = raw_hook if raw_hook.is_absolute() else (repo_root / raw_hook)
        hook_path.parent.mkdir(parents=True, exist_ok=True)
        if hook_path.exists() and not args.force:
            existing = hook_path.read_text(encoding="utf-8", errors="replace")
            if "# agent-buddy-hook" not in existing:
                print(
                    f"Refusing to overwrite existing hook at {hook_path}; pass --force to overwrite.",
                    file=sys.stderr,
                )
                return 2
        strict_flag = " --strict" if args.strict else ""
        hook_path.write_text(
            "#!/usr/bin/env bash\n"
            "# agent-buddy-hook\n"
            "set -euo pipefail\n"
            'TOPLEVEL="$(git rev-parse --show-toplevel)"\n'
            f'"{sys.executable}" -m agent_buddy.cli check-docs "$TOPLEVEL"{strict_flag}\n',
            encoding="utf-8",
        )
        hook_path.chmod(0o755)
        print(f"Installed pre-push hook at {hook_path}")
        return 0

    if args.command == "stats":
        try:
            store = GraphStore(args.db.resolve(), repo_id="inspect", read_only=True)
        except FileNotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        try:
            print(json.dumps(store.stats(), indent=2))
        finally:
            store.close()
        return 0

    if args.command == "serve":
        serve_stdio(repo_root=args.repo, db_path=args.db)
        return 0

    if args.command == "view":
        try:
            serve_viewer(db_path=args.db, host=args.host, port=args.port)
        except FileNotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return 0

    if args.command == "context":
        repo_root = args.repo.resolve()
        cfg = load_config(repo_root)
        db_path = cfg.resolve_db_path(repo_root, args.db)
        budget = args.budget if args.budget is not None else cfg.context_budget
        if not db_path.exists():
            CodeIndexer(exclude_dirs=cfg.exclude_dirs).index(repo_root=repo_root, db_path=db_path, full=True)
        store = GraphStore(db_path, repo_id=repo_root.name, read_only=not args.auto_reindex)
        try:
            retriever = ContextRetriever(store, repo_root)
            if not args.force:
                bypass, reason = retriever.should_bypass(cfg.min_files_for_graph)
                if bypass:
                    print(json.dumps({"task": args.task, "bypassed": True, "reason": reason, "fallback_guidance": reason}, indent=2))
                    return 0
            if args.auto_reindex:
                store.close()
                CodeIndexer(exclude_dirs=cfg.exclude_dirs).index(repo_root=repo_root, db_path=db_path, full=False)
                store = GraphStore(db_path, repo_id=repo_root.name, read_only=True)
                retriever = ContextRetriever(store, repo_root)
            ctx = retriever.get_context(args.task, budget=budget)
            print(json.dumps(ctx, indent=2))
        finally:
            store.close()
        return 0

    if args.command == "inspect":
        try:
            store = GraphStore(args.db.resolve(), repo_id="inspect", read_only=True)
        except FileNotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        try:
            if args.file_path:
                print(json.dumps(store.inspect_file(args.file_path), indent=2))
            elif args.symbol_query:
                print(json.dumps(store.find_symbols(args.symbol_query), indent=2))
            else:
                print("Provide --file or --symbol", file=sys.stderr)
                return 2
        finally:
            store.close()
        return 0

    is_ro = args.command in {"note-list", "decision-list"}
    db_resolved = args.db.resolve()
    if not db_resolved.exists():
        print(f"Graph database not found: {db_resolved}", file=sys.stderr)
        return 2
    try:
        store = GraphStore(db_resolved, repo_id="inspect", read_only=is_ro)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        nm = NoteManager(store)
        if args.command == "note-save":
            rec = nm.save_note(args.target_id, args.text, agent_name=args.agent, session_id=args.session)
            print(json.dumps({**rec.__dict__, "status": rec.status.value}, indent=2))
            return 0
        if args.command == "note-list":
            st = NoteStatus(args.status) if args.status else None
            recs = nm.list_notes(target_id=args.target, status=st, include_superseded=args.include_superseded)
            print(json.dumps([{**r.__dict__, "status": r.status.value} for r in recs], indent=2))
            return 0
        if args.command == "note-refresh":
            rec = nm.refresh_note(args.note_id, new_text=args.text)
            print(json.dumps({**rec.__dict__, "status": rec.status.value}, indent=2))
            return 0
        if args.command == "note-supersede":
            rec = nm.supersede_note(args.old_note_id, args.new_text, agent_name=args.agent, session_id=args.session)
            print(json.dumps({**rec.__dict__, "status": rec.status.value}, indent=2))
            return 0
        if args.command == "decision-save":
            rec = nm.save_decision(args.target_id, args.choice, args.rationale, agent_name=args.agent, session_id=args.session)
            print(json.dumps({**rec.__dict__, "status": rec.status.value}, indent=2))
            return 0
        if args.command == "decision-list":
            recs = nm.list_decisions(target_id=args.target)
            print(json.dumps([{**r.__dict__, "status": r.status.value} for r in recs], indent=2))
            return 0
    finally:
        store.close()

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
