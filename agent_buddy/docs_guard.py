"""Code-anchored documentation and agent-memory staleness linter (`CLAUDE.md`, `AGENTS.md`)."""

from __future__ import annotations

import difflib
import fnmatch
import json
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from agent_buddy.config import load_config
from agent_buddy.indexer import DEFAULT_EXCLUDE_DIRS, CodeIndexer
from agent_buddy.models import sha256_bytes
from agent_buddy.store import GraphStore

_ANCHOR_RE = re.compile(r"<!--\s*agent-buddy:\s*(.+?)\s*-->")
_BACKTICK_RE = re.compile(r"`([A-Za-z0-9_./:-]+)`")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")


def _update_fence(line: str, fence: tuple[str, int] | None) -> tuple[tuple[str, int] | None, bool]:
    m = _FENCE_RE.match(line)
    if not m:
        return fence, False
    token = m.group(1)
    ch, length = token[0], len(token)
    if fence is None:
        if ch == "`" and "`" in line[m.end() :]:
            return fence, False
        return (ch, length), True
    if ch == fence[0] and length >= fence[1] and line.strip() == token:
        return None, True
    return fence, False


def _split_target_mode(target_id: str) -> tuple[str, str]:
    """Split optional `?mode=signature` or `#signature` modifier from target_id."""
    if "?mode=" in target_id:
        base, q = target_id.split("?mode=", 1)
        mode = q.strip().lower()
        return base, ("signature" if mode == "signature" else "body")
    if target_id.endswith("#signature"):
        return target_id[: -len("#signature")], "signature"
    return target_id, "body"


@dataclass(frozen=True)
class DocAnchor:
    doc_path: str
    line: int
    anchor_key: str
    target_id: str


@dataclass(frozen=True)
class DocFinding:
    doc_path: str
    line: int
    anchor_key: str
    target_id: str
    status: str  # fresh | stale | check | deleted_target | unresolved_anchor | unlocked
    message: str
    moved_to: str | None = None
    changed_callees: tuple[str, ...] = ()


@dataclass(frozen=True)
class DocCheckReport:
    repo_root: str
    lock_file: str
    base_ref: str | None
    docs_scanned: int
    anchors_checked: int
    counts: dict[str, int]
    findings: list[DocFinding]
    exit_code: int
    strict: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo_root": self.repo_root,
            "lock_file": self.lock_file,
            "base_ref": self.base_ref,
            "docs_scanned": self.docs_scanned,
            "anchors_checked": self.anchors_checked,
            "counts": self.counts,
            "findings": [asdict(f) for f in self.findings],
            "exit_code": self.exit_code,
            "strict": self.strict,
        }


def _iter_doc_files(repo_root: Path, patterns: tuple[str, ...], exclude_dirs: frozenset[str]) -> list[Path]:
    found: set[Path] = set()
    for pat in patterns:
        for p in repo_root.glob(pat):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(repo_root).parts[:-1]
            if any(part in exclude_dirs for part in rel_parts):
                continue
            found.add(p)
    return sorted(found)


def parse_doc_anchors(
    repo_root: Path,
    doc_files: tuple[str, ...] | None = None,
    exclude_dirs: tuple[str, ...] = (),
) -> tuple[list[Path], list[DocAnchor]]:
    """Scan configured markdown files and extract `<!-- agent-buddy: ... -->` anchors."""
    cfg = load_config(repo_root)
    patterns = doc_files if doc_files is not None else cfg.doc_files
    excl = DEFAULT_EXCLUDE_DIRS | frozenset(exclude_dirs or cfg.exclude_dirs)
    paths = _iter_doc_files(repo_root, patterns, excl)
    anchors: list[DocAnchor] = []
    occ: dict[tuple[str, str], int] = {}

    for dp in paths:
        rel_doc = dp.relative_to(repo_root).as_posix()
        lines = dp.read_text(encoding="utf-8", errors="replace").splitlines()
        fence: tuple[str, int] | None = None
        for lineno, line in enumerate(lines, 1):
            fence, toggled = _update_fence(line, fence)
            if toggled or fence is not None:
                continue
            # Strip inline code spans so literal examples like `<!-- agent-buddy: ... -->` are ignored
            cleaned = re.sub(r"`[^`]*`", "", line)
            for match in _ANCHOR_RE.finditer(cleaned):
                raw_targets = [t.strip() for t in match.group(1).split(",") if t.strip()]
                for tid in raw_targets:
                    cnt = occ.get((rel_doc, tid), 0) + 1
                    occ[(rel_doc, tid)] = cnt
                    key = f"{rel_doc}::{tid}" if cnt == 1 else f"{rel_doc}::{tid}#{cnt}"
                    anchors.append(DocAnchor(doc_path=rel_doc, line=lineno, anchor_key=key, target_id=tid))
    return paths, anchors


def _collect_implicit_anchors(
    repo_root: Path,
    doc_paths: list[Path],
    store: GraphStore,
    explicit_anchors: list[DocAnchor],
) -> list[DocAnchor]:
    """Resolve unambiguous backticked identifiers in docs as zero-comment implicit anchors."""
    explicit_by_doc: dict[str, set[str]] = {}
    for a in explicit_anchors:
        base_id, _ = _split_target_mode(a.target_id)
        explicit_by_doc.setdefault(a.doc_path, set()).add(base_id)

    by_qname: dict[str, list[str]] = {}
    by_name: dict[str, list[str]] = {}
    by_file: dict[str, list[str]] = {}
    for r in store.conn.execute(
        "SELECT id, kind, name, qualified_name, file_path FROM nodes WHERE kind IN ('File', 'Symbol')"
    ).fetchall():
        if r["kind"] == "File":
            by_file.setdefault(r["file_path"], []).append(r["id"])
            by_file.setdefault(Path(r["file_path"]).name, []).append(r["id"])
        else:
            by_qname.setdefault(r["qualified_name"], []).append(r["id"])
            by_name.setdefault(r["name"], []).append(r["id"])

    implicit: list[DocAnchor] = []
    seen_doc_tid: set[tuple[str, str]] = set()
    for dp in doc_paths:
        rel_doc = dp.relative_to(repo_root).as_posix()
        already = explicit_by_doc.get(rel_doc, set())
        lines = dp.read_text(encoding="utf-8", errors="replace").splitlines()
        fence: tuple[str, int] | None = None
        for lineno, line in enumerate(lines, 1):
            fence, toggled = _update_fence(line, fence)
            if toggled or fence is not None or _ANCHOR_RE.search(line):
                continue
            for m in _BACKTICK_RE.finditer(line):
                tok = m.group(1)
                if len(tok) < 3:
                    continue
                tid: str | None = None
                if len(by_qname.get(tok, [])) == 1:
                    tid = by_qname[tok][0]
                elif len(by_name.get(tok, [])) == 1:
                    tid = by_name[tok][0]
                elif len(by_file.get(tok, [])) == 1:
                    tid = by_file[tok][0]
                if tid and tid not in already and (rel_doc, tid) not in seen_doc_tid:
                    seen_doc_tid.add((rel_doc, tid))
                    implicit.append(
                        DocAnchor(
                            doc_path=rel_doc,
                            line=lineno,
                            anchor_key=f"{rel_doc}::implicit::{tid}",
                            target_id=tid,
                        )
                    )
    return implicit


def _git_head_sha(repo_root: Path) -> str | None:
    res = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        return res.stdout.strip()
    return None


def _resolve_target_hash(
    target_id: str,
    node_hashes: dict[str, str],
    file_hashes: dict[str, str],
    sig_hashes: dict[str, str] | None = None,
) -> tuple[str | None, bool]:
    """Return (ast_hash, exists) for a `sym:...`, `file:...`, or `file:glob` target."""
    base_id, mode = _split_target_mode(target_id)
    if base_id.startswith("file:") and any(ch in base_id for ch in "*?[]"):
        pat = base_id[len("file:") :]
        matched = sorted((fp, h) for fp, h in file_hashes.items() if fnmatch.fnmatch(fp, pat))
        if not matched:
            return None, False
        combined = "\n".join(f"{fp}:{h}" for fp, h in matched).encode("utf-8")
        return sha256_bytes(combined), True
    if base_id in node_hashes:
        if mode == "signature" and sig_hashes is not None:
            return sig_hashes.get(base_id, node_hashes[base_id]), True
        return node_hashes[base_id], True
    return None, False


def _load_lockfile(lock_path: Path) -> dict[str, dict[str, Any]]:
    if not lock_path.is_file():
        return {}
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        anchors = data.get("anchors", {})
        return anchors if isinstance(anchors, dict) else {}
    except Exception:
        return {}


def _owned_descendants(store: GraphStore, root_ids: set[str]) -> dict[str, set[str]]:
    """Expand each anchor target_id across CONTAINS edges (e.g. File -> Class -> Method)."""
    contains_adj: dict[str, list[str]] = {}
    for er in store.conn.execute(
        "SELECT source_id, target_id FROM edges WHERE kind = 'contains' AND target_id IS NOT NULL"
    ).fetchall():
        contains_adj.setdefault(er["source_id"], []).append(er["target_id"])
    owned: dict[str, set[str]] = {}
    for rid in root_ids:
        seen: set[str] = {rid}
        stack = [rid]
        while stack:
            cur = stack.pop()
            for ch in contains_adj.get(cur, ()):
                if ch not in seen:
                    seen.add(ch)
                    stack.append(ch)
        owned[rid] = seen
    return owned


def _load_store_hashes(store: GraphStore) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    node_hashes: dict[str, str] = {}
    sig_hashes: dict[str, str] = {}
    for r in store.conn.execute(
        "SELECT id, content_hash, signature, name FROM nodes WHERE kind IN ('File', 'Symbol')"
    ).fetchall():
        node_hashes[r["id"]] = r["content_hash"]
        sig_text = r["signature"] or r["name"] or ""
        sig_hashes[r["id"]] = sha256_bytes(sig_text.encode("utf-8"))
    file_hashes = {
        r["file_path"]: r["content_hash"]
        for r in store.conn.execute("SELECT file_path, content_hash FROM files").fetchall()
    }
    return node_hashes, file_hashes, sig_hashes


def doc_sync(
    repo_root: Path,
    db_path: Path | None = None,
    *,
    implicit: bool = False,
) -> dict[str, Any]:
    """Index repository and write/update `.agent-buddy-lock.json` for all doc anchors."""
    root = repo_root.resolve()
    cfg = load_config(root)
    resolved_db = cfg.resolve_db_path(root, db_path)
    indexer = CodeIndexer(exclude_dirs=cfg.exclude_dirs)
    indexer.index(root, resolved_db, full=not resolved_db.exists())

    doc_paths, anchors = parse_doc_anchors(root, cfg.doc_files, cfg.exclude_dirs)
    store = GraphStore(resolved_db, repo_id=root.name, read_only=True)
    try:
        if implicit:
            anchors = [*anchors, *_collect_implicit_anchors(root, doc_paths, store, anchors)]
        node_hashes, file_hashes, sig_hashes = _load_store_hashes(store)
        anchor_bases = {_split_target_mode(a.target_id)[0] for a in anchors}
        owned_by_target = _owned_descendants(store, anchor_bases)
        raw_callees: dict[str, set[str]] = {}
        for er in store.conn.execute(
            "SELECT DISTINCT source_id, target_id FROM edges "
            "WHERE kind = 'calls' AND confidence IN ('exact', 'heuristic') AND target_id IS NOT NULL"
        ).fetchall():
            raw_callees.setdefault(er["source_id"], set()).add(er["target_id"])
        callees_by_caller: dict[str, dict[str, str]] = {}
        for tid, owned in owned_by_target.items():
            cmap: dict[str, str] = {}
            for src in owned:
                for dst in raw_callees.get(src, ()):
                    if dst not in owned:
                        th = node_hashes.get(dst)
                        if th:
                            cmap[dst] = th
            callees_by_caller[tid] = cmap
    finally:
        store.close()

    head_sha = _git_head_sha(root)
    locked: dict[str, dict[str, Any]] = {}
    unresolved: list[dict[str, Any]] = []
    for a in anchors:
        h, exists = _resolve_target_hash(a.target_id, node_hashes, file_hashes, sig_hashes)
        if not exists or h is None:
            unresolved.append({"doc_path": a.doc_path, "line": a.line, "target_id": a.target_id})
            continue
        base_id, mode = _split_target_mode(a.target_id)
        locked[a.anchor_key] = {
            "doc_path": a.doc_path,
            "target_id": a.target_id,
            "mode": mode,
            "ast_hash": h,
            "callee_hashes": dict(sorted(callees_by_caller.get(base_id, {}).items())),
            "locked_at_commit": head_sha,
        }

    lock_path = root / cfg.lock_file
    payload = {"version": 1, "anchors": dict(sorted(locked.items()))}
    lock_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return {
        "lock_file": str(lock_path),
        "docs_scanned": len(doc_paths),
        "anchors_locked": len(locked),
        "unresolved": unresolved,
    }


def _base_changed_symbols(
    repo_root: Path,
    base_ref: str,
    indexer: CodeIndexer,
    current_node_hashes: dict[str, str],
    current_sig_hashes: dict[str, str],
) -> tuple[set[str], set[str]]:
    """Compare merge-base `<base_ref>` versions of git-changed files in memory."""
    mb_res = subprocess.run(
        ["git", "merge-base", base_ref, "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    diff_target = mb_res.stdout.strip() if mb_res.returncode == 0 and mb_res.stdout.strip() else base_ref
    diff_res = subprocess.run(
        ["git", "diff", "--no-renames", "--name-only", "-z", diff_target],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if diff_res.returncode != 0:
        raise RuntimeError(f"git diff against {diff_target!r} failed: {diff_res.stderr.strip()}")

    changed_body: set[str] = set()
    changed_sigs: set[str] = set()
    for rel_path in [p for p in diff_res.stdout.split("\0") if p]:
        ext = Path(rel_path).suffix.lower()
        plugin = indexer._ext_map.get(ext)
        if plugin is None:
            continue
        show_res = subprocess.run(
            ["git", "show", f"{diff_target}:{rel_path}"],
            cwd=repo_root,
            capture_output=True,
        )
        if show_res.returncode != 0:
            for nid in current_node_hashes:
                if nid.startswith(f"sym:{rel_path}:") or nid == f"file:{rel_path}":
                    changed_body.add(nid)
                    changed_sigs.add(nid)
            continue
        parsed_base = plugin.parse_file(rel_path, show_res.stdout)
        base_f_id = f"file:{rel_path}"
        if current_node_hashes.get(base_f_id) != parsed_base.content_hash:
            changed_body.add(base_f_id)
        for sym in parsed_base.symbols:
            if current_node_hashes.get(sym.node_id) != sym.content_hash:
                changed_body.add(sym.node_id)
            base_sig_h = sha256_bytes((sym.signature or sym.name or "").encode("utf-8"))
            if current_sig_hashes.get(sym.node_id) != base_sig_h:
                changed_sigs.add(sym.node_id)
        base_ids = {s.node_id for s in parsed_base.symbols}
        for nid in current_node_hashes:
            if nid.startswith(f"sym:{rel_path}:") and nid not in base_ids:
                changed_body.add(nid)
                changed_sigs.add(nid)
    return changed_body, changed_sigs


def check_docs(
    repo_root: Path,
    db_path: Path | None = None,
    *,
    base_ref: str | None = None,
    strict: bool | None = None,
    auto_reindex: bool = True,
    store: GraphStore | None = None,
    implicit: bool = False,
) -> DocCheckReport:
    """Verify all anchored docs against `.agent-buddy-lock.json`, live AST hashes, and call graph."""
    root = repo_root.resolve()
    cfg = load_config(root)
    resolved_db = cfg.resolve_db_path(root, db_path)
    indexer = CodeIndexer(exclude_dirs=cfg.exclude_dirs)
    if auto_reindex or (store is None and not resolved_db.exists()):
        indexer.index(root, resolved_db, full=not resolved_db.exists())

    doc_paths, anchors = parse_doc_anchors(root, cfg.doc_files, cfg.exclude_dirs)
    lock_entries = _load_lockfile(root / cfg.lock_file)
    eff_strict = cfg.fail_on_check if strict is None else strict

    own_store = store is None
    active_store = store if store is not None else GraphStore(resolved_db, repo_id=root.name, read_only=True)
    try:
        if implicit:
            anchors = [*anchors, *_collect_implicit_anchors(root, doc_paths, active_store, anchors)]
        node_hashes, file_hashes, sig_hashes = _load_store_hashes(active_store)

        by_hash: dict[str, list[str]] = {}
        for nid, h in node_hashes.items():
            if h and nid.startswith("sym:"):
                by_hash.setdefault(h, []).append(nid)

        changed_targets: set[str] = set()
        changed_sig_targets: set[str] = set()
        if base_ref:
            c_body, c_sigs = _base_changed_symbols(root, base_ref, indexer, node_hashes, sig_hashes)
            changed_targets.update(c_body)
            changed_sig_targets.update(c_sigs)

        for a in anchors:
            entry = lock_entries.get(a.anchor_key)
            cur_h, exists = _resolve_target_hash(a.target_id, node_hashes, file_hashes, sig_hashes)
            if entry is not None:
                if not exists or cur_h != entry.get("ast_hash"):
                    changed_targets.add(_split_target_mode(a.target_id)[0])

        caller_to_changed_callees: dict[str, list[str]] = {}
        if changed_targets:
            anchor_bases = {_split_target_mode(a.target_id)[0] for a in anchors}
            owned_by_target = _owned_descendants(active_store, anchor_bases)
            raw_changed_by_src: dict[str, set[str]] = {}
            clist = sorted(changed_targets)
            for i in range(0, len(clist), 400):
                chunk = clist[i : i + 400]
                ph = ",".join("?" for _ in chunk)
                for er in active_store.conn.execute(
                    f"""
                    SELECT DISTINCT source_id, target_id
                    FROM edges
                    WHERE kind = 'calls'
                      AND confidence IN ('exact', 'heuristic')
                      AND target_id IN ({ph})
                    """,
                    chunk,
                ).fetchall():
                    raw_changed_by_src.setdefault(er["source_id"], set()).add(er["target_id"])
            for tid, owned in owned_by_target.items():
                hits: list[str] = []
                for src in owned:
                    for dst in raw_changed_by_src.get(src, ()):
                        if dst not in owned:
                            hits.append(dst)
                if hits:
                    caller_to_changed_callees[tid] = hits
    finally:
        if own_store:
            active_store.close()

    findings: list[DocFinding] = []
    counts = {
        "fresh": 0,
        "stale": 0,
        "check": 0,
        "deleted_target": 0,
        "unresolved_anchor": 0,
        "unlocked": 0,
    }

    for a in anchors:
        base_id, mode = _split_target_mode(a.target_id)
        cur_h, exists = _resolve_target_hash(a.target_id, node_hashes, file_hashes, sig_hashes)
        entry = lock_entries.get(a.anchor_key)

        if not exists:
            if entry is not None:
                cands = by_hash.get(entry.get("ast_hash", ""), [])
                moved_to = cands[0] if len(cands) == 1 else None
                if moved_to is None and base_id.startswith("sym:"):
                    old_q = base_id.rsplit(":", 1)[-1].split("#", 1)[0]
                    q_cands = [
                        nid
                        for nid in node_hashes
                        if nid.startswith("sym:") and nid.rsplit(":", 1)[-1].split("#", 1)[0] == old_q
                    ]
                    if len(q_cands) == 1:
                        moved_to = q_cands[0]
                msg = (
                    f"Target '{a.target_id}' was deleted/moved (suggested move target: '{moved_to}')"
                    if moved_to
                    else f"Target '{a.target_id}' no longer exists in codebase"
                )
                status = "deleted_target"
                findings.append(DocFinding(a.doc_path, a.line, a.anchor_key, a.target_id, status, msg, moved_to=moved_to))
            else:
                status = "unresolved_anchor"
                findings.append(
                    DocFinding(
                        a.doc_path,
                        a.line,
                        a.anchor_key,
                        a.target_id,
                        status,
                        f"Anchor target '{a.target_id}' not found in codebase",
                    )
                )
            counts[status] += 1
            continue

        if entry is not None and cur_h != entry.get("ast_hash"):
            status = "stale"
            findings.append(
                DocFinding(
                    a.doc_path,
                    a.line,
                    a.anchor_key,
                    a.target_id,
                    status,
                    f"Target '{a.target_id}' {'signature' if mode == 'signature' else 'AST hash'} changed since lock; doc may be stale",
                )
            )
            counts[status] += 1
            continue

        if entry is None and base_ref:
            is_glob = base_id.startswith("file:") and any(ch in base_id for ch in "*?[]")
            glob_hit = is_glob and any(
                fnmatch.fnmatch(t[5:], base_id[5:])
                for t in changed_targets
                if t.startswith("file:")
            )
            direct_hit = (base_id in changed_sig_targets) if mode == "signature" else (base_id in changed_targets)
            if direct_hit or glob_hit:
                status = "stale"
                findings.append(
                    DocFinding(
                        a.doc_path,
                        a.line,
                        a.anchor_key,
                        a.target_id,
                        status,
                        f"Target '{a.target_id}' changed vs {base_ref}; doc may be stale",
                    )
                )
                counts[status] += 1
                continue

        if entry is not None and isinstance(entry.get("callee_hashes"), dict):
            callees = tuple(
                sorted(
                    cid
                    for cid, old_h in entry["callee_hashes"].items()
                    if node_hashes.get(cid) != old_h
                )
            )
        else:
            callees = tuple(sorted(set(caller_to_changed_callees.get(base_id, ()))))

        if callees:
            status = "check"
            findings.append(
                DocFinding(
                    a.doc_path,
                    a.line,
                    a.anchor_key,
                    a.target_id,
                    status,
                    f"Direct callee(s) changed: {', '.join(callees)}",
                    changed_callees=callees,
                )
            )
            counts[status] += 1
            continue

        if entry is None and not base_ref:
            status = "unlocked"
            findings.append(
                DocFinding(
                    a.doc_path,
                    a.line,
                    a.anchor_key,
                    a.target_id,
                    status,
                    f"Anchor '{a.target_id}' is valid but missing from {cfg.lock_file}; run `agent-buddy doc-sync`",
                )
            )
            counts[status] += 1
            continue

        status = "fresh"
        findings.append(
            DocFinding(
                a.doc_path,
                a.line,
                a.anchor_key,
                a.target_id,
                status,
                f"Target '{a.target_id}' is fresh",
            )
        )
        counts[status] += 1

    fail_statuses = {"stale", "deleted_target", "unresolved_anchor"}
    if eff_strict:
        fail_statuses.add("check")
    exit_code = 1 if any(f.status in fail_statuses for f in findings) else 0

    return DocCheckReport(
        repo_root=str(root),
        lock_file=cfg.lock_file,
        base_ref=base_ref,
        docs_scanned=len(doc_paths),
        anchors_checked=len(anchors),
        counts=counts,
        findings=findings,
        exit_code=exit_code,
        strict=eff_strict,
    )


def doc_suggest(
    repo_root: Path,
    db_path: Path | None = None,
    *,
    apply: bool = False,
    dry_run: bool = False,
) -> list[dict[str, Any]] | dict[str, Any]:
    """Suggest (and optionally insert) `<!-- agent-buddy: ... -->` anchors for markdown docs."""
    root = repo_root.resolve()
    cfg = load_config(root)
    resolved_db = cfg.resolve_db_path(root, db_path)
    indexer = CodeIndexer(exclude_dirs=cfg.exclude_dirs)
    indexer.index(root, resolved_db, full=not resolved_db.exists())

    doc_paths, existing_anchors = parse_doc_anchors(root, cfg.doc_files, cfg.exclude_dirs)
    anchored_by_doc: dict[str, set[str]] = {}
    for a in existing_anchors:
        anchored_by_doc.setdefault(a.doc_path, set()).add(_split_target_mode(a.target_id)[0])

    store = GraphStore(resolved_db, repo_id=root.name, read_only=True)
    try:
        by_qname: dict[str, list[str]] = {}
        by_name: dict[str, list[str]] = {}
        by_file: dict[str, list[str]] = {}
        for r in store.conn.execute(
            "SELECT id, kind, name, qualified_name, file_path FROM nodes WHERE kind IN ('File', 'Symbol')"
        ).fetchall():
            if r["kind"] == "File":
                by_file.setdefault(r["file_path"], []).append(r["id"])
                by_file.setdefault(Path(r["file_path"]).name, []).append(r["id"])
            else:
                by_qname.setdefault(r["qualified_name"], []).append(r["id"])
                by_name.setdefault(r["name"], []).append(r["id"])
    finally:
        store.close()

    suggestions: list[dict[str, Any]] = []
    seen_sugg: set[tuple[str, str]] = set()
    for dp in doc_paths:
        rel_doc = dp.relative_to(root).as_posix()
        already = anchored_by_doc.get(rel_doc, set())
        lines = dp.read_text(encoding="utf-8", errors="replace").splitlines()
        fence: tuple[str, int] | None = None
        for lineno, line in enumerate(lines, 1):
            fence, toggled = _update_fence(line, fence)
            if toggled or fence is not None:
                continue
            if _ANCHOR_RE.search(line):
                continue
            for m in _BACKTICK_RE.finditer(line):
                tok = m.group(1)
                if len(tok) < 3:
                    continue
                target_id: str | None = None
                if len(by_qname.get(tok, [])) == 1:
                    target_id = by_qname[tok][0]
                elif len(by_name.get(tok, [])) == 1:
                    target_id = by_name[tok][0]
                elif len(by_file.get(tok, [])) == 1:
                    target_id = by_file[tok][0]
                if target_id and target_id not in already and (rel_doc, target_id) not in seen_sugg:
                    seen_sugg.add((rel_doc, target_id))
                    suggestions.append(
                        {
                            "doc_path": rel_doc,
                            "line": lineno,
                            "identifier": tok,
                            "target_id": target_id,
                            "comment": f"<!-- agent-buddy: {target_id} -->",
                        }
                    )

    if not apply and not dry_run:
        return suggestions

    by_doc_line: dict[str, dict[int, list[str]]] = {}
    for s in suggestions:
        by_doc_line.setdefault(s["doc_path"], {}).setdefault(s["line"], []).append(s["target_id"])

    files_updated: list[str] = []
    diffs: list[str] = []
    for rel_doc, line_map in sorted(by_doc_line.items()):
        dp = root / rel_doc
        orig_text = dp.read_text(encoding="utf-8", errors="replace")
        orig_lines = orig_text.splitlines(keepends=True)
        new_lines: list[str] = []
        for idx, raw_line in enumerate(orig_lines, 1):
            if idx in line_map:
                indent = raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]
                targets = ", ".join(line_map[idx])
                new_lines.append(f"{indent}<!-- agent-buddy: {targets} -->\n")
            new_lines.append(raw_line)
        new_text = "".join(new_lines)
        if new_text != orig_text:
            files_updated.append(rel_doc)
            if dry_run:
                diffs.append(
                    "".join(
                        difflib.unified_diff(
                            orig_text.splitlines(keepends=True),
                            new_text.splitlines(keepends=True),
                            fromfile=f"a/{rel_doc}",
                            tofile=f"b/{rel_doc}",
                        )
                    )
                )
            elif apply:
                dp.write_text(new_text, encoding="utf-8")

    return {
        "applied": bool(apply and not dry_run),
        "dry_run": dry_run,
        "files_updated": files_updated,
        "suggestions_count": len(suggestions),
        "suggestions": suggestions,
        "diff": "\n".join(diffs) if dry_run else "",
    }


def doc_fix(
    repo_root: Path,
    db_path: Path | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Rewrite moved `deleted_target` anchors in Markdown files and re-run `doc_sync`."""
    root = repo_root.resolve()
    rep = check_docs(root, db_path=db_path)
    rewrites_by_doc: dict[str, dict[int, list[tuple[str, str]]]] = {}
    for f in rep.findings:
        if f.status == "deleted_target" and f.moved_to:
            base_id, mode = _split_target_mode(f.target_id)
            new_tid = f"{f.moved_to}?mode=signature" if mode == "signature" else f.moved_to
            rewrites_by_doc.setdefault(f.doc_path, {}).setdefault(f.line, []).append((f.target_id, new_tid))

    files_updated: list[str] = []
    diffs: list[str] = []
    fixed_count = 0
    for rel_doc, line_map in sorted(rewrites_by_doc.items()):
        dp = root / rel_doc
        orig_text = dp.read_text(encoding="utf-8", errors="replace")
        orig_lines = orig_text.splitlines(keepends=True)
        new_lines: list[str] = []
        for idx, raw_line in enumerate(orig_lines, 1):
            updated_line = raw_line
            if idx in line_map:
                for old_tid, new_tid in line_map[idx]:
                    pat = re.compile(
                        rf"(?<![^\s,:]){re.escape(old_tid)}(?=(?:\?mode=signature|#signature)?(?:[\s,]|-->|$))"
                    )
                    updated_line, n_subs = pat.subn(new_tid, updated_line, count=1)
                    if n_subs:
                        fixed_count += n_subs
            new_lines.append(updated_line)
        new_text = "".join(new_lines)
        if new_text != orig_text:
            files_updated.append(rel_doc)
            if dry_run:
                diffs.append(
                    "".join(
                        difflib.unified_diff(
                            orig_text.splitlines(keepends=True),
                            new_text.splitlines(keepends=True),
                            fromfile=f"a/{rel_doc}",
                            tofile=f"b/{rel_doc}",
                        )
                    )
                )
            else:
                dp.write_text(new_text, encoding="utf-8")

    sync_res = doc_sync(root, db_path=db_path) if (files_updated and not dry_run) else None
    return {
        "dry_run": dry_run,
        "fixed_anchors": fixed_count,
        "files_updated": files_updated,
        "sync": sync_res,
        "diff": "\n".join(diffs) if dry_run else "",
    }


def _gh_escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def format_report(report: DocCheckReport, fmt: str = "text", *, strict: bool | None = None) -> str:
    """Format DocCheckReport as human text, JSON, or GitHub Actions annotations."""
    eff_strict = report.strict if strict is None else strict
    if fmt == "json":
        return json.dumps(report.to_dict(), indent=2)
    if fmt == "github":
        lines: list[str] = []
        for f in report.findings:
            msg = _gh_escape(f.message)
            if f.status in {"stale", "deleted_target", "unresolved_anchor"} or (eff_strict and f.status == "check"):
                lines.append(f"::error file={f.doc_path},line={f.line}::[agent-buddy] {f.status}: {msg}")
            elif f.status in {"check", "unlocked"}:
                lines.append(f"::warning file={f.doc_path},line={f.line}::[agent-buddy] {f.status}: {msg}")
        lines.append(
            f"Checked {report.anchors_checked} anchor(s) across {report.docs_scanned} doc(s): "
            f"fresh={report.counts['fresh']} stale={report.counts['stale']} "
            f"check={report.counts['check']} deleted={report.counts['deleted_target']} "
            f"unresolved={report.counts['unresolved_anchor']} unlocked={report.counts['unlocked']}"
        )
        return "\n".join(lines)

    out = [
        f"Checked {report.anchors_checked} anchor(s) across {report.docs_scanned} doc(s) "
        f"(fresh={report.counts['fresh']}, stale={report.counts['stale']}, "
        f"check={report.counts['check']}, deleted={report.counts['deleted_target']}, "
        f"unresolved={report.counts['unresolved_anchor']}, unlocked={report.counts['unlocked']})"
    ]
    for f in report.findings:
        if f.status != "fresh":
            out.append(f"  [{f.status.upper()}] {f.doc_path}:{f.line} ({f.target_id}) - {f.message}")
    return "\n".join(out)


def doc_coverage(
    repo_root: Path,
    db_path: Path | None = None,
    *,
    top: int = 10,
    implicit: bool = False,
) -> dict[str, Any]:
    """Rank top most-called symbols that have no documentation anchor in CLAUDE.md/AGENTS.md."""
    root = repo_root.resolve()
    cfg = load_config(root)
    resolved_db = cfg.resolve_db_path(root, db_path)
    indexer = CodeIndexer(exclude_dirs=cfg.exclude_dirs)
    indexer.index(root, resolved_db, full=not resolved_db.exists())

    doc_paths, anchors = parse_doc_anchors(root, cfg.doc_files, cfg.exclude_dirs)
    store = GraphStore(resolved_db, repo_id=root.name, read_only=True)
    try:
        if implicit:
            anchors = [*anchors, *_collect_implicit_anchors(root, doc_paths, store, anchors)]
        anchor_bases = {_split_target_mode(a.target_id)[0] for a in anchors}
        owned_by_target = _owned_descendants(store, anchor_bases)
        covered_ids: set[str] = set()
        for owned in owned_by_target.values():
            covered_ids.update(owned)

        fan_in: dict[str, int] = {}
        for r in store.conn.execute(
            """
            SELECT target_id, COUNT(DISTINCT source_id) AS cnt
            FROM edges
            WHERE kind = 'calls' AND confidence IN ('exact', 'heuristic') AND target_id IS NOT NULL
            GROUP BY target_id
            """
        ).fetchall():
            fan_in[r["target_id"]] = int(r["cnt"])

        symbols = store.conn.execute(
            "SELECT id, qualified_name, symbol_kind, file_path, start_line FROM nodes WHERE kind = 'Symbol'"
        ).fetchall()
    finally:
        store.close()

    total_symbols = len(symbols)
    covered_symbols = sum(1 for s in symbols if s["id"] in covered_ids)
    undocumented = []
    for s in symbols:
        if s["id"] in covered_ids:
            continue
        undocumented.append(
            {
                "id": s["id"],
                "qualified_name": s["qualified_name"],
                "symbol_kind": s["symbol_kind"],
                "file_path": s["file_path"],
                "start_line": s["start_line"],
                "caller_count": fan_in.get(s["id"], 0),
                "suggested_anchor": f"<!-- agent-buddy: {s['id']} -->",
            }
        )
    undocumented.sort(key=lambda x: (-x["caller_count"], x["file_path"], x["start_line"] or 0))
    return {
        "repo_root": str(root),
        "docs_scanned": len(doc_paths),
        "total_symbols": total_symbols,
        "covered_symbols": covered_symbols,
        "coverage_pct": round((covered_symbols / total_symbols) * 100, 1) if total_symbols else 0.0,
        "blind_spots": undocumented[: max(1, top)],
    }


def format_coverage(cov: dict[str, Any], fmt: str = "text") -> str:
    if fmt == "json":
        return json.dumps(cov, indent=2)
    lines = [
        f"Doc Coverage: {cov['covered_symbols']}/{cov['total_symbols']} symbols ({cov['coverage_pct']}%) across {cov['docs_scanned']} doc(s)",
        f"Top {len(cov['blind_spots'])} undocumented high-fan-in symbols:",
    ]
    for idx, item in enumerate(cov["blind_spots"], 1):
        lines.append(
            f"  {idx:2d}. {item['qualified_name']} ({item['caller_count']} callers) — {item['file_path']}:{item['start_line']} | {item['suggested_anchor']}"
        )
    return "\n".join(lines)
