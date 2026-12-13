"""Tests for Phase 3: PageRank context retrieval, MCP server lifecycle, and adapters."""

import asyncio
import json
from pathlib import Path

from mcp.shared.memory import create_connected_server_and_client_session

from agent_buddy.adapters import AntigravityAdapter, CopilotAdapter
from agent_buddy.indexer import CodeIndexer
from agent_buddy.mcp_server import create_mcp_server
from agent_buddy.notes import NoteManager
from agent_buddy.retrieval import ContextRetriever
from agent_buddy.store import GraphStore


def _make_sample_repo(repo: Path) -> None:
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "src" / "pricing.py").write_text(
        "def apply_discount(price: float, pct: float) -> float:\n"
        "    return price * (1.0 - pct)\n",
        encoding="utf-8",
    )
    (repo / "src" / "checkout.py").write_text(
        "from src.pricing import apply_discount\n\n"
        "def compute_total(subtotal: float, pct: float) -> float:\n"
        "    return apply_discount(subtotal, pct)\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_checkout.py").write_text(
        "from src.checkout import compute_total\n\n"
        "def test_compute_total():\n"
        "    assert compute_total(100.0, 0.1) == 90.0\n",
        encoding="utf-8",
    )


def test_context_retrieval_ppr_budget_and_fallback(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _make_sample_repo(repo)
    db_path = tmp_path / "graph.sqlite"
    CodeIndexer().index(repo, db_path, full=True)

    store = GraphStore(db_path, repo_id="test")
    nm = NoteManager(store)
    discount_id = store.find_symbols("apply_discount")[0]["id"]
    nm.save_note(discount_id, "pct is a fraction in [0, 1].", agent_name="agy")
    nm.save_decision(discount_id, "Use float fraction", "Matches billing API.")

    retriever = ContextRetriever(store, repo)

    # Full budget retrieves signatures, fresh note, decision, related test, and code
    ctx = retriever.get_context("Fix apply_discount calculation", budget=4000)
    assert ctx["seed_count"] >= 1
    assert any(s["qualified_name"] == "apply_discount" for s in ctx["signatures"])
    assert len(ctx["fresh_notes"]) == 1
    assert len(ctx["decisions"]) == 1
    assert any(t["qualified_name"] == "test_compute_total" for t in ctx["related_tests"])
    assert len(ctx["code_snippets"]) >= 1

    # Tight budget stops and reports omissions
    tight = retriever.get_context("Fix apply_discount calculation", budget=100)
    assert tight["used_tokens"] <= 100
    assert tight["omitted_count"] > 0

    # Unmatched query gives explicit fallback guidance
    empty = retriever.get_context("zzzz_nonexistent_symbol_xyz", budget=1000)
    assert empty["seed_count"] == 0
    assert "ordinary repository search" in empty["fallback_guidance"]
    store.close()


def test_mcp_full_cycle_context_save_edit_and_refresh(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _make_sample_repo(repo)
    db_path = tmp_path / "graph.sqlite"
    mcp = create_mcp_server(repo, db_path)

    async def _run_cycle() -> None:
        async with create_connected_server_and_client_session(mcp._mcp_server) as session:
            # 1. Small cold-start repo bypasses by default; force=True returns full context
            bypass_res = await session.call_tool("context", {"task": "compute_total", "budget": 4000})
            bypass_data = json.loads(bypass_res.content[0].text)
            assert bypass_data["bypassed"] is True

            res1 = await session.call_tool("context", {"task": "compute_total", "budget": 4000, "force": True})
            data1 = json.loads(res1.content[0].text)
            target_id = next(
                s["id"] for s in data1["signatures"] if s["qualified_name"] == "compute_total"
            )

            # 2. Save a note via MCP
            saved = await session.call_tool(
                "save_note",
                {"target_id": target_id, "text": "Delegates to apply_discount.", "agent_name": "agy"},
            )
            saved_data = json.loads(saved.content[0].text)
            assert saved_data["status"] == "fresh"

            # 3. Edit code on disk
            (repo / "src" / "checkout.py").write_text(
                "from src.pricing import apply_discount\n\n"
                "def compute_total(subtotal: float, pct: float) -> float:\n"
                "    return round(apply_discount(subtotal, pct), 2)\n",
                encoding="utf-8",
            )

            # 4. Request context again -> note is surfaced in flagged_notes as stale
            res2 = await session.call_tool("context", {"task": "compute_total", "budget": 4000})
            data2 = json.loads(res2.content[0].text)
            assert any(
                n["id"] == saved_data["id"] and n["status"] == "stale"
                for n in data2["flagged_notes"]
            )
            assert data2["uncertainty"]["has_flagged_notes"] is True

            # 5. Refresh note -> restored to fresh_notes
            await session.call_tool(
                "refresh_note",
                {"note_id": saved_data["id"], "new_text": "Rounds apply_discount to 2 decimals."},
            )
            res3 = await session.call_tool("context", {"task": "compute_total", "budget": 4000})
            data3 = json.loads(res3.content[0].text)
            assert any(
                n["id"] == saved_data["id"] and n["status"] == "fresh"
                for n in data3["fresh_notes"]
            )

    asyncio.run(_run_cycle())


def test_adapters_antigravity_and_copilot(tmp_path: Path) -> None:
    # Mock agy executable that emits stream-json
    mock_agy = tmp_path / "mock_agy.py"
    mock_agy.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "print(json.dumps({'event': 'result', 'result': {'conversation_id': 'c1', 'status': 'SUCCESS', 'response': 'OK', 'duration_seconds': 0.5, 'usage': {'input_tokens': 10, 'output_tokens': 2, 'thinking_tokens': 1, 'cache_read_tokens': 0, 'total_tokens': 12}}}))\n",
        encoding="utf-8",
    )
    mock_agy.chmod(0o755)
    res = AntigravityAdapter(executable=str(mock_agy)).run("hello", tmp_path, timeout=30)
    assert res.status == "SUCCESS"
    assert res.answer == "OK"
    assert res.session_id == "c1"
    assert res.token_usage is not None and res.token_usage["total_tokens"] == 12

    # Missing executable for CopilotAdapter returns UNAVAILABLE cleanly
    cop = CopilotAdapter(executable="nonexistent-copilot-bin-xyz").run("hello", tmp_path, timeout=10)
    assert cop.status == "UNAVAILABLE"
