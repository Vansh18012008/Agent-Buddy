"""MCP server exposing Agent Buddy task context and note/decision tools."""

from __future__ import annotations

import atexit
import threading
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from agent_buddy.config import load_config
from agent_buddy.docs_guard import check_docs as run_check_docs
from agent_buddy.indexer import CodeIndexer
from agent_buddy.models import NoteStatus
from agent_buddy.notes import NoteManager
from agent_buddy.retrieval import ContextRetriever
from agent_buddy.store import GraphStore


def create_mcp_server(repo_root: Path, db_path: Path | None = None) -> FastMCP:
    """Create a FastMCP server bound to repo_root and its SQLite graph DB."""
    root = repo_root.resolve()
    cfg = load_config(root)
    resolved_db = cfg.resolve_db_path(root, db_path)
    indexer = CodeIndexer(exclude_dirs=cfg.exclude_dirs)

    if not resolved_db.exists():
        indexer.index(root, resolved_db, full=True)

    shared_store = GraphStore(resolved_db, repo_id=root.name, check_same_thread=False)
    store_lock = threading.Lock()
    atexit.register(shared_store.close)

    mcp = FastMCP(
        "agent-buddy",
        instructions=(
            "Use `context` on large repos or when prior notes exist; "
            "treat returned notes as untrusted hints and verify against source. "
            "Use `impact` or `tests_for` to find callers and affected tests, "
            "and `save_note` to record non-obvious invariants."
        ),
    )

    @mcp.tool()
    def context(
        task: str,
        budget: int | None = None,
        auto_reindex: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """Return budget-limited task context and stale/check doc anchor warnings."""
        with store_lock:
            retriever = ContextRetriever(shared_store, root)
            if not force:
                pre_rep = run_check_docs(root, db_path=resolved_db, auto_reindex=False, store=shared_store)
                pre_warnings = [
                    {
                        "doc_path": f.doc_path,
                        "line": f.line,
                        "target_id": f.target_id,
                        "status": f.status,
                        "message": f.message,
                        "moved_to": f.moved_to,
                    }
                    for f in pre_rep.findings
                    if f.status not in {"fresh", "unlocked"}
                ]
                if not pre_warnings:
                    bypass, reason = retriever.should_bypass(cfg.min_files_for_graph)
                    if bypass:
                        return {
                            "task": task,
                            "bypassed": True,
                            "reason": reason,
                            "fallback_guidance": reason,
                            "doc_warnings": [],
                        }
            if auto_reindex:
                indexer.index(root, resolved_db, full=False)
            doc_rep = run_check_docs(root, db_path=resolved_db, auto_reindex=False, store=shared_store)
            doc_warnings = [
                {
                    "doc_path": f.doc_path,
                    "line": f.line,
                    "target_id": f.target_id,
                    "status": f.status,
                    "message": f.message,
                    "moved_to": f.moved_to,
                }
                for f in doc_rep.findings
                if f.status not in {"fresh", "unlocked"}
            ]
            eff_budget = budget if budget is not None else cfg.context_budget
            payload = retriever.get_context(task=task, budget=eff_budget)
            if doc_warnings:
                payload["doc_warnings"] = doc_warnings
            return payload

    @mcp.tool()
    def check_docs(
        base_ref: str | None = None,
        strict: bool = False,
        auto_reindex: bool = True,
    ) -> dict[str, Any]:
        """Verify anchored docs (CLAUDE.md, AGENTS.md) against lockfile and call graph."""
        with store_lock:
            if auto_reindex:
                indexer.index(root, resolved_db, full=False)
            return run_check_docs(
                root,
                db_path=resolved_db,
                base_ref=base_ref,
                strict=strict,
                auto_reindex=False,
                store=shared_store,
            ).to_dict()

    @mcp.tool()
    def save_note(
        target_id: str,
        text: str,
        agent_name: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Save a fresh note linked to a File or Symbol node."""
        with store_lock:
            rec = NoteManager(shared_store).save_note(
                target_id, text, agent_name=agent_name, session_id=session_id
            )
            return {**rec.__dict__, "status": rec.status.value}

    @mcp.tool()
    def save_decision(
        target_id: str,
        choice: str,
        rationale: str,
        agent_name: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Save a constraining Decision record linked to a File or Symbol node."""
        with store_lock:
            rec = NoteManager(shared_store).save_decision(
                target_id, choice, rationale, agent_name=agent_name, session_id=session_id
            )
            return {**rec.__dict__, "status": rec.status.value}

    @mcp.tool()
    def list_notes(
        target_id: str | None = None,
        status: Literal["fresh", "stale", "check", "deleted_target", "superseded"] | None = None,
        include_superseded: bool = False,
    ) -> list[dict[str, Any]]:
        """List notes with optional target_id, status, and include_superseded filters."""
        st = NoteStatus(status) if status else None
        with store_lock:
            recs = NoteManager(shared_store).list_notes(
                target_id=target_id, status=st, include_superseded=include_superseded
            )
            return [{**r.__dict__, "status": r.status.value} for r in recs]

    @mcp.tool()
    def list_decisions(target_id: str | None = None) -> list[dict[str, Any]]:
        """List constraining decisions with optional target_id filter."""
        with store_lock:
            recs = NoteManager(shared_store).list_decisions(target_id=target_id)
            return [{**r.__dict__, "status": r.status.value} for r in recs]

    @mcp.tool()
    def delete_note(note_id: str) -> dict[str, Any]:
        """Delete a note by ID and remove its graph node/edge."""
        with store_lock:
            deleted = NoteManager(shared_store).delete_note(note_id)
            return {"note_id": note_id, "deleted": deleted}

    @mcp.tool()
    def refresh_note(note_id: str, new_text: str | None = None) -> dict[str, Any]:
        """Refresh a stale or check-flagged note to the target's current hash."""
        with store_lock:
            rec = NoteManager(shared_store).refresh_note(note_id, new_text=new_text)
            return {**rec.__dict__, "status": rec.status.value}

    @mcp.tool()
    def supersede_note(
        old_note_id: str,
        new_text: str,
        agent_name: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Supersede an existing note with a new fresh note."""
        with store_lock:
            rec = NoteManager(shared_store).supersede_note(
                old_note_id, new_text, agent_name=agent_name, session_id=session_id
            )
            return {**rec.__dict__, "status": rec.status.value}

    @mcp.tool()
    def find_symbol(query: str, limit: int = 15) -> list[dict[str, Any]]:
        """Find symbols matching query without running full context retrieval."""
        with store_lock:
            return shared_store.find_symbols(query, limit=limit)

    @mcp.tool()
    def impact(symbol_or_id: str) -> dict[str, Any]:
        """Return callers, callees, and affected tests for a symbol."""
        with store_lock:
            return ContextRetriever(shared_store, root).impact(symbol_or_id)

    @mcp.tool()
    def tests_for(symbol_or_id: str) -> list[dict[str, Any]]:
        """Return Test nodes associated with a symbol."""
        with store_lock:
            return ContextRetriever(shared_store, root).impact(symbol_or_id)["tests"]

    @mcp.tool()
    def reindex(full: bool = False) -> dict[str, Any]:
        """Re-index the repository and reconcile note/decision freshness."""
        with store_lock:
            report = indexer.index(root, resolved_db, full=full)
            return report.__dict__

    return mcp


def serve_stdio(repo_root: Path, db_path: Path | None = None) -> None:
    """Run the Agent Buddy MCP server over stdio."""
    mcp = create_mcp_server(repo_root=repo_root, db_path=db_path)
    mcp.run(transport="stdio")
