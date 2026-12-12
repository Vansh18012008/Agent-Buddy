"""MCP server exposing Agent Buddy task context and note/decision tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from agent_buddy.indexer import CodeIndexer
from agent_buddy.notes import NoteManager
from agent_buddy.retrieval import ContextRetriever
from agent_buddy.store import GraphStore


def create_mcp_server(repo_root: Path, db_path: Path | None = None) -> FastMCP:
    """Create a FastMCP server bound to repo_root and its SQLite graph DB."""
    root = repo_root.resolve()
    resolved_db = (db_path or (root / ".agent-buddy" / "graph.sqlite")).resolve()
    indexer = CodeIndexer()

    if not resolved_db.exists():
        indexer.index(root, resolved_db, full=True)

    mcp = FastMCP("agent-buddy")

    @mcp.tool()
    def context(task: str, budget: int = 4000, auto_reindex: bool = True) -> dict[str, Any]:
        """Return budget-limited task context (signatures, fresh/flagged notes, tests, edit-site code)."""
        if auto_reindex:
            indexer.index(root, resolved_db, full=False)
        store = GraphStore(resolved_db, repo_id=root.name)
        try:
            return ContextRetriever(store, root).get_context(task=task, budget=budget)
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
    def reindex(full: bool = False) -> dict[str, Any]:
        """Re-index the repository and reconcile note/decision freshness."""
        report = indexer.index(root, resolved_db, full=full)
        return report.__dict__

    return mcp


def serve_stdio(repo_root: Path, db_path: Path | None = None) -> None:
    """Run the Agent Buddy MCP server over stdio."""
    mcp = create_mcp_server(repo_root=repo_root, db_path=db_path)
    mcp.run(transport="stdio")
