"""Tests for Phase 2: Notes, Decisions, hash freshness, caller-check, refresh, and supersede."""

from pathlib import Path

from agent_buddy.indexer import CodeIndexer
from agent_buddy.models import NoteStatus
from agent_buddy.notes import NoteManager
from agent_buddy.store import GraphStore


def test_note_fresh_stale_caller_check_refresh_and_supersede(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "lib.py").write_text(
        "def helper(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    (repo / "caller.py").write_text(
        "from lib import helper\n\ndef compute(v: int) -> int:\n    return helper(v) * 2\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "graph.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db_path, full=True)

    store = GraphStore(db_path, repo_id="test")
    nm = NoteManager(store)

    helper_id = store.find_symbols("helper")[0]["id"]
    compute_id = store.find_symbols("compute")[0]["id"]

    note_helper = nm.save_note(
        helper_id,
        "Adds 1 to x.",
        agent_name="agy",
        session_id="sess-1",
    )
    note_caller = nm.save_note(
        compute_id,
        "Doubles helper(v).",
        agent_name="agy",
        session_id="sess-1",
    )
    dec_helper = nm.save_decision(
        helper_id,
        "Keep helper pure",
        "Callers assume no side effects.",
        agent_name="agy",
        session_id="sess-1",
    )

    assert note_helper.status == NoteStatus.FRESH
    assert note_caller.status == NoteStatus.FRESH
    assert dec_helper.status == NoteStatus.FRESH
    store.close()

    # Edit lib.py so helper's hash changes
    (repo / "lib.py").write_text(
        "def helper(x: int) -> int:\n    return x + 10\n",
        encoding="utf-8",
    )
    indexer.index(repo, db_path, full=False)

    store = GraphStore(db_path, repo_id="test")
    nm = NoteManager(store)
    updated_helper = nm.get_note(note_helper.id)
    updated_caller = nm.get_note(note_caller.id)
    updated_dec = nm.list_decisions(target_id=helper_id)[0]

    assert updated_helper is not None and updated_helper.status == NoteStatus.STALE
    assert updated_caller is not None and updated_caller.status == NoteStatus.CHECK
    assert updated_dec.status == NoteStatus.STALE

    # Refresh caller note -> fresh
    refreshed_caller = nm.refresh_note(note_caller.id)
    assert refreshed_caller.status == NoteStatus.FRESH

    # Supersede stale helper note -> old is superseded, new is fresh
    new_helper_note = nm.supersede_note(
        note_helper.id,
        "Adds 10 to x.",
        agent_name="agy",
        session_id="sess-2",
    )
    old_after = nm.get_note(note_helper.id)
    assert new_helper_note.status == NoteStatus.FRESH
    assert old_after is not None
    assert old_after.status == NoteStatus.SUPERSEDED
    assert old_after.superseded_by == new_helper_note.id

    # Default list_notes hides superseded unless requested
    visible = nm.list_notes(target_id=helper_id)
    assert [n.id for n in visible] == [new_helper_note.id]
    all_notes = nm.list_notes(target_id=helper_id, include_superseded=True)
    assert len(all_notes) == 2
    store.close()


def test_deleted_target_marks_note_deleted_target(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "temp_mod.py").write_text("def transient():\n    return 1\n", encoding="utf-8")
    db_path = tmp_path / "graph.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db_path, full=True)

    store = GraphStore(db_path, repo_id="test")
    nm = NoteManager(store)
    sym_id = store.find_symbols("transient")[0]["id"]
    note = nm.save_note(sym_id, "Temporary helper.")
    store.close()

    (repo / "temp_mod.py").unlink()
    indexer.index(repo, db_path, full=False)

    store = GraphStore(db_path, repo_id="test")
    nm = NoteManager(store)
    after = nm.get_note(note.id)
    assert after is not None
    assert after.status == NoteStatus.DELETED_TARGET
    store.close()
