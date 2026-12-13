"""Adversarial break tests, edge cases, and HTTP/MCP endpoint tests."""

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from agent_buddy.indexer import CodeIndexer
from agent_buddy.notes import NoteManager
from agent_buddy.plugins.go_plugin import GoPlugin
from agent_buddy.plugins.jsts_plugin import JavaScriptTypeScriptPlugin
from agent_buddy.plugins.python_plugin import PythonPlugin
from agent_buddy.retrieval import ContextRetriever
from agent_buddy.scheduler import ScheduledTask, critical_path_depths
from agent_buddy.store import GraphStore
from agent_buddy.viewer import create_viewer_server


def test_plugins_handle_empty_and_invalid_utf8_files() -> None:
    for plugin, fname in [
        (PythonPlugin(), "empty.py"),
        (JavaScriptTypeScriptPlugin(), "empty.ts"),
        (GoPlugin(), "empty.go"),
    ]:
        res_empty = plugin.parse_file(fname, b"")
        assert res_empty.symbols == []
        assert res_empty.tests == []

        res_bad = plugin.parse_file(fname, b"\xff\xfe\x00\x01 broken")
        assert res_bad.file_path == fname


def test_retrieval_empty_query_and_nonpositive_budget(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    db = tmp_path / "g.sqlite"
    CodeIndexer().index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    ret = ContextRetriever(store, repo)
    for bad_q in ("", "   ", "??!@#", "the in on"):
        ctx = ret.get_context(bad_q, budget=-50)
        assert ctx["seed_count"] == 0
        assert ctx["budget_tokens"] == 100
        assert "ordinary repository search" in ctx["fallback_guidance"]
    store.close()


def test_notes_validation_and_superseded_guards(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    db = tmp_path / "g.sqlite"
    CodeIndexer().index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    nm = NoteManager(store)
    sym_id = store.find_symbols("alpha")[0]["id"]

    with pytest.raises(ValueError, match="Target node not found"):
        nm.save_note("sym:missing:x:1", "hello")

    with pytest.raises(ValueError, match="must not be empty"):
        nm.save_note(sym_id, "   ")

    n1 = nm.save_note(sym_id, "First note.")
    n2 = nm.supersede_note(n1.id, "Second note.")
    assert n2.status.value == "fresh"

    with pytest.raises(ValueError, match="superseded"):
        nm.refresh_note(n1.id)

    with pytest.raises(ValueError, match="already superseded"):
        nm.supersede_note(n1.id, "Third note.")

    store.close()


def test_scheduler_detects_dependency_cycles() -> None:
    a = ScheduledTask("A", "goal", depends_on=["B"])
    b = ScheduledTask("B", "goal", depends_on=["A"])
    with pytest.raises(ValueError, match="Dependency cycle"):
        critical_path_depths([a, b])


def test_viewer_404_and_xss_escaping(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    db = tmp_path / "g.sqlite"
    CodeIndexer().index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    sym_id = store.find_symbols("alpha")[0]["id"]
    NoteManager(store).save_note(sym_id, "<script>alert(1)</script>")
    store.close()

    server = create_viewer_server(db, host="127.0.0.1", port=0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        html = urllib.request.urlopen(base + "/").read().decode("utf-8")
        assert "function esc(s)" in html

        api = json.loads(urllib.request.urlopen(base + "/api/graph").read().decode("utf-8"))
        assert api["notes"][0]["text"] == "<script>alert(1)</script>"

        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(base + "/api/unknown")
        assert exc_info.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
