"""Note and Decision persistence, freshness invalidation, and caller-check logic."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid

from agent_buddy.models import (
    Confidence,
    DecisionRecord,
    EdgeKind,
    NodeKind,
    NoteRecord,
    NoteStatus,
)
from agent_buddy.store import GraphStore


def _row_to_note(row: sqlite3.Row) -> NoteRecord:
    return NoteRecord(
        id=row["id"],
        target_id=row["target_id"],
        text=row["text"],
        target_hash=row["target_hash"],
        status=NoteStatus(row["status"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        agent_name=row["agent_name"],
        session_id=row["session_id"],
        superseded_by=row["superseded_by"],
    )


def _row_to_decision(row: sqlite3.Row) -> DecisionRecord:
    return DecisionRecord(
        id=row["id"],
        target_id=row["target_id"],
        choice=row["choice"],
        rationale=row["rationale"],
        target_hash=row["target_hash"],
        status=NoteStatus(row["status"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        agent_name=row["agent_name"],
        session_id=row["session_id"],
    )


class NoteManager:
    """Manages Note and Decision records and their hash-based freshness."""

    def __init__(self, store: GraphStore) -> None:
        self.store = store

    def _get_target_info(self, target_id: str) -> tuple[str, str]:
        row = self.store.conn.execute(
            "SELECT kind, content_hash, file_path FROM nodes WHERE id = ?",
            (target_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Target node not found: {target_id}")
        if row["kind"] not in {NodeKind.FILE.value, NodeKind.SYMBOL.value}:
            raise ValueError(f"Target must be File or Symbol, got {row['kind']}")
        return row["content_hash"] or "", row["file_path"]

    def save_note(
        self,
        target_id: str,
        text: str,
        *,
        agent_name: str | None = None,
        session_id: str | None = None,
    ) -> NoteRecord:
        if not text or not text.strip():
            raise ValueError("Note text must not be empty")
        target_hash, file_path = self._get_target_info(target_id)
        now = time.time()
        note_id = f"note:{uuid.uuid4().hex[:12]}"
        conn = self.store.conn
        conn.execute(
            """
            INSERT INTO notes(id, target_id, text, target_hash, status, created_at, updated_at, agent_name, session_id, superseded_by)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (note_id, target_id, text, target_hash, NoteStatus.FRESH.value, now, now, agent_name, session_id),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO nodes(id, kind, name, qualified_name, symbol_kind, signature, file_path, start_line, end_line, content_hash, extra_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)
            """,
            (
                note_id,
                NodeKind.NOTE.value,
                note_id,
                note_id,
                "note",
                None,
                file_path,
                target_hash,
                json.dumps({"target_id": target_id, "status": NoteStatus.FRESH.value}),
            ),
        )
        conn.execute(
            """
            INSERT INTO edges(source_id, target_id, kind, confidence, target_raw, file_path, line)
            VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (note_id, target_id, EdgeKind.DESCRIBES.value, Confidence.EXACT.value, target_id, file_path),
        )
        conn.commit()
        return NoteRecord(
            id=note_id,
            target_id=target_id,
            text=text,
            target_hash=target_hash,
            status=NoteStatus.FRESH,
            created_at=now,
            updated_at=now,
            agent_name=agent_name,
            session_id=session_id,
        )

    def save_decision(
        self,
        target_id: str,
        choice: str,
        rationale: str,
        *,
        agent_name: str | None = None,
        session_id: str | None = None,
    ) -> DecisionRecord:
        if not choice or not choice.strip():
            raise ValueError("Decision choice must not be empty")
        target_hash, file_path = self._get_target_info(target_id)
        now = time.time()
        dec_id = f"dec:{uuid.uuid4().hex[:12]}"
        conn = self.store.conn
        conn.execute(
            """
            INSERT INTO decisions(id, target_id, choice, rationale, target_hash, status, created_at, updated_at, agent_name, session_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (dec_id, target_id, choice, rationale, target_hash, NoteStatus.FRESH.value, now, now, agent_name, session_id),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO nodes(id, kind, name, qualified_name, symbol_kind, signature, file_path, start_line, end_line, content_hash, extra_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)
            """,
            (
                dec_id,
                NodeKind.DECISION.value,
                dec_id,
                dec_id,
                "decision",
                choice,
                file_path,
                target_hash,
                json.dumps({"target_id": target_id, "status": NoteStatus.FRESH.value}),
            ),
        )
        conn.execute(
            """
            INSERT INTO edges(source_id, target_id, kind, confidence, target_raw, file_path, line)
            VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (dec_id, target_id, EdgeKind.CONSTRAINS.value, Confidence.EXACT.value, target_id, file_path),
        )
        conn.commit()
        return DecisionRecord(
            id=dec_id,
            target_id=target_id,
            choice=choice,
            rationale=rationale,
            target_hash=target_hash,
            status=NoteStatus.FRESH,
            created_at=now,
            updated_at=now,
            agent_name=agent_name,
            session_id=session_id,
        )

    def get_note(self, note_id: str) -> NoteRecord | None:
        row = self.store.conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        return _row_to_note(row) if row is not None else None

    def list_notes(
        self,
        *,
        target_id: str | None = None,
        status: NoteStatus | None = None,
        include_superseded: bool = False,
    ) -> list[NoteRecord]:
        clauses: list[str] = []
        params: list[str] = []
        if target_id is not None:
            clauses.append("target_id = ?")
            params.append(target_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        elif not include_superseded:
            clauses.append("status != ?")
            params.append(NoteStatus.SUPERSEDED.value)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.store.conn.execute(
            f"SELECT * FROM notes {where} ORDER BY created_at ASC", params
        ).fetchall()
        return [_row_to_note(r) for r in rows]

    def list_decisions(
        self,
        *,
        target_id: str | None = None,
        status: NoteStatus | None = None,
    ) -> list[DecisionRecord]:
        clauses: list[str] = []
        params: list[str] = []
        if target_id is not None:
            clauses.append("target_id = ?")
            params.append(target_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.store.conn.execute(
            f"SELECT * FROM decisions {where} ORDER BY created_at ASC", params
        ).fetchall()
        return [_row_to_decision(r) for r in rows]

    def refresh_note(self, note_id: str, new_text: str | None = None) -> NoteRecord:
        note = self.get_note(note_id)
        if note is None:
            raise ValueError(f"Note not found: {note_id}")
        if note.status == NoteStatus.SUPERSEDED:
            raise ValueError(f"Cannot refresh superseded note: {note_id}")
        if new_text is not None and not new_text.strip():
            raise ValueError("Note text must not be empty")
        current_hash, _ = self._get_target_info(note.target_id)
        now = time.time()
        text = new_text if new_text is not None else note.text
        self.store.conn.execute(
            """
            UPDATE notes
            SET text = ?, target_hash = ?, status = ?, updated_at = ?
            WHERE id = ?
            """,
            (text, current_hash, NoteStatus.FRESH.value, now, note_id),
        )
        self.store.conn.execute(
            "UPDATE nodes SET content_hash = ?, extra_json = ? WHERE id = ?",
            (current_hash, json.dumps({"target_id": note.target_id, "status": NoteStatus.FRESH.value}), note_id),
        )
        self.store.conn.commit()
        refreshed = self.get_note(note_id)
        assert refreshed is not None
        return refreshed

    def supersede_note(
        self,
        old_note_id: str,
        new_text: str,
        *,
        agent_name: str | None = None,
        session_id: str | None = None,
    ) -> NoteRecord:
        old_note = self.get_note(old_note_id)
        if old_note is None:
            raise ValueError(f"Note not found: {old_note_id}")
        if old_note.status == NoteStatus.SUPERSEDED:
            raise ValueError(f"Note is already superseded: {old_note_id}")
        new_note = self.save_note(
            old_note.target_id,
            new_text,
            agent_name=agent_name,
            session_id=session_id,
        )
        now = time.time()
        self.store.conn.execute(
            """
            UPDATE notes
            SET status = ?, superseded_by = ?, updated_at = ?
            WHERE id = ?
            """,
            (NoteStatus.SUPERSEDED.value, new_note.id, now, old_note_id),
        )
        self.store.conn.execute(
            "UPDATE nodes SET extra_json = ? WHERE id = ?",
            (json.dumps({"target_id": old_note.target_id, "status": NoteStatus.SUPERSEDED.value}), old_note_id),
        )
        self.store.conn.execute(
            "DELETE FROM edges WHERE source_id = ? AND kind = 'describes'",
            (old_note_id,),
        )
        self.store.conn.commit()
        return new_note

    def delete_note(self, note_id: str) -> bool:
        """Delete a note and its graph node/edge."""
        cur = self.store.conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
        self.store.conn.execute("DELETE FROM edges WHERE source_id = ? AND kind = 'describes'", (note_id,))
        self.store.conn.execute("DELETE FROM nodes WHERE id = ? AND kind = 'Note'", (note_id,))
        self.store.conn.commit()
        return cur.rowcount > 0

    def reconcile_freshness(
        self,
        extra_changed_targets: set[str] | None = None,
        extra_caller_ids: set[str] | None = None,
        newly_added_targets: set[str] | None = None,
    ) -> dict[str, int]:
        """Re-evaluate note and decision freshness after an index update.

        - Missing target -> deleted_target
        - Restored target -> fresh (if hash matches) or stale (if hash differs)
        - Changed target content_hash -> stale
        - Direct callers of any changed/deleted target -> fresh notes & decisions flagged as check
        """
        conn = self.store.conn
        now = time.time()
        node_rows = conn.execute(
            "SELECT id, content_hash, file_path FROM nodes WHERE kind IN ('File', 'Symbol')"
        ).fetchall()
        node_hashes = {r["id"]: r["content_hash"] for r in node_rows}
        node_files = {r["id"]: r["file_path"] for r in node_rows}

        changed_or_deleted: set[str] = set(extra_changed_targets or ())
        counts = {"stale": 0, "deleted_target": 0, "check": 0}

        notes = conn.execute(
            "SELECT id, target_id, target_hash, status FROM notes WHERE status != ?",
            (NoteStatus.SUPERSEDED.value,),
        ).fetchall()

        # Index symbols by content_hash for move/rename recovery (restricted to newly added targets when known)
        by_hash: dict[str, list[str]] = {}
        for nid, chash in node_hashes.items():
            if not chash:
                continue
            if newly_added_targets is not None and nid not in newly_added_targets:
                continue
            by_hash.setdefault(chash, []).append(nid)

        def _pick_move_target(old_tid: str, candidates: list[str]) -> str | None:
            if not candidates:
                return None
            if len(candidates) == 1:
                return candidates[0]
            old_sym = old_tid.rsplit(":", 1)[-1].split("#", 1)[0]
            name_matches = [c for c in candidates if c.rsplit(":", 1)[-1].split("#", 1)[0] == old_sym]
            return name_matches[0] if len(name_matches) == 1 else None

        for row in notes:
            tid = row["target_id"]
            if tid not in node_hashes:
                new_tid = (
                    _pick_move_target(tid, by_hash.get(row["target_hash"], []))
                    if row["status"] != NoteStatus.DELETED_TARGET.value
                    else None
                )
                if new_tid is not None:
                    new_fp = node_files.get(new_tid, "")
                    conn.execute(
                        "UPDATE notes SET target_id = ?, status = ?, updated_at = ? WHERE id = ?",
                        (new_tid, NoteStatus.FRESH.value, now, row["id"]),
                    )
                    conn.execute(
                        "UPDATE nodes SET file_path = ?, extra_json = ? WHERE id = ?",
                        (new_fp, json.dumps({"target_id": new_tid, "status": NoteStatus.FRESH.value}), row["id"]),
                    )
                    conn.execute(
                        "UPDATE edges SET target_id = ?, target_raw = ?, file_path = ? WHERE source_id = ? AND kind = 'describes'",
                        (new_tid, new_tid, new_fp, row["id"]),
                    )
                    continue
                if row["status"] != NoteStatus.DELETED_TARGET.value:
                    conn.execute(
                        "UPDATE notes SET status = ?, updated_at = ? WHERE id = ?",
                        (NoteStatus.DELETED_TARGET.value, now, row["id"]),
                    )
                    conn.execute(
                        "UPDATE nodes SET extra_json = ? WHERE id = ?",
                        (json.dumps({"target_id": tid, "status": NoteStatus.DELETED_TARGET.value}), row["id"]),
                    )
                    counts["deleted_target"] += 1
                changed_or_deleted.add(tid)
            elif node_hashes[tid] != row["target_hash"]:
                if row["status"] != NoteStatus.STALE.value:
                    conn.execute(
                        "UPDATE notes SET status = ?, updated_at = ? WHERE id = ?",
                        (NoteStatus.STALE.value, now, row["id"]),
                    )
                    conn.execute(
                        "UPDATE nodes SET extra_json = ? WHERE id = ?",
                        (json.dumps({"target_id": tid, "status": NoteStatus.STALE.value}), row["id"]),
                    )
                    counts["stale"] += 1
                changed_or_deleted.add(tid)
            elif row["status"] in {NoteStatus.DELETED_TARGET.value, NoteStatus.STALE.value}:
                conn.execute(
                    "UPDATE notes SET status = ?, updated_at = ? WHERE id = ?",
                    (NoteStatus.FRESH.value, now, row["id"]),
                )
                conn.execute(
                    "UPDATE nodes SET extra_json = ? WHERE id = ?",
                    (json.dumps({"target_id": tid, "status": NoteStatus.FRESH.value}), row["id"]),
                )

        # Also update Decision freshness (with move/rename recovery and restore)
        decisions = conn.execute("SELECT id, target_id, target_hash, status FROM decisions").fetchall()
        for row in decisions:
            tid = row["target_id"]
            if tid not in node_hashes:
                new_tid = (
                    _pick_move_target(tid, by_hash.get(row["target_hash"], []))
                    if row["status"] != NoteStatus.DELETED_TARGET.value
                    else None
                )
                if new_tid is not None:
                    new_fp = node_files.get(new_tid, "")
                    conn.execute(
                        "UPDATE decisions SET target_id = ?, status = ?, updated_at = ? WHERE id = ?",
                        (new_tid, NoteStatus.FRESH.value, now, row["id"]),
                    )
                    conn.execute(
                        "UPDATE nodes SET file_path = ?, extra_json = ? WHERE id = ?",
                        (new_fp, json.dumps({"target_id": new_tid, "status": NoteStatus.FRESH.value}), row["id"]),
                    )
                    conn.execute(
                        "UPDATE edges SET target_id = ?, target_raw = ?, file_path = ? WHERE source_id = ? AND kind = 'constrains'",
                        (new_tid, new_tid, new_fp, row["id"]),
                    )
                    continue
                if row["status"] != NoteStatus.DELETED_TARGET.value:
                    conn.execute(
                        "UPDATE decisions SET status = ?, updated_at = ? WHERE id = ?",
                        (NoteStatus.DELETED_TARGET.value, now, row["id"]),
                    )
                    conn.execute(
                        "UPDATE nodes SET extra_json = ? WHERE id = ?",
                        (json.dumps({"target_id": tid, "status": NoteStatus.DELETED_TARGET.value}), row["id"]),
                    )
                changed_or_deleted.add(tid)
            elif node_hashes[tid] != row["target_hash"]:
                if row["status"] != NoteStatus.STALE.value:
                    conn.execute(
                        "UPDATE decisions SET status = ?, updated_at = ? WHERE id = ?",
                        (NoteStatus.STALE.value, now, row["id"]),
                    )
                    conn.execute(
                        "UPDATE nodes SET extra_json = ? WHERE id = ?",
                        (json.dumps({"target_id": tid, "status": NoteStatus.STALE.value}), row["id"]),
                    )
                changed_or_deleted.add(tid)
            elif row["status"] in {NoteStatus.DELETED_TARGET.value, NoteStatus.STALE.value}:
                conn.execute(
                    "UPDATE decisions SET status = ?, updated_at = ? WHERE id = ?",
                    (NoteStatus.FRESH.value, now, row["id"]),
                )
                conn.execute(
                    "UPDATE nodes SET extra_json = ? WHERE id = ?",
                    (json.dumps({"target_id": tid, "status": NoteStatus.FRESH.value}), row["id"]),
                )

        # Flag fresh notes and decisions on direct callers of changed/deleted symbols as "check"
        caller_ids_set: set[str] = set(extra_caller_ids or ())
        if changed_or_deleted:
            changed_list = list(changed_or_deleted)
            for i in range(0, len(changed_list), 400):
                chunk = changed_list[i : i + 400]
                placeholders = ",".join("?" for _ in chunk)
                caller_rows = conn.execute(
                    f"""
                    SELECT DISTINCT source_id
                    FROM edges
                    WHERE kind = 'calls'
                      AND confidence IN ('exact', 'heuristic')
                      AND target_id IN ({placeholders})
                    """,
                    chunk,
                ).fetchall()
                caller_ids_set.update(r["source_id"] for r in caller_rows)
        if caller_ids_set:
            caller_ids = list(caller_ids_set)
            for i in range(0, len(caller_ids), 400):
                chunk = caller_ids[i : i + 400]
                c_placeholders = ",".join("?" for _ in chunk)
                note_rows = conn.execute(
                    f"SELECT id, target_id FROM notes WHERE status = ? AND target_id IN ({c_placeholders})",
                    [NoteStatus.FRESH.value, *chunk],
                ).fetchall()
                if note_rows:
                    cur = conn.execute(
                        f"UPDATE notes SET status = ?, updated_at = ? WHERE status = ? AND target_id IN ({c_placeholders})",
                        [NoteStatus.CHECK.value, now, NoteStatus.FRESH.value, *chunk],
                    )
                    counts["check"] += cur.rowcount
                    for nr in note_rows:
                        conn.execute(
                            "UPDATE nodes SET extra_json = ? WHERE id = ?",
                            (json.dumps({"target_id": nr["target_id"], "status": NoteStatus.CHECK.value}), nr["id"]),
                        )
                dec_rows = conn.execute(
                    f"SELECT id, target_id FROM decisions WHERE status = ? AND target_id IN ({c_placeholders})",
                    [NoteStatus.FRESH.value, *chunk],
                ).fetchall()
                if dec_rows:
                    conn.execute(
                        f"UPDATE decisions SET status = ?, updated_at = ? WHERE status = ? AND target_id IN ({c_placeholders})",
                        [NoteStatus.CHECK.value, now, NoteStatus.FRESH.value, *chunk],
                    )
                    for dr in dec_rows:
                        conn.execute(
                            "UPDATE nodes SET extra_json = ? WHERE id = ?",
                            (json.dumps({"target_id": dr["target_id"], "status": NoteStatus.CHECK.value}), dr["id"]),
                        )

        conn.commit()
        return counts
