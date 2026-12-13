"""MCP server exposing Agent Buddy task context and note/decision tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from agent_buddy.config import load_config
from agent_buddy.indexer import CodeIndexer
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
        """Return budget-limited task context (or bypass guidance on small cold-start repos)."""
        if auto_reindex:
            indexer.index(root, resolved_db, full=False)
        store = GraphStore(resolved_db, repo_id=root.name)
        try:
            retriever = ContextRetriever(store, root)
            if not force:
                bypass, reason = retriever.should_bypass(cfg.min_files_for_graph)
                if bypass:
                    return {
                        "task": task,
                        "bypassed": True,
                        "reason": reason,
                        "fallback_guidance": reason,
                    }
            eff_budget = budget if budget is not None else cfg.context_budget
            return retriever.get_context(task=task, budget=eff_budget)
        finally:
            store.close()

    @mcp.tool()
    def save_note(
        target_id: str,
        text: str,
        agent_name: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Save a fresh note linked to a File or Symbol node."""
        store = GraphStore(resolved_db, repo_id=root.name)
        try:
            rec = NoteManager(store).save_note(
                target_id, text, agent_name=agent_name, session_id=session_id
            )
            return {**rec.__dict__, "status": rec.status.value}
        finally:
            store.close()

    @mcp.tool()
    def save_decision(
        target_id: str,
        choice: str,
        rationale: str,
        agent_name: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Save a constraining Decision record linked to a File or Symbol node."""
        store = GraphStore(resolved_db, repo_id=root.name)
        try:
            rec = NoteManager(store).save_decision(
                target_id, choice, rationale, agent_name=agent_name, session_id=session_id
            )
            return {**rec.__dict__, "status": rec.status.value}
        finally:
            store.close()

    @mcp.tool()
    def refresh_note(note_id: str, new_text: str | None = None) -> dict[str, Any]:
        """Refresh a stale or check-flagged note to the target's current hash."""
        store = GraphStore(resolved_db, repo_id=root.name)
        try:
            rec = NoteManager(store).refresh_note(note_id, new_text=new_text)
            return {**rec.__dict__, "status": rec.status.value}
        finally:
            store.close()

    @mcp.tool()
    def supersede_note(
        old_note_id: str,
        new_text: str,
        agent_name: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Supersede an existing note with a new fresh note."""
        store = GraphStore(resolved_db, repo_id=root.name)
        try:
            rec = NoteManager(store).supersede_note(
                old_note_id, new_text, agent_name=agent_name, session_id=session_id
            )
            return {**rec.__dict__, "status": rec.status.value}
        finally:
            store.close()

    @mcp.tool()
    def find_symbol(query: str, limit: int = 15) -> list[dict[str, Any]]:
        """Find symbols matching query without running full context retrieval."""
        store = GraphStore(resolved_db, repo_id=root.name)
        try:
            return store.find_symbols(query, limit=limit)
        finally:
            store.close()

    @mcp.tool()
    def impact(symbol_or_id: str) -> dict[str, Any]:
        """Return callers, callees, and affected tests for a symbol."""
        store = GraphStore(resolved_db, repo_id=root.name)
        try:
            return ContextRetriever(store, root).impact(symbol_or_id)
        finally:
            store.close()

    @mcp.tool()
    def tests_for(symbol_or_id: str) -> list[dict[str, Any]]:
        """Return Test nodes associated with a symbol."""
        store = GraphStore(resolved_db, repo_id=root.name)
        try:
            return ContextRetriever(store, root).impact(symbol_or_id)["tests"]
        finally:
            store.close()

    @mcp.tool()
    def reindex(full: bool = False) -> dict[str, Any]:
        """Re-index the repository and reconcile note/decision freshness."""
        report = indexer.index(root, resolved_db, full=full)
        return report.__dict__

    return mcp


def serve_stdio(repo_root: Path, db_path: Path | None = None) -> None:
    """Run the Agent Buddy MCP server over stdio."""
    mcp = create_mcp_server(repo_root=repo_root, db_path=db_path)
    mcp.run(transport="stdio")
