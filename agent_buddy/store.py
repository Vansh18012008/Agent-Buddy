"""SQLite persistence layer for the typed property graph."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from agent_buddy.models import (
    EdgeRecord,
    NodeKind,
    ParseResult,
    file_node_id,
)

SCHEMA_VERSION = 4

_IDENT_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")


def _fts_field(text: str) -> str:
    """Append CamelCase/snake_case split tokens so FTS5 unicode61 matches sub-words."""
    if not text:
        return ""
    parts = _IDENT_SPLIT_RE.findall(text)
    if not parts:
        return text
    joined = " ".join(parts)
    return f"{text} {joined}" if joined != text else text

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    file_path TEXT PRIMARY KEY,
    language TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    has_syntax_errors INTEGER NOT NULL DEFAULT 0,
    is_test_file INTEGER NOT NULL DEFAULT 0,
    indexed_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    qualified_name TEXT NOT NULL,
    symbol_kind TEXT,
    signature TEXT,
    file_path TEXT NOT NULL,
    start_line INTEGER,
    end_line INTEGER,
    content_hash TEXT,
    extra_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_nodes_file ON nodes(file_path);
CREATE INDEX IF NOT EXISTS idx_nodes_kind ON nodes(kind);
CREATE INDEX IF NOT EXISTS idx_nodes_name ON nodes(name);
CREATE INDEX IF NOT EXISTS idx_nodes_name_nocase ON nodes(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_nodes_qname ON nodes(qualified_name);

CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL,
    target_id TEXT,
    kind TEXT NOT NULL,
    confidence TEXT NOT NULL,
    target_raw TEXT NOT NULL DEFAULT '',
    file_path TEXT NOT NULL DEFAULT '',
    line INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);
CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
CREATE INDEX IF NOT EXISTS idx_edges_file ON edges(file_path);
CREATE INDEX IF NOT EXISTS idx_edges_kind ON edges(kind);

CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL,
    text TEXT NOT NULL,
    target_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    agent_name TEXT,
    session_id TEXT,
    superseded_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_notes_target ON notes(target_id);
CREATE INDEX IF NOT EXISTS idx_notes_status ON notes(status);

CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL,
    choice TEXT NOT NULL,
    rationale TEXT NOT NULL,
    target_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    agent_name TEXT,
    session_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_decisions_target ON decisions(target_id);
CREATE INDEX IF NOT EXISTS idx_decisions_status ON decisions(status);

CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
    id UNINDEXED,
    name,
    qualified_name,
    file_path,
    signature
);

CREATE TABLE IF NOT EXISTS fts_map (
    file_path TEXT NOT NULL,
    fts_rowid INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fts_map_file ON fts_map(file_path);

CREATE TABLE IF NOT EXISTS call_sites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    caller_id TEXT NOT NULL,
    callee_name TEXT NOT NULL,
    short_name TEXT NOT NULL,
    is_dynamic INTEGER NOT NULL DEFAULT 0,
    target_raw TEXT NOT NULL DEFAULT '',
    file_path TEXT NOT NULL,
    line INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_call_sites_file ON call_sites(file_path);
CREATE INDEX IF NOT EXISTS idx_call_sites_short ON call_sites(short_name);

CREATE TABLE IF NOT EXISTS file_imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path TEXT NOT NULL,
    module_spec TEXT NOT NULL,
    is_relative INTEGER NOT NULL DEFAULT 0,
    relative_level INTEGER NOT NULL DEFAULT 0,
    line INTEGER NOT NULL DEFAULT 0,
    imported_names_json TEXT NOT NULL DEFAULT '[]',
    aliases_json TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_file_imports_file ON file_imports(file_path);
"""


class GraphStore:
    """SQLite-backed typed property graph store with incremental updates."""

    def __init__(self, db_path: Path, repo_id: str, *, read_only: bool = False, check_same_thread: bool = True) -> None:
        self.db_path = db_path
        self.repo_id = repo_id
        self.read_only = read_only
        if read_only:
            if not self.db_path.exists():
                raise FileNotFoundError(f"Graph database not found: {self.db_path}")
            self.conn = sqlite3.connect(
                f"file:{self.db_path.resolve()}?mode=ro",
                uri=True,
                timeout=30.0,
                check_same_thread=check_same_thread,
            )
            self.conn.row_factory = sqlite3.Row
            try:
                self.conn.execute("PRAGMA busy_timeout=5000;")
                row = self.conn.execute("SELECT value FROM metadata WHERE key = 'schema_version'").fetchone()
                if row is not None and int(row["value"]) > SCHEMA_VERSION:
                    raise RuntimeError(
                        f"Database schema_version {row['value']} is newer than supported {SCHEMA_VERSION}"
                    )
            except Exception:
                self.conn.close()
                raise
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=check_same_thread)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self.conn.execute("PRAGMA busy_timeout=5000;")
        self.conn.executescript(SCHEMA_SQL)
        self._migrate_schema()
        self._init_metadata()

    def _migrate_schema(self) -> None:
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_nodes_name_nocase ON nodes(name COLLATE NOCASE)")
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(files)").fetchall()}
        if "mtime_ns" not in cols:
            self.conn.execute("ALTER TABLE files ADD COLUMN mtime_ns INTEGER NOT NULL DEFAULT 0")
        if "file_size" not in cols:
            self.conn.execute("ALTER TABLE files ADD COLUMN file_size INTEGER NOT NULL DEFAULT 0")
        imp_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(file_imports)").fetchall()}
        if "imported_names_json" not in imp_cols:
            self.conn.execute("ALTER TABLE file_imports ADD COLUMN imported_names_json TEXT NOT NULL DEFAULT '[]'")
        if "aliases_json" not in imp_cols:
            self.conn.execute("ALTER TABLE file_imports ADD COLUMN aliases_json TEXT NOT NULL DEFAULT '[]'")

    def _init_metadata(self) -> None:
        cur = self.conn.cursor()
        row = cur.execute("SELECT value FROM metadata WHERE key = 'schema_version'").fetchone()
        if row is not None and int(row["value"]) > SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema_version {row['value']} is newer than supported {SCHEMA_VERSION}"
            )
        if row is not None and int(row["value"]) < 3:
            cur.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES ('v3_rehash_pending', '1')"
            )
        if row is not None and int(row["value"]) < 4:
            self._rebuild_fts()
        cur.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        cur.execute(
            "INSERT OR IGNORE INTO metadata(key, value) VALUES ('repo_id', ?)",
            (self.repo_id,),
        )
        self.conn.commit()

    def _rebuild_fts(self) -> None:
        """Rebuild nodes_fts and fts_map from nodes with CamelCase/snake_case expansion."""
        self.conn.execute("DELETE FROM nodes_fts")
        self.conn.execute("DELETE FROM fts_map")
        rows = self.conn.execute(
            "SELECT id, name, qualified_name, file_path, signature FROM nodes WHERE kind IN ('File', 'Symbol', 'Test')"
        ).fetchall()
        if not rows:
            return
        self.conn.executemany(
            "INSERT INTO nodes_fts(id, name, qualified_name, file_path, signature) VALUES (?, ?, ?, ?, ?)",
            [
                (
                    r["id"],
                    _fts_field(r["name"] or ""),
                    _fts_field(r["qualified_name"] or ""),
                    r["file_path"] or "",
                    r["signature"] or "",
                )
                for r in rows
            ],
        )
        self.conn.execute(
            "INSERT INTO fts_map(file_path, fts_rowid) SELECT file_path, rowid FROM nodes_fts"
        )

    def close(self) -> None:
        self.conn.close()

    def get_metadata(self) -> dict[str, str]:
        rows = self.conn.execute("SELECT key, value FROM metadata").fetchall()
        return {r["key"]: r["value"] for r in rows}

    def get_file_stats(self) -> dict[str, tuple[str, int, int]]:
        rows = self.conn.execute(
            "SELECT file_path, content_hash, mtime_ns, file_size FROM files"
        ).fetchall()
        return {
            r["file_path"]: (r["content_hash"], int(r["mtime_ns"] or 0), int(r["file_size"] or 0))
            for r in rows
        }

    def get_file_hashes(self) -> dict[str, str]:
        rows = self.conn.execute("SELECT file_path, content_hash FROM files").fetchall()
        return {r["file_path"]: r["content_hash"] for r in rows}

    def delete_file_records(self, file_path: str, *, keep_incoming: bool = False) -> None:
        """Remove file row, owned structural nodes, and structural edges."""
        owned_ids = [
            r["id"]
            for r in self.conn.execute(
                "SELECT id FROM nodes WHERE file_path = ? AND kind IN ('File', 'Symbol', 'Test')",
                (file_path,),
            ).fetchall()
        ]
        self.conn.execute(
            "DELETE FROM edges WHERE file_path = ? AND kind IN ('contains', 'imports', 'calls', 'tests')",
            (file_path,),
        )
        if owned_ids:
            for i in range(0, len(owned_ids), 400):
                chunk = owned_ids[i : i + 400]
                placeholders = ",".join("?" for _ in chunk)
                if keep_incoming:
                    self.conn.execute(
                        f"DELETE FROM edges WHERE kind IN ('contains', 'imports', 'calls', 'tests') "
                        f"AND source_id IN ({placeholders})",
                        chunk,
                    )
                else:
                    self.conn.execute(
                        f"DELETE FROM edges WHERE kind IN ('contains', 'imports', 'calls', 'tests') "
                        f"AND (source_id IN ({placeholders}) OR target_id IN ({placeholders}))",
                        chunk + chunk,
                    )
        self.conn.execute(
            "DELETE FROM nodes WHERE file_path = ? AND kind IN ('File', 'Symbol', 'Test')",
            (file_path,),
        )
        rowid_rows = self.conn.execute(
            "SELECT fts_rowid FROM fts_map WHERE file_path = ?", (file_path,)
        ).fetchall()
        if rowid_rows:
            rids = [r["fts_rowid"] for r in rowid_rows]
            for i in range(0, len(rids), 400):
                chunk = rids[i : i + 400]
                ph = ",".join("?" for _ in chunk)
                self.conn.execute(f"DELETE FROM nodes_fts WHERE rowid IN ({ph})", chunk)
            self.conn.execute("DELETE FROM fts_map WHERE file_path = ?", (file_path,))
        elif owned_ids:
            self.conn.execute("DELETE FROM nodes_fts WHERE file_path = ?", (file_path,))
        self.conn.execute("DELETE FROM call_sites WHERE file_path = ?", (file_path,))
        self.conn.execute("DELETE FROM file_imports WHERE file_path = ?", (file_path,))
        self.conn.execute("DELETE FROM files WHERE file_path = ?", (file_path,))

    def upsert_parsed_file(self, result: ParseResult, *, skip_delete: bool = False) -> None:
        """Replace file, symbol, and test nodes for a single parsed file."""
        if not skip_delete:
            self.delete_file_records(result.file_path, keep_incoming=True)
        now = time.time()
        self.conn.execute(
            """
            INSERT INTO files(file_path, language, content_hash, has_syntax_errors, is_test_file, indexed_at, mtime_ns, file_size)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                result.file_path,
                result.language,
                result.content_hash,
                int(result.has_syntax_errors),
                int(result.is_test_file),
                now,
                result.mtime_ns,
                result.file_size,
            ),
        )

        f_id = file_node_id(result.file_path)
        node_rows: list[tuple[Any, ...]] = [
            (
                f_id,
                NodeKind.FILE.value,
                Path(result.file_path).name,
                result.file_path,
                None,
                None,
                result.file_path,
                None,
                None,
                result.content_hash,
                json.dumps(
                    {
                        "language": result.language,
                        "has_syntax_errors": result.has_syntax_errors,
                        "is_test_file": result.is_test_file,
                    }
                ),
            )
        ]
        fts_rows: list[tuple[str, str, str, str, str]] = [
            (
                f_id,
                _fts_field(Path(result.file_path).name),
                _fts_field(result.file_path),
                result.file_path,
                "",
            )
        ]
        for sym in result.symbols:
            node_rows.append(
                (
                    sym.node_id,
                    NodeKind.SYMBOL.value,
                    sym.name,
                    sym.qualified_name,
                    sym.kind.value,
                    sym.signature,
                    sym.file_path,
                    sym.start_line,
                    sym.end_line,
                    sym.content_hash,
                    json.dumps({"bases": list(sym.bases)}) if sym.bases else None,
                )
            )
            fts_rows.append(
                (sym.node_id, _fts_field(sym.name), _fts_field(sym.qualified_name), sym.file_path, sym.signature)
            )
        for tst in result.tests:
            node_rows.append(
                (
                    tst.node_id,
                    NodeKind.TEST.value,
                    tst.name,
                    tst.qualified_name,
                    "test",
                    None,
                    tst.file_path,
                    tst.start_line,
                    tst.end_line,
                    tst.content_hash,
                    json.dumps({"last_result": tst.last_result}),
                )
            )
            fts_rows.append(
                (tst.node_id, _fts_field(tst.name), _fts_field(tst.qualified_name), tst.file_path, "")
            )

        self.conn.executemany(
            """
            INSERT OR REPLACE INTO nodes(id, kind, name, qualified_name, symbol_kind, signature, file_path, start_line, end_line, content_hash, extra_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            node_rows,
        )
        prev_max_rid = self.conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM nodes_fts").fetchone()[0]
        self.conn.executemany(
            "INSERT INTO nodes_fts(id, name, qualified_name, file_path, signature) VALUES (?, ?, ?, ?, ?)",
            fts_rows,
        )
        self.conn.execute(
            "INSERT INTO fts_map(file_path, fts_rowid) SELECT ?, rowid FROM nodes_fts WHERE rowid > ?",
            (result.file_path, prev_max_rid),
        )

        if result.imports:
            self.conn.executemany(
                "INSERT INTO file_imports(file_path, module_spec, is_relative, relative_level, line, imported_names_json, aliases_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        result.file_path,
                        imp.module_spec,
                        int(imp.is_relative),
                        imp.relative_level,
                        imp.line,
                        json.dumps(list(imp.imported_names)),
                        json.dumps([list(a) for a in imp.aliases]),
                    )
                    for imp in result.imports
                ],
            )
        if result.calls:
            self.conn.executemany(
                "INSERT INTO call_sites(caller_id, callee_name, short_name, is_dynamic, target_raw, file_path, line) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        c.caller_node_id,
                        c.callee_name,
                        c.callee_name.split(".")[-1] if c.callee_name else "",
                        int(c.is_dynamic),
                        c.target_raw,
                        result.file_path,
                        c.line,
                    )
                    for c in result.calls
                ],
            )

    def insert_edges(self, edges: list[EdgeRecord]) -> None:
        if not edges:
            return
        self.conn.executemany(
            """
            INSERT INTO edges(source_id, target_id, kind, confidence, target_raw, file_path, line)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    e.source_id,
                    e.target_id,
                    e.kind.value,
                    e.confidence.value,
                    e.target_raw,
                    e.file_path,
                    e.line,
                )
                for e in edges
            ],
        )

    def clear_derived_edges_for_files(self, file_paths: list[str]) -> None:
        """Clear derived structural edges for a specific subset of files."""
        if not file_paths:
            return
        for i in range(0, len(file_paths), 400):
            chunk = file_paths[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            self.conn.execute(
                f"DELETE FROM edges WHERE kind IN ('contains', 'imports', 'calls', 'tests') AND file_path IN ({ph})",
                chunk,
            )

    def clear_derived_edges(self) -> None:
        """Clear cross-file resolved structural edges before rebuilding edge links."""
        self.conn.execute("DELETE FROM edges WHERE kind IN ('contains', 'imports', 'calls', 'tests')")

    def commit(self) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES ('indexed_at', ?)",
            (str(time.time()),),
        )
        self.conn.commit()

    def _rebuild_fts(self) -> None:
        """Rebuild nodes_fts and fts_map from nodes with CamelCase/snake_case expansion."""
        self.conn.execute("DELETE FROM nodes_fts")
        self.conn.execute("DELETE FROM fts_map")
        rows = self.conn.execute(
            "SELECT id, name, qualified_name, file_path, signature FROM nodes WHERE kind IN ('File', 'Symbol', 'Test')"
        ).fetchall()
        if not rows:
            return
        self.conn.executemany(
            "INSERT INTO nodes_fts(id, name, qualified_name, file_path, signature) VALUES (?, ?, ?, ?, ?)",
            [
                (
                    r["id"],
                    _fts_field(r["name"] or ""),
                    _fts_field(r["qualified_name"] or ""),
                    r["file_path"] or "",
                    r["signature"] or "",
                )
                for r in rows
            ],
        )
        self.conn.execute(
            "INSERT INTO fts_map(file_path, fts_rowid) SELECT file_path, rowid FROM nodes_fts"
        )

    def get_all_nodes_for_linking(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT id, kind, name, qualified_name, symbol_kind, file_path, start_line, extra_json FROM nodes"
        ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        files_count = self.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        syntax_errors = self.conn.execute(
            "SELECT COUNT(*) FROM files WHERE has_syntax_errors = 1"
        ).fetchone()[0]
        nodes_by_kind = {
            r["kind"]: r["cnt"]
            for r in self.conn.execute(
                "SELECT kind, COUNT(*) AS cnt FROM nodes GROUP BY kind"
            ).fetchall()
        }
        edges_by_kind_conf = [
            {"kind": r["kind"], "confidence": r["confidence"], "count": r["cnt"]}
            for r in self.conn.execute(
                "SELECT kind, confidence, COUNT(*) AS cnt FROM edges GROUP BY kind, confidence ORDER BY kind, confidence"
            ).fetchall()
        ]
        return {
            "metadata": self.get_metadata(),
            "files": files_count,
            "files_with_syntax_errors": syntax_errors,
            "nodes": nodes_by_kind,
            "edges": edges_by_kind_conf,
        }

    def inspect_file(self, file_path: str) -> dict[str, Any]:
        nodes = [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM nodes WHERE file_path = ? ORDER BY start_line",
                (file_path,),
            ).fetchall()
        ]
        edges = [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM edges WHERE file_path = ? ORDER BY line, id",
                (file_path,),
            ).fetchall()
        ]
        return {"file_path": file_path, "nodes": nodes, "edges": edges}

    def search_fts(self, tokens: list[str], limit: int = 50) -> list[str]:
        """Return node IDs matching FTS5 BM25 over name, qualified_name, file_path, signature."""
        safe = ["".join(ch for ch in t if ch.isalnum() or ch == "_") for t in tokens if len(t) >= 3]
        if not safe:
            return []
        fts_query = " OR ".join(f'"{tok}"' for tok in dict.fromkeys(safe))
        try:
            rows = self.conn.execute(
                "SELECT id FROM nodes_fts WHERE nodes_fts MATCH ? ORDER BY rank LIMIT ?",
                (fts_query, limit),
            ).fetchall()
            return [r["id"] for r in rows]
        except sqlite3.OperationalError:
            return []

    def find_symbols(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        like = f"%{query}%"
        rows = self.conn.execute(
            """
            SELECT id, kind, name, qualified_name, symbol_kind, signature, file_path, start_line, end_line
            FROM nodes
            WHERE name LIKE ? OR qualified_name LIKE ?
            ORDER BY file_path, start_line
            LIMIT ?
            """,
            (like, like, limit),
        ).fetchall()
        return [dict(r) for r in rows]
