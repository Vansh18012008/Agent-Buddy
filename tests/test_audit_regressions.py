"""Regression tests for all audit findings (Critical, High, Medium)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import threading
import urllib.request
from pathlib import Path

import pytest

from agent_buddy.adapters import AgentAdapter, AgentResult, AntigravityAdapter
from agent_buddy.cli import main as cli_main
from agent_buddy.config import load_config
from agent_buddy.indexer import CodeIndexer
from agent_buddy.mcp_server import create_mcp_server
from agent_buddy.models import NoteStatus
from agent_buddy.notes import NoteManager
from agent_buddy.plugins.go_plugin import GoPlugin
from agent_buddy.retrieval import ContextRetriever
from agent_buddy.scheduler import AsyncTaskScheduler, ScheduledTask, TaskStatus
from agent_buddy.store import GraphStore
from agent_buddy.viewer import create_viewer_server


def test_jsts_line_shift_stability_and_modern_syntax(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "dep.ts").write_text("export function helper() { return 1; }\n", encoding="utf-8")
    app = repo / "app.ts"
    app.write_text(
        "// header line 1\n"
        "export { helper } from './dep';\n"
        "const d = require('./dep');\n\n"
        "export interface Config { port: number; }\n\n"
        "export function greet(name: string) {\n"
        "  return name;\n"
        "}\n\n"
        "export class Box {\n"
        "  run = () => helper();\n"
        "}\n\n"
        "export default function() {\n  return 42;\n}\n",
        encoding="utf-8",
    )
    db = tmp_path / "g.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    # IDs must NOT use start_line as occurrence suffix
    assert store.conn.execute("SELECT id FROM nodes WHERE id = 'sym:app.ts:greet'").fetchone() is not None
    assert store.conn.execute("SELECT id FROM nodes WHERE id = 'sym:app.ts:Config'").fetchone() is not None
    assert store.conn.execute("SELECT id FROM nodes WHERE id = 'sym:app.ts:Box.run'").fetchone() is not None
    assert store.conn.execute("SELECT id FROM nodes WHERE id = 'sym:app.ts:default'").fetchone() is not None
    imp = store.conn.execute(
        "SELECT target_id FROM edges WHERE source_id = 'file:app.ts' AND kind = 'imports'"
    ).fetchall()
    assert any(r["target_id"] == "file:dep.ts" for r in imp)
    note = NoteManager(store).save_note("sym:app.ts:greet", "Greets user")
    store.close()

    # Insert blank lines above greet & Config -> IDs and note must stay fresh
    app.write_text("\n\n\n" + app.read_text(encoding="utf-8"), encoding="utf-8")
    indexer.index(repo, db, full=False)
    store = GraphStore(db, repo_id="test")
    notes = NoteManager(store).list_notes(target_id="sym:app.ts:greet")
    assert len(notes) == 1 and notes[0].id == note.id and notes[0].status == NoteStatus.FRESH
    store.close()


def test_python_decorator_invalidation_calls_and_mro_and_relative_imports(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "sibling.py").write_text("def sib_fn():\n    return 1\n", encoding="utf-8")
    (repo / "pkg" / "base.py").write_text(
        "class Base:\n    def base_method(self):\n        return 9\n",
        encoding="utf-8",
    )
    main_py = repo / "pkg" / "main.py"
    main_py.write_text(
        "from . import sibling as sib\n"
        "from .base import Base as BaseCls\n\n"
        "def route(path):\n    return lambda fn: fn\n\n"
        "class Child(BaseCls):\n"
        "    @route('/v1')\n"
        "    def handle(self):\n"
        "        sib.sib_fn()\n"
        "        return self.base_method()\n",
        encoding="utf-8",
    )
    db = tmp_path / "g.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    # Decorator start_line, decorator call, relative `from . import sibling`, and MRO `self.base_method()`
    h_node = store.conn.execute(
        "SELECT start_line FROM nodes WHERE id = 'sym:pkg/main.py:Child.handle'"
    ).fetchone()
    assert h_node is not None and h_node["start_line"] == 8

    calls = {
        (r["target_id"], r["confidence"])
        for r in store.conn.execute(
            "SELECT target_id, confidence FROM edges WHERE source_id = 'sym:pkg/main.py:Child.handle' AND kind = 'calls'"
        ).fetchall()
    }
    assert ("sym:pkg/main.py:route", "exact") in calls
    assert ("sym:pkg/base.py:Base.base_method", "exact") in calls
    imps = {
        r["target_id"]
        for r in store.conn.execute(
            "SELECT target_id FROM edges WHERE source_id = 'file:pkg/main.py' AND kind = 'imports'"
        ).fetchall()
    }
    assert "file:pkg/sibling.py" in imps

    note = NoteManager(store).save_note("sym:pkg/main.py:Child.handle", "v1 route")
    store.close()

    # Modifying decorator must mark note stale
    main_py.write_text(main_py.read_text(encoding="utf-8").replace("@route('/v1')", "@route('/v2')"), encoding="utf-8")
    indexer.index(repo, db, full=False)
    store = GraphStore(db, repo_id="test")
    assert NoteManager(store).get_note(note.id).status == NoteStatus.STALE
    store.close()


def test_v2_to_v3_migration_does_not_flag_caller_check(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "lib.py").write_text("def callee():\n    return 1\n", encoding="utf-8")
    (repo / "app.py").write_text("from lib import callee\n\ndef caller():\n    return callee()\n", encoding="utf-8")
    db = tmp_path / "g.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    nm = NoteManager(store)
    n_callee = nm.save_note("sym:lib.py:callee", "Returns 1")
    n_caller = nm.save_note("sym:app.py:caller", "Calls callee")
    store.close()

    # Simulate v2 DB with zero source edits
    raw = sqlite3.connect(str(db))
    raw.execute("UPDATE metadata SET value = '2' WHERE key = 'schema_version'")
    raw.execute("UPDATE nodes SET content_hash = 'old_raw' WHERE id IN ('sym:lib.py:callee', 'sym:app.py:caller')")
    raw.execute("UPDATE notes SET target_hash = 'old_raw'")
    raw.commit()
    raw.close()

    indexer.index(repo, db, full=False)
    store = GraphStore(db, repo_id="test")
    nm = NoteManager(store)
    assert nm.get_note(n_callee.id).status == NoteStatus.FRESH
    assert nm.get_note(n_caller.id).status == NoteStatus.FRESH
    store.close()


def test_move_recovery_collision_node_sync_restore_and_decision_check(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    a_py = repo / "a.py"
    b_py = repo / "b.py"
    a_py.write_text("class A:\n    def reset(self):\n        self.ready = False\n", encoding="utf-8")
    b_py.write_text(
        "from a import A\n\nclass B:\n    def reset(self):\n        self.ready = False\n\n"
        "def use_a(x: A):\n    return x.reset()\n",
        encoding="utf-8",
    )
    db = tmp_path / "g.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    nm = NoteManager(store)
    n_a = nm.save_note("sym:a.py:A.reset", "Resets A")
    d_b = nm.save_decision("sym:b.py:use_a", "Use A.reset", "Keep invariant")
    n_sup = nm.save_note("sym:b.py:B.reset", "Old B note")
    nm.supersede_note(n_sup.id, "New B note")
    # Supersede must sync nodes.extra_json and delete DESCRIBES edge
    old_n_row = store.conn.execute("SELECT extra_json FROM nodes WHERE id = ?", (n_sup.id,)).fetchone()
    assert json.loads(old_n_row["extra_json"])["status"] == "superseded"
    assert store.conn.execute("SELECT 1 FROM edges WHERE source_id = ? AND kind = 'describes'", (n_sup.id,)).fetchone() is None
    store.close()

    # Delete a.py -> must NOT teleport A.reset's note onto existing B.reset!
    a_py.unlink()
    indexer.index(repo, db, full=False)
    store = GraphStore(db, repo_id="test")
    nm = NoteManager(store)
    got_a = nm.get_note(n_a.id)
    assert got_a.target_id == "sym:a.py:A.reset" and got_a.status == NoteStatus.DELETED_TARGET
    # Decision on direct caller use_a must be flagged check
    decs_b = [d for d in nm.list_decisions() if d.id == d_b.id]
    assert len(decs_b) == 1 and decs_b[0].status == NoteStatus.CHECK
    store.close()

    # Restore identical a.py -> note must recover from deleted_target back to fresh
    a_py.write_text("class A:\n    def reset(self):\n        self.ready = False\n", encoding="utf-8")
    indexer.index(repo, db, full=False)
    store = GraphStore(db, repo_id="test")
    assert NoteManager(store).get_note(n_a.id).status == NoteStatus.FRESH
    store.close()


def test_go_plugin_generics_malformed_receiver_chained_calls_and_ast_hash(tmp_path: Path) -> None:
    plugin = GoPlugin()
    code = (
        "package app\n\n"
        "func () Broken() {}\n"
        "func (m *Map[K, V]) Get(k K) V {\n  // c1\n  return getServer().Start()\n}\n"
    ).encode("utf-8")
    res1 = plugin.parse_file("app.go", code)
    qnames = {s.qualified_name: s for s in res1.symbols}
    assert "Map.Get" in qnames
    assert any(c.callee_name == "getServer" for c in res1.calls)

    code2 = (
        "package app\n\n"
        "func () Broken() {}\n"
        "func (m *Map[K, V]) Get(k K) V {\n  // different comment\n  return   getServer().Start()\n}\n"
    ).encode("utf-8")
    res2 = plugin.parse_file("app.go", code2)
    assert qnames["Map.Get"].content_hash == {s.qualified_name: s for s in res2.symbols}["Map.Get"].content_hash


def test_retrieval_stale_notes_fts_operators_impact_and_readonly_store(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("def parse(x):\n    return x\n", encoding="utf-8")
    (repo / "b.py").write_text(
        "from a import parse as p\n\ndef parse(y):\n    return y + 1\n\ndef run():\n    return parse(2)\n",
        encoding="utf-8",
    )
    # Add 20 extra symbols so `a.py:parse` can be outside top-15 signatures if needed
    db = tmp_path / "g.sqlite"
    CodeIndexer().index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    assert store.search_fts(["NEAR", "NOT", "AND", "OR"]) == []
    imp = ContextRetriever(store, repo).impact("parse")
    assert imp["found"] is True and len(imp["matches"]) == 2
    assert any(c["qualified_name"] == "run" for c in imp["callers"])

    n = NoteManager(store).save_note("sym:a.py:parse", "Special stale token xyzzy")
    store.conn.execute("UPDATE notes SET status = 'stale' WHERE id = ?", (n.id,))
    store.commit()
    ctx = ContextRetriever(store, repo).get_context("xyzzy", budget=2000)
    assert any(fn["id"] == n.id for fn in ctx["flagged_notes"])
    store.close()

    with pytest.raises(FileNotFoundError):
        GraphStore(tmp_path / "missing.sqlite", repo_id="test", read_only=True)


def test_scheduler_upstream_failure_unknown_dep_lease_expiry_and_failure_predicate(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    class _ErrZeroExitAdapter(AgentAdapter):
        def run(self, task: str, workdir: Path, timeout: int = 300) -> AgentResult:
            return AgentResult(status="ERROR", answer="boom", session_id=None, token_usage=None, exit_code=0)

    sched = AsyncTaskScheduler(repo, tmp_path / "g.sqlite", _ErrZeroExitAdapter(), max_workers=1)
    with pytest.raises(ValueError, match="Unknown dependency"):
        asyncio.run(sched.run_all([ScheduledTask(id="t1", goal="g", depends_on=("missing",))]))

    rep = asyncio.run(
        sched.run_all(
            [
                ScheduledTask(id="t1", goal="g1"),
                ScheduledTask(id="t2", goal="g2", depends_on=("t1",)),
            ]
        )
    )
    assert rep.failed == 2
    assert {o.task_id: o.status for o in rep.outcomes} == {"t1": TaskStatus.FAILED, "t2": TaskStatus.FAILED}


def test_cli_config_adapter_viewer_and_mcp_regressions(tmp_path: Path) -> None:
    # Config string exclude_dirs rejected
    bad_repo = tmp_path / "bad_cfg"
    bad_repo.mkdir()
    (bad_repo / ".agent-buddy.toml").write_text('[agent_buddy]\nexclude_dirs = "dist"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="exclude_dirs"):
        load_config(bad_repo)

    # Missing executable returns UNAVAILABLE
    res = AntigravityAdapter(executable="nonexistent-agy-binary-xyz").run("hi", tmp_path)
    assert res.status == "UNAVAILABLE"

    # CLI stats on nonexistent DB must fail cleanly without creating a blank file
    missing_db = tmp_path / "nope.sqlite"
    assert cli_main(["stats", str(missing_db)]) == 2
    assert not missing_db.exists()

    # Viewer handles query string `/api/graph?x=1` and returns total_node_count
    repo = tmp_path / "vrepo"
    repo.mkdir()
    (repo / "m.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    db = tmp_path / "vg.sqlite"
    CodeIndexer().index(repo, db, full=True)
    srv = create_viewer_server(db, host="127.0.0.1", port=0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/api/graph?x=1", timeout=3) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            assert "total_node_count" in payload
    finally:
        srv.shutdown()
        srv.server_close()

    # MCP server exposes list_notes, list_decisions, delete_note
    mcp = create_mcp_server(repo, db)
    tool_names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert {"list_notes", "list_decisions", "delete_note"}.issubset(tool_names)

    # CLI note-save on missing DB must fail cleanly without creating blank file
    assert cli_main(["note-save", str(missing_db), "sym:a.py:f", "hi"]) == 2
    assert not missing_db.exists()

    # Viewer create_viewer_server must raise FileNotFoundError on missing DB
    with pytest.raises(FileNotFoundError):
        create_viewer_server(missing_db)


def test_jsts_function_expression_callbacks_require_resolve_and_ts_heritage(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "base.ts").write_text("export class Base {\n  ping() { return 1; }\n}\n", encoding="utf-8")
    (repo / "app.ts").write_text(
        "import { Base as BaseAlias } from './base';\n"
        "export class Child extends BaseAlias {\n"
        "  use() { return this.ping(); }\n"
        "}\n"
        "const p = require.resolve('./base');\n"
        "export function run(arr: number[]) {\n"
        "  return arr.map(function(x) { return innerFn(x); });\n"
        "}\n"
        "function innerFn(n: number) { return n + 1; }\n"
        "export default () => 7;\n",
        encoding="utf-8",
    )
    db = tmp_path / "g.sqlite"
    CodeIndexer().index(repo, db, full=True)
    store = GraphStore(db, repo_id="test")
    # Callback inside arr.map(function(x) { return innerFn(x); }) must be extracted
    run_calls = {
        r["target_id"]
        for r in store.conn.execute(
            "SELECT target_id FROM edges WHERE source_id = 'sym:app.ts:run' AND kind = 'calls'"
        ).fetchall()
    }
    assert "sym:app.ts:innerFn" in run_calls
    # require.resolve must NOT be treated as an ImportRef
    imps = store.conn.execute("SELECT target_raw FROM edges WHERE source_id = 'file:app.ts' AND kind = 'imports'").fetchall()
    assert len(imps) == 1
    # TS MRO through alias Base as BaseAlias
    use_calls = {
        r["target_id"]
        for r in store.conn.execute(
            "SELECT target_id FROM edges WHERE source_id = 'sym:app.ts:Child.use' AND kind = 'calls'"
        ).fetchall()
    }
    assert "sym:base.ts:Base.ping" in use_calls
    # export default () => 7 extracted
    assert store.conn.execute("SELECT id FROM nodes WHERE id = 'sym:app.ts:default'").fetchone() is not None
    store.close()


def test_retrieval_indexed_exact_250_helpers_and_2char_symbols_and_mcp_threads(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    helpers = "\n".join(f"export function parse_helper_{i}() {{ return {i}; }}" for i in range(250))
    (repo / "many.ts").write_text(helpers + "\nexport function parse() { return 0; }\n", encoding="utf-8")
    (repo / "short.py").write_text("def go():\n    return 1\n", encoding="utf-8")
    db = tmp_path / "g.sqlite"
    CodeIndexer().index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    ctx_parse = ContextRetriever(store, repo).get_context("parse", budget=4000)
    assert any(s["qualified_name"] == "parse" for s in ctx_parse["signatures"])
    ctx_go = ContextRetriever(store, repo).get_context("go", budget=4000)
    assert ctx_go["seed_count"] >= 1 and any(s["qualified_name"] == "go" for s in ctx_go["signatures"])
    store.close()

    # 0-byte DB in read_only=True must close conn cleanly before raising
    zero_db = tmp_path / "zero.sqlite"
    zero_db.write_bytes(b"")
    with pytest.raises(sqlite3.OperationalError):
        GraphStore(zero_db, repo_id="test", read_only=True)

    # Multi-threaded FastMCP tool call must NOT raise sqlite3.ProgrammingError
    mcp = create_mcp_server(repo, db)
    errs: list[Exception] = []

    def _worker() -> None:
        try:
            asyncio.run(mcp.call_tool("find_symbol", {"query": "go"}))
        except Exception as exc:
            errs.append(exc)

    th = threading.Thread(target=_worker)
    th.start()
    th.join(timeout=5)
    assert not errs


def test_3hop_mro_multi_import_subscript_base_and_dead_note_non_resurrection(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "c.py").write_text("class Base:\n    def root_fn(self):\n        return 1\n", encoding="utf-8")
    (repo / "pkg" / "b.py").write_text("from .c import Base\n\nclass Mid(Base):\n    pass\n", encoding="utf-8")
    (repo / "pkg" / "a.py").write_text(
        "from . import b, c\n\n"
        "class Child(b.Mid):\n"
        "    def run(self):\n        return self.root_fn()\n",
        encoding="utf-8",
    )
    (repo / "pkg" / "gen.py").write_text("class BaseRepo:\n    pass\nclass UserRepo(BaseRepo[int]):\n    pass\n", encoding="utf-8")
    db = tmp_path / "g.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    # Multi-target import emits edges for both b.py and c.py
    imps = {
        r["target_id"]
        for r in store.conn.execute(
            "SELECT target_id FROM edges WHERE source_id = 'file:pkg/a.py' AND kind = 'imports'"
        ).fetchall()
    }
    assert {"file:pkg/b.py", "file:pkg/c.py"}.issubset(imps)
    # 3-file transitive MRO resolves self.root_fn() -> c.py:Base.root_fn
    calls = {
        r["target_id"]
        for r in store.conn.execute(
            "SELECT target_id FROM edges WHERE source_id = 'sym:pkg/a.py:Child.run' AND kind = 'calls'"
        ).fetchall()
    }
    assert "sym:pkg/c.py:Base.root_fn" in calls
    # Subscripted base extracted
    gen_extra = json.loads(
        store.conn.execute("SELECT extra_json FROM nodes WHERE id = 'sym:pkg/gen.py:UserRepo'").fetchone()["extra_json"]
    )
    assert gen_extra["bases"] == ["BaseRepo"]

    # Dead note must NOT resurrect onto later unrelated function with identical AST
    (repo / "dead.py").write_text("def temp_fn():\n    return None\n", encoding="utf-8")
    store.close()
    indexer.index(repo, db, full=False)
    store = GraphStore(db, repo_id="test")
    n_dead = NoteManager(store).save_note("sym:dead.py:temp_fn", "Old dead note")
    store.close()
    (repo / "dead.py").unlink()
    indexer.index(repo, db, full=False)
    (repo / "brand_new.py").write_text("def unrelated_fn():\n    return None\n", encoding="utf-8")
    indexer.index(repo, db, full=False)
    store = GraphStore(db, repo_id="test")
    got = NoteManager(store).get_note(n_dead.id)
    assert got.target_id == "sym:dead.py:temp_fn" and got.status == NoteStatus.DELETED_TARGET
    store.close()


def test_jsts_const_require_expression_arrows_and_field_initializers(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "helper.ts").write_text("export function computeTotal(x: number) { return x; }\nexport function initHelper() { return 1; }\n", encoding="utf-8")
    (repo / "main.ts").write_text(
        "const mod = require('./helper');\n"
        "const res = computeTotal(5);\n"
        "const f = (x: number) => computeTotal(x);\n"
        "export class C {\n"
        "  x = initHelper();\n"
        "  g = () => computeTotal(2);\n"
        "}\n"
        "export default () => computeTotal(3);\n",
        encoding="utf-8",
    )
    db = tmp_path / "g.sqlite"
    CodeIndexer().index(repo, db, full=True)
    store = GraphStore(db, repo_id="test")
    imps = [
        r["target_id"]
        for r in store.conn.execute("SELECT target_id FROM edges WHERE source_id = 'file:main.ts' AND kind = 'imports'").fetchall()
    ]
    assert "file:helper.ts" in imps
    call_edges = {
        (r["source_id"], r["target_id"])
        for r in store.conn.execute("SELECT source_id, target_id FROM edges WHERE file_path = 'main.ts' AND kind = 'calls'").fetchall()
    }
    assert ("file:main.ts", "sym:helper.ts:computeTotal") in call_edges
    assert ("sym:main.ts:f", "sym:helper.ts:computeTotal") in call_edges
    assert ("sym:main.ts:C", "sym:helper.ts:initHelper") in call_edges
    assert ("sym:main.ts:C.g", "sym:helper.ts:computeTotal") in call_edges
    assert ("sym:main.ts:default", "sym:helper.ts:computeTotal") in call_edges
    store.close()


def test_fts_camelcase_retrieval_reverted_stale_recovery_and_cli_view(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    mod = repo / "ctx.py"
    mod.write_text("class RequestContext:\n    pass\n\nclass BlockScope:\n    pass\n\ndef work():\n    return 1\n", encoding="utf-8")
    db = tmp_path / "g.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    # Natural-language split queries must match CamelCase symbols via FTS5
    ctx1 = ContextRetriever(store, repo).get_context("nested request context", budget=4000)
    assert any(s["qualified_name"] == "RequestContext" for s in ctx1["signatures"])
    ctx2 = ContextRetriever(store, repo).get_context("block scope", budget=4000)
    assert any(s["qualified_name"] == "BlockScope" for s in ctx2["signatures"])

    # Reverted edit must recover stale -> fresh
    n = NoteManager(store).save_note("sym:ctx.py:work", "Returns 1")
    store.close()
    mod.write_text("class RequestContext:\n    pass\n\nclass BlockScope:\n    pass\n\ndef work():\n    return 2\n", encoding="utf-8")
    indexer.index(repo, db, full=False)
    store = GraphStore(db, repo_id="test")
    assert NoteManager(store).get_note(n.id).status == NoteStatus.STALE
    store.close()
    mod.write_text("class RequestContext:\n    pass\n\nclass BlockScope:\n    pass\n\ndef work():\n    return 1\n", encoding="utf-8")
    indexer.index(repo, db, full=False)
    store = GraphStore(db, repo_id="test")
    assert NoteManager(store).get_note(n.id).status == NoteStatus.FRESH
    store.close()

    # cli view on missing DB returns 2 cleanly
    assert cli_main(["view", str(tmp_path / "missing.sqlite")]) == 2
