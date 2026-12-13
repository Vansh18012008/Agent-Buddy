"""Tests for Phase 8: Go Tree-sitter plugin and local HTTP graph viewer."""

import json
import threading
import urllib.request
from pathlib import Path

from agent_buddy.indexer import CodeIndexer
from agent_buddy.models import SymbolKind
from agent_buddy.notes import NoteManager
from agent_buddy.plugins.go_plugin import GoPlugin
from agent_buddy.store import GraphStore
from agent_buddy.viewer import create_viewer_server


def test_go_plugin_structs_methods_imports_calls_and_tests() -> None:
    src = b'''package main

import (
\t"fmt"
)

type Server struct {
\tPort int
}

type Runner interface {
\tRun() error
}

func (s *Server) Start() {
\thelper()
\tfmt.Println(s.Port)
}

func helper() {}
'''
    res = GoPlugin().parse_file("cmd/server.go", src)
    assert res.has_syntax_errors is False
    assert res.is_test_file is False

    by_qname = {s.qualified_name: s for s in res.symbols}
    assert by_qname["Server"].kind == SymbolKind.CLASS
    assert by_qname["Runner"].kind == SymbolKind.INTERFACE
    assert by_qname["Server.Start"].kind == SymbolKind.METHOD
    assert by_qname["helper"].kind == SymbolKind.FUNCTION
    assert any(i.module_spec == "fmt" for i in res.imports)
    assert any(c.callee_name == "helper" for c in res.calls)

    test_src = b'''package main

import "testing"

func TestStart(t *testing.T) {
\thelper()
}
'''
    tres = GoPlugin().parse_file("cmd/server_test.go", test_src)
    assert tres.is_test_file is True
    assert len(tres.tests) == 1
    assert tres.tests[0].name == "TestStart"


def test_viewer_http_endpoints(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.go").write_text("package main\n\nfunc main() {}\n", encoding="utf-8")
    db = tmp_path / "graph.sqlite"
    CodeIndexer().index(repo, db, full=True)

    store = GraphStore(db, repo_id="test")
    main_id = store.find_symbols("main")[0]["id"]
    NoteManager(store).save_note(main_id, "Entrypoint.")
    store.close()

    server = create_viewer_server(db, host="127.0.0.1", port=0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        html = urllib.request.urlopen(base + "/").read().decode("utf-8")
        assert "Agent Buddy Code Graph" in html
        payload = json.loads(urllib.request.urlopen(base + "/api/graph").read().decode("utf-8"))
        assert payload["stats"]["files"] == 1
        assert len(payload["notes"]) == 1
    finally:
        server.shutdown()
        server.server_close()
