"""Lightweight local HTTP graph viewer for Agent Buddy."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from agent_buddy.notes import NoteManager
from agent_buddy.store import GraphStore

_INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Agent Buddy Graph Viewer</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 24px; background: #0f172a; color: #e2e8f0; }
    h1 { margin-top: 0; font-size: 20px; }
    .bar { display: flex; gap: 12px; margin-bottom: 16px; align-items: center; }
    input, select { padding: 8px 10px; border-radius: 6px; border: 1px solid #334155; background: #1e293b; color: #f8fafc; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 14px; max-height: 70vh; overflow: auto; }
    .row { padding: 6px 0; border-bottom: 1px solid #334155; font-size: 13px; }
    .badge { display: inline-block; padding: 2px 6px; border-radius: 4px; font-size: 11px; margin-right: 6px; background: #334155; }
    .fresh { background: #166534; } .stale { background: #991b1b; } .check { background: #92400e; }
    .deleted_target { background: #7f1d1d; } .superseded { background: #475569; }
  </style>
</head>
<body>
  <h1>Agent Buddy Code Graph</h1>
  <div class="bar">
    <input id="q" placeholder="Filter symbols / files / notes..." size="36" />
    <select id="kind"><option value="">All kinds</option><option>File</option><option>Symbol</option><option>Test</option></select>
    <span id="summary"></span>
  </div>
  <div class="grid">
    <div class="card"><h3>Nodes</h3><div id="nodes"></div></div>
    <div class="card"><h3>Notes &amp; Decisions</h3><div id="notes"></div></div>
  </div>
  <script>
    let DATA = { nodes: [], notes: [], decisions: [], stats: {} };
    function esc(s) {
      return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }
    function render() {
      const q = document.getElementById('q').value.toLowerCase();
      const k = document.getElementById('kind').value;
      const nodes = DATA.nodes.filter(n => (!k || n.kind === k) && (!q || (n.qualified_name + ' ' + n.file_path).toLowerCase().includes(q))).slice(0, 200);
      document.getElementById('nodes').innerHTML = nodes.map(n =>
        `<div class="row"><span class="badge">${esc(n.kind)}</span><b>${esc(n.qualified_name)}</b> <small>${esc(n.file_path)}${n.start_line ? ':' + esc(n.start_line) : ''}</small></div>`
      ).join('');
      const notes = DATA.notes.filter(n => !q || (n.text + ' ' + n.target_id).toLowerCase().includes(q));
      const decs = (DATA.decisions || []).filter(d => !q || (d.choice + ' ' + d.rationale + ' ' + d.target_id).toLowerCase().includes(q));
      document.getElementById('notes').innerHTML = notes.map(n =>
        `<div class="row"><span class="badge ${esc(n.status)}">${esc(n.status)}</span><b>${esc(n.target_id)}</b><div>${esc(n.text)}</div></div>`
      ).join('') + decs.map(d =>
        `<div class="row"><span class="badge ${esc(d.status)}">decision:${esc(d.status)}</span><b>${esc(d.target_id)}</b><div><b>${esc(d.choice)}</b>: ${esc(d.rationale)}</div></div>`
      ).join('');
    }
    fetch('/api/graph').then(r => r.json()).then(d => {
      DATA = d;
      const totalNodes = d.total_node_count ?? d.nodes.length;
      document.getElementById('summary').textContent = `Files: ${d.stats.files} | Nodes: ${d.nodes.length}/${totalNodes} | Edges: ${d.edge_count} | Notes: ${d.notes.length} | Decisions: ${(d.decisions || []).length}`;
      render();
    });
    document.getElementById('q').addEventListener('input', render);
    document.getElementById('kind').addEventListener('change', render);
  </script>
</body>
</html>
"""


def build_graph_payload(db_path: Path) -> dict[str, Any]:
    """Read nodes, edges, notes, and decisions from SQLite for the viewer API."""
    store = GraphStore(db_path.resolve(), repo_id="viewer", read_only=True)
    try:
        stats = store.stats()
        total_node_count = store.conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        nodes = [
            dict(r)
            for r in store.conn.execute(
                "SELECT id, kind, name, qualified_name, symbol_kind, signature, file_path, start_line, end_line FROM nodes LIMIT 5000"
            ).fetchall()
        ]
        edge_count = store.conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        nm = NoteManager(store)
        notes = [{**n.__dict__, "status": n.status.value} for n in nm.list_notes(include_superseded=True)]
        decisions = [{**d.__dict__, "status": d.status.value} for d in nm.list_decisions()]
        return {
            "stats": stats,
            "total_node_count": total_node_count,
            "nodes": nodes,
            "edge_count": edge_count,
            "notes": notes,
            "decisions": decisions,
        }
    finally:
        store.close()


def create_viewer_server(db_path: Path, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer serving the interactive graph viewer."""
    resolved = db_path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Graph database not found: {resolved}")

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            req_path = urlparse(self.path).path
            if req_path == "/api/graph":
                body = json.dumps(build_graph_payload(resolved)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if req_path.startswith("/api/"):
                body = json.dumps({"error": "Not found"}).encode("utf-8")
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = _INDEX_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    return ThreadingHTTPServer((host, port), _Handler)


def serve_viewer(db_path: Path, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Serve the graph viewer until interrupted."""
    server = create_viewer_server(db_path, host=host, port=port)
    print(f"Agent Buddy viewer listening on http://{host}:{server.server_port}/")
    try:
        server.serve_forever()
    finally:
        server.server_close()
