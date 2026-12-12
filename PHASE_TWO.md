# Phase 2: Notes and Freshness

## Status

Complete. `Note` and `Decision` persistence, hash-based freshness invalidation (`stale`, `deleted_target`), direct-caller `"check"` flagging, `refresh` / `supersede` operations, CLI commands, and tests are implemented and passing.

## Goal & Exit Check

Add persistent `Note` and `Decision` records linked to `File` or `Symbol` nodes in SQLite, with hash-based freshness invalidation, direct-caller `"check"` flagging, and explicit operations to save, list, retrieve, refresh, and supersede notes.

**Exit check:** code edits reliably change note status, and agents can distinguish current knowledge from potentially outdated knowledge.

## Schema & Data Model Additions

- **`NoteStatus`**: `fresh`, `stale`, `check`, `deleted_target`, `superseded`
- **`NoteRecord`** (stored in `notes` table + `Note` node / `describes` edge):
  - `id`: `note:<uuid_hex[:12]>`
  - `target_id`: `File` or `Symbol` node ID
  - `text`: note body
  - `target_hash`: `content_hash` of the target `File` or `Symbol` at creation/refresh time
  - `status`: `NoteStatus` (`fresh` on creation)
  - `created_at`, `updated_at`: UTC timestamps
  - `agent_name`, `session_id`: optional provenance
  - `superseded_by`: optional newer `Note` ID
- **`DecisionRecord`** (stored in `decisions` table + `Decision` node / `constrains` edge):
  - `id`: `dec:<uuid_hex[:12]>`
  - `target_id`: `File` or `Symbol` node ID
  - `choice`: concise decision statement
  - `rationale`: why the choice was made
  - `target_hash`, `status`, `created_at`, `agent_name`, `session_id`

## Freshness & Caller-Check Rules

1. **Direct target hash change:** When a `File` or `Symbol` is re-indexed and its `content_hash` differs from `note.target_hash` (and `note.status` is not `superseded`), mark `note.status = "stale"`.
2. **Deleted target:** When `target_id` no longer exists in `nodes` after indexing, mark `note.status = "deleted_target"` (preserving the note for auditability rather than silently dropping it).
3. **Direct caller flagging (`"check"`):** When a `Symbol` `S` changes (its `content_hash` changes or `S` is deleted), find all `Symbol` nodes `C` with a `calls` edge `C -> S` (`exact` or `heuristic`). Any `fresh` note attached to `C` is flagged `status = "check"` rather than declared false.
4. **Refresh & Supersede:**
   - `refresh_note(note_id, new_text=None)`: updates `target_hash` to the current target `content_hash` (if target exists), optionally updates `text`, and resets `status = "fresh"`.
   - `supersede_note(old_note_id, new_text, ...)`: creates a new `fresh` note on the same target (using its current `content_hash`), sets `old_note.status = "superseded"`, and links `old_note.superseded_by = new_note.id`.

## Verification Log

- **Full test suite:** `PYTHONPATH=. .venv/bin/python -m pytest -v` — **9 passed in 0.12s** (including `tests/test_notes_freshness.py` covering `fresh`, `stale`, `check` on direct callers, `deleted_target`, `refresh_note`, `supersede_note`, and `Decision` staleness).
