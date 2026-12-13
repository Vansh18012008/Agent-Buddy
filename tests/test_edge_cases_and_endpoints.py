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


def test_file_level_notes_and_decisions_reach_context(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mod.py").write_text("def compute():\n    return 1\n", encoding="utf-8")
    db = tmp_path / "g.sqlite"
    CodeIndexer().index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    nm = NoteManager(store)
    nm.save_note("file:mod.py", "File-level note for mod.py.")
    nm.save_decision("file:mod.py", "Keep mod.py standalone", "No DB imports.")
    ctx = ContextRetriever(store, repo).get_context("mod.py compute", budget=2000)
    assert any(n["text"] == "File-level note for mod.py." for n in ctx["fresh_notes"])
    assert any(d["choice"] == "Keep mod.py standalone" for d in ctx["decisions"])
    store.close()


def test_caller_check_on_full_reindex_and_line_shift(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "lib.py").write_text("def callee():\n    return 1\n", encoding="utf-8")
    (repo / "app.py").write_text("from lib import callee\n\ndef caller():\n    return callee()\n", encoding="utf-8")
    db = tmp_path / "g.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    nm = NoteManager(store)
    caller_note = nm.save_note(store.find_symbols("caller")[0]["id"], "Uses callee().")
    store.close()

    # Shift callee down by 2 lines AND change its body, then run full=True re-index
    (repo / "lib.py").write_text("\n\ndef callee():\n    return 42\n", encoding="utf-8")
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    after = NoteManager(store).get_note(caller_note.id)
    assert after is not None and after.status.value == "check"
    store.close()


def test_scheduler_rejects_unsafe_task_ids_and_isolates_worker_exceptions(tmp_path: Path) -> None:
    import asyncio
    import subprocess
    from agent_buddy.adapters import AgentAdapter, AntigravityAdapter
    from agent_buddy.scheduler import AsyncTaskScheduler, TaskStatus

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=repo, check=True, capture_output=True)
    (repo / "a.py").write_text("def a(): return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    db = repo / ".agent-buddy" / "graph.sqlite"
    CodeIndexer().index(repo, db, full=True)

    class _BoomAdapter(AgentAdapter):
        max_parallel = 2
        def run(self, task: str, workdir: Path, timeout: int = 300):
            if "boom" in task:
                raise RuntimeError("simulated worker crash")
            from agent_buddy.adapters import AgentResult
            return AgentResult(status="SUCCESS", answer="ok", session_id="s", token_usage={"total_tokens": 10})

    sched = AsyncTaskScheduler(repo, db, _BoomAdapter(), max_workers=2)
    with pytest.raises(ValueError, match="Unsafe or invalid task id"):
        asyncio.run(sched.run_all([ScheduledTask("../escape", "ok")]))

    rep = asyncio.run(sched.run_all([
        ScheduledTask("t_boom", "boom", write_areas={"a.py"}),
        ScheduledTask("t_ok", "good", write_areas={"b.py"}),
    ]))
    assert rep.failed == 1
    assert rep.completed == 1

    # TimeoutExpired in AntigravityAdapter returns TIMEOUT instead of raising
    slow_py = tmp_path / "slow.py"
    slow_py.write_text("#!/usr/bin/env python3\nimport time; time.sleep(60)\n", encoding="utf-8")
    slow_py.chmod(0o755)
    t_res = AntigravityAdapter(executable=str(slow_py)).run("hi", tmp_path, timeout=-29)
    assert t_res.status == "TIMEOUT"
    assert t_res.exit_code == 124


def test_blank_lines_above_noted_function_keep_note_fresh(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mod.py").write_text("def target_fn():\n    return 123\n", encoding="utf-8")
    db = tmp_path / "g.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    nm = NoteManager(store)
    sym_id = store.find_symbols("target_fn")[0]["id"]
    assert sym_id == "sym:mod.py:target_fn"
    note = nm.save_note(sym_id, "Returns 123.")
    store.close()

    # Insert 5 blank lines above target_fn; function body is unchanged
    (repo / "mod.py").write_text("\n\n\n\n\ndef target_fn():\n    return 123\n", encoding="utf-8")
    indexer.index(repo, db, full=False)

    store = GraphStore(db, repo_id="test")
    after = NoteManager(store).get_note(note.id)
    assert after is not None
    assert after.status.value == "fresh"
    assert after.target_id == "sym:mod.py:target_fn"
    store.close()


def test_move_recovery_reattaches_note_across_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fn_code = "def portable_fn(x: int) -> int:\n    return x * 3\n"
    (repo / "old_mod.py").write_text(fn_code, encoding="utf-8")
    db = tmp_path / "g.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    nm = NoteManager(store)
    note = nm.save_note("sym:old_mod.py:portable_fn", "Triples x.")
    store.close()

    # Move function to new_mod.py and delete old_mod.py
    (repo / "old_mod.py").unlink()
    (repo / "new_mod.py").write_text(fn_code, encoding="utf-8")
    indexer.index(repo, db, full=False)

    store = GraphStore(db, repo_id="test")
    after = NoteManager(store).get_note(note.id)
    assert after is not None
    assert after.status.value == "fresh"
    assert after.target_id == "sym:new_mod.py:portable_fn"
    store.close()


def test_impact_tests_for_why_and_untrusted_note_label(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "core.py").write_text("def core_op():\n    return 7\n", encoding="utf-8")
    (repo / "svc.py").write_text("from core import core_op\n\ndef run_svc():\n    return core_op()\n", encoding="utf-8")
    (repo / "tests" / "test_core.py").write_text("from core import core_op\n\ndef test_core_op():\n    assert core_op() == 7\n", encoding="utf-8")
    db = tmp_path / "g.sqlite"
    CodeIndexer().index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    nm = NoteManager(store)
    nm.save_note("sym:core.py:core_op", "Returns lucky 7.", agent_name="agy", session_id="s1")

    ret = ContextRetriever(store, repo)
    imp = ret.impact("core_op")
    assert imp["found"] is True
    assert any(c["qualified_name"] == "run_svc" for c in imp["callers"])
    assert any(t["qualified_name"] == "test_core_op" for t in imp["tests"])

    ctx = ret.get_context("core_op", budget=2000)
    assert ctx["signatures"][0]["why"] in {"seed match", "2-hop graph neighbor"}
    assert ctx["fresh_notes"][0]["untrusted_prior_agent_output"] is True
    assert ctx["fresh_notes"][0]["session_id"] == "s1"
    store.close()


def test_self_method_same_file_collision_and_receiver_heuristic(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "helpers.py").write_text("def get():\n    return 1\n", encoding="utf-8")
    (repo / "classes.py").write_text(
        "from helpers import get\n\n"
        "class A:\n"
        "    def run(self):\n        return 1\n"
        "    def go(self):\n        return self.run()\n\n"
        "class B:\n"
        "    def run(self):\n        return 2\n"
        "    def go(self):\n        return self.run()\n\n"
        "def use_session(session):\n"
        "    return session.get()\n",
        encoding="utf-8",
    )
    db = tmp_path / "g.sqlite"
    CodeIndexer().index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    edges = store.conn.execute(
        "SELECT source_id, target_id, confidence FROM edges WHERE kind = 'calls' AND file_path = 'classes.py'"
    ).fetchall()
    by_src = {r["source_id"]: (r["target_id"], r["confidence"]) for r in edges}
    assert by_src["sym:classes.py:A.go"] == ("sym:classes.py:A.run", "exact")
    assert by_src["sym:classes.py:B.go"] == ("sym:classes.py:B.run", "exact")
    assert by_src["sym:classes.py:use_session"] == ("sym:helpers.py:get", "heuristic")
    store.close()


def test_decision_move_recovery_and_schema_downgrade_guard(tmp_path: Path) -> None:
    import sqlite3

    repo = tmp_path / "repo"
    repo.mkdir()
    fn_code = "def portable_fn(x: int) -> int:\n    return x * 3\n"
    (repo / "old_mod.py").write_text(fn_code, encoding="utf-8")
    db = tmp_path / "g.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    dec = NoteManager(store).save_decision("sym:old_mod.py:portable_fn", "Keep pure", "No I/O")
    store.close()

    (repo / "old_mod.py").unlink()
    (repo / "new_mod.py").write_text(fn_code, encoding="utf-8")
    indexer.index(repo, db, full=False)

    store = GraphStore(db, repo_id="test")
    decs = NoteManager(store).list_decisions(target_id="sym:new_mod.py:portable_fn")
    assert len(decs) == 1 and decs[0].id == dec.id and decs[0].status.value == "fresh"
    store.close()

    # Future schema version must refuse to open
    raw = sqlite3.connect(str(db))
    raw.execute("UPDATE metadata SET value = '999' WHERE key = 'schema_version'")
    raw.commit()
    raw.close()
    with pytest.raises(RuntimeError, match="newer than supported"):
        GraphStore(db, repo_id="test")


def test_normalized_ast_hashing_v3_migration_and_builtin_exclusion(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    py_file = repo / "mod.py"
    py_file.write_text(
        "class FileBox:\n    def open(self):\n        return 1\n\n"
        "def compute(x: int) -> int:\n"
        '    """Initial docstring."""\n'
        "    # comment 1\n"
        "    return x + 1\n\n"
        "def caller():\n    return open('x')\n",
        encoding="utf-8",
    )
    ts_file = repo / "app.ts"
    ts_file.write_text(
        "export function greet(name: string): string {\n  // c1\n  return `hi ${name}`;\n}\n",
        encoding="utf-8",
    )
    db = tmp_path / "g.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    note = NoteManager(store).save_note("sym:mod.py:compute", "Adds 1")
    ts_hash_before = store.conn.execute(
        "SELECT content_hash FROM nodes WHERE id = 'sym:app.ts:greet'"
    ).fetchone()["content_hash"]
    # Builtin open() must NOT fall back to FileBox.open in step 5
    open_edge = store.conn.execute(
        "SELECT target_id, confidence FROM edges WHERE source_id = 'sym:mod.py:caller' AND target_raw = 'open'"
    ).fetchone()
    assert open_edge is not None and open_edge["target_id"] is None and open_edge["confidence"] == "unknown"
    store.close()

    # Edit only comments, whitespace, and docstring in Python & comments/whitespace in TS
    py_file.write_text(
        "class FileBox:\n    def open(self):\n        return 1\n\n"
        "def compute(x: int) -> int:\n"
        '    """Updated docstring with extra details."""\n\n'
        "    # different comment\n"
        "    return   x + 1\n\n"
        "def caller():\n    return open('x')\n",
        encoding="utf-8",
    )
    ts_file.write_text(
        "export function greet(name: string): string {\n  /* block comment */\n  return   `hi ${name}`;\n}\n",
        encoding="utf-8",
    )
    indexer.index(repo, db, full=False)

    store = GraphStore(db, repo_id="test")
    refreshed_note = NoteManager(store).list_notes(target_id="sym:mod.py:compute")[0]
    assert refreshed_note.id == note.id and refreshed_note.status.value == "fresh"
    ts_hash_after = store.conn.execute(
        "SELECT content_hash FROM nodes WHERE id = 'sym:app.ts:greet'"
    ).fetchone()["content_hash"]
    assert ts_hash_after == ts_hash_before
    store.close()

    # Simulate v2 -> v3 migration: set old raw hash on node & note and schema_version=2
    import sqlite3
    raw = sqlite3.connect(str(db))
    raw.execute("UPDATE metadata SET value = '2' WHERE key = 'schema_version'")
    raw.execute("UPDATE nodes SET content_hash = 'old_raw_hash' WHERE id = 'sym:mod.py:compute'")
    raw.execute("UPDATE notes SET target_hash = 'old_raw_hash' WHERE id = ?", (note.id,))
    raw.commit()
    raw.close()

    indexer.index(repo, db, full=False)
    store = GraphStore(db, repo_id="test")
    migrated_note = NoteManager(store).list_notes(target_id="sym:mod.py:compute")[0]
    assert migrated_note.status.value == "fresh"
    assert store.get_metadata().get("v3_rehash_pending") == "0"
    store.close()
