"""Project walker, incremental indexer, and cross-file edge resolver."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from agent_buddy.models import (
    Confidence,
    EdgeKind,
    EdgeRecord,
    NodeKind,
    file_node_id,
    sha256_bytes,
)
from agent_buddy.notes import NoteManager
from agent_buddy.plugins.base import LanguagePlugin
from agent_buddy.plugins.cpp_plugin import CppPlugin
from agent_buddy.plugins.go_plugin import GoPlugin
from agent_buddy.plugins.java_plugin import JavaPlugin
from agent_buddy.plugins.jsts_plugin import JavaScriptTypeScriptPlugin
from agent_buddy.plugins.python_plugin import PythonPlugin
from agent_buddy.plugins.rust_plugin import RustPlugin
from agent_buddy.store import GraphStore

DEFAULT_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        "coverage",
        ".next",
        ".turbo",
        ".agent-buddy",
    }
)

_COMMON_BUILTIN_OR_METHOD_NAMES: frozenset[str] = frozenset(
    {
        "open",
        "get",
        "set",
        "items",
        "keys",
        "values",
        "update",
        "close",
        "read",
        "write",
        "copy",
        "clear",
        "pop",
        "append",
        "extend",
        "format",
        "join",
        "split",
        "strip",
        "replace",
        "find",
        "index",
        "count",
        "sort",
        "reverse",
        "send",
        "run",
        "start",
        "stop",
        "load",
        "dump",
        "loads",
        "dumps",
        "next",
        "iter",
        "len",
        "str",
        "int",
        "list",
        "dict",
        "tuple",
        "bool",
        "type",
        "print",
        "super",
        "isinstance",
        "issubclass",
        "hasattr",
        "getattr",
        "setattr",
        "delattr",
        "map",
        "filter",
        "reduce",
        "zip",
        "enumerate",
        "any",
        "all",
        "min",
        "max",
        "sum",
        "sorted",
        "reversed",
        "range",
    }
)


@dataclass(frozen=True)
class IndexReport:
    """Summary of an indexing run."""

    repo_root: str
    db_path: str
    total_files_seen: int
    parsed_files: int
    skipped_unchanged: int
    deleted_files: int
    edges_written: int


class CodeIndexer:
    """Walks a repository, runs language plugins, and updates GraphStore."""

    def __init__(
        self,
        plugins: Iterable[LanguagePlugin] | None = None,
        exclude_dirs: Iterable[str] | None = None,
    ) -> None:
        self.plugins: list[LanguagePlugin] = list(
            plugins
            or [
                PythonPlugin(),
                JavaScriptTypeScriptPlugin(),
                GoPlugin(),
                RustPlugin(),
                JavaPlugin(),
                CppPlugin(),
            ]
        )
        self._ext_map: dict[str, LanguagePlugin] = {}
        for plugin in self.plugins:
            for ext in plugin.extensions:
                self._ext_map[ext.lower()] = plugin
        self.exclude_dirs = DEFAULT_EXCLUDE_DIRS | frozenset(exclude_dirs or ())

    def _iter_source_files(self, repo_root: Path) -> list[tuple[str, Path, LanguagePlugin]]:
        matched: list[tuple[str, Path, LanguagePlugin]] = []
        for dirpath, dirnames, filenames in os.walk(repo_root, topdown=True):
            dirnames[:] = sorted(
                d for d in dirnames if d not in self.exclude_dirs and not d.startswith(".tox")
            )
            for fname in sorted(filenames):
                ext = Path(fname).suffix.lower()
                plugin = self._ext_map.get(ext)
                if plugin is None:
                    continue
                full_path = Path(dirpath) / fname
                rel_path = full_path.relative_to(repo_root).as_posix()
                matched.append((rel_path, full_path, plugin))
        return matched

    def index(
        self,
        repo_root: Path,
        db_path: Path,
        *,
        full: bool = False,
        repo_id: str | None = None,
    ) -> IndexReport:
        repo_root = repo_root.resolve()
        rid = repo_id or f"{repo_root.name}:{sha256_bytes(str(repo_root).encode())[:12]}"
        store = GraphStore(db_path=db_path, repo_id=rid)
        try:
            prev_stats_for_v3 = store.get_file_stats()
            existing_stats = {} if full else prev_stats_for_v3
            v3_row = store.conn.execute(
                "SELECT value FROM metadata WHERE key = 'v3_rehash_pending'"
            ).fetchone()
            v3_rehash_pending = bool(v3_row is not None and v3_row["value"] == "1")
            v3_rehash_files: set[str] = set(prev_stats_for_v3.keys()) if v3_rehash_pending else set()

            source_files = self._iter_source_files(repo_root)
            seen_paths = {rel for rel, _, _ in source_files}
            deleted_paths = sorted(set(existing_stats.keys()) - seen_paths)

            # Determine which files actually need re-parsing before touching old records
            to_parse: list[tuple[str, Path, LanguagePlugin, os.stat_result, bytes | None]] = []
            v3_unchanged_files: set[str] = set()
            skipped_count = 0
            for rel_path, full_path, plugin in source_files:
                try:
                    st = full_path.stat()
                except OSError:
                    continue
                is_v3_forced = rel_path in v3_rehash_files
                prev = None if is_v3_forced else existing_stats.get(rel_path)
                if not full and prev is not None and prev[1] == st.st_mtime_ns and prev[2] == st.st_size and st.st_mtime_ns != 0:
                    skipped_count += 1
                    continue
                try:
                    raw_bytes = full_path.read_bytes()
                except OSError:
                    continue
                content_hash = sha256_bytes(raw_bytes)
                if is_v3_forced:
                    orig_prev = prev_stats_for_v3.get(rel_path)
                    if orig_prev is not None and orig_prev[0] == content_hash:
                        v3_unchanged_files.add(rel_path)
                if not full and prev is not None and prev[0] == content_hash:
                    store.conn.execute(
                        "UPDATE files SET mtime_ns = ?, file_size = ? WHERE file_path = ?",
                        (st.st_mtime_ns, st.st_size, rel_path),
                    )
                    skipped_count += 1
                    continue
                to_parse.append((rel_path, full_path, plugin, st, raw_bytes))

            parsed_paths = [rel for rel, _, _, _, _ in to_parse]
            touched_paths = sorted(set(parsed_paths) | set(deleted_paths))

            if not full and not touched_paths:
                if v3_rehash_pending:
                    store.conn.execute(
                        "INSERT OR REPLACE INTO metadata(key, value) VALUES ('v3_rehash_pending', '0')"
                    )
                store.commit()
                return IndexReport(
                    repo_root=str(repo_root),
                    db_path=str(db_path),
                    total_files_seen=len(source_files),
                    parsed_files=0,
                    skipped_unchanged=skipped_count,
                    deleted_files=0,
                    edges_written=0,
                )

            # Snapshot old hashes and callers only for touched files (or all on full=True)
            if full:
                old_node_hashes = {
                    r["id"]: r["content_hash"]
                    for r in store.conn.execute(
                        "SELECT id, content_hash FROM nodes WHERE kind IN ('File', 'Symbol')"
                    ).fetchall()
                }
                old_callers_by_target: dict[str, set[str]] = {}
                for er in store.conn.execute(
                    "SELECT source_id, target_id FROM edges WHERE kind = 'calls' AND confidence IN ('exact', 'heuristic') AND target_id IS NOT NULL"
                ).fetchall():
                    old_callers_by_target.setdefault(er["target_id"], set()).add(er["source_id"])
                for old_path in list(store.get_file_hashes().keys()):
                    store.delete_file_records(old_path)
            else:
                old_node_hashes = {}
                old_callers_by_target = {}
                old_syms_by_file: dict[str, set[tuple[str, str, str, tuple[str, ...]]]] = {}
                for i in range(0, len(touched_paths), 400):
                    chunk = touched_paths[i : i + 400]
                    ph = ",".join("?" for _ in chunk)
                    for r in store.conn.execute(
                        f"SELECT id, kind, name, qualified_name, file_path, content_hash, extra_json FROM nodes WHERE kind IN ('File', 'Symbol') AND file_path IN ({ph})",
                        chunk,
                    ).fetchall():
                        old_node_hashes[r["id"]] = r["content_hash"]
                        if r["kind"] == NodeKind.SYMBOL.value:
                            bases_t: tuple[str, ...] = ()
                            if r["extra_json"]:
                                try:
                                    bases_t = tuple(json.loads(r["extra_json"]).get("bases", ()))
                                except Exception:
                                    pass
                            old_syms_by_file.setdefault(r["file_path"], set()).add(
                                (r["id"], r["name"], r["qualified_name"], bases_t)
                            )
                old_ids = list(old_node_hashes.keys())
                for i in range(0, len(old_ids), 400):
                    chunk = old_ids[i : i + 400]
                    ph = ",".join("?" for _ in chunk)
                    for er in store.conn.execute(
                        f"SELECT source_id, target_id FROM edges WHERE kind = 'calls' AND confidence IN ('exact', 'heuristic') AND target_id IN ({ph})",
                        chunk,
                    ).fetchall():
                        old_callers_by_target.setdefault(er["target_id"], set()).add(er["source_id"])

            for dpath in deleted_paths:
                store.delete_file_records(dpath)

            parsed_count = 0
            sym_diff_names: set[str] = set()
            bases_changed = False
            has_new_file = False
            for rel_path, _, plugin, st, raw_bytes in to_parse:
                assert raw_bytes is not None
                if rel_path not in existing_stats:
                    has_new_file = True
                result = plugin.parse_file(rel_path, raw_bytes)
                result.mtime_ns = st.st_mtime_ns
                result.file_size = st.st_size
                new_sym_set = {(s.node_id, s.name, s.qualified_name, s.bases) for s in result.symbols}
                if not full:
                    old_sym_set = old_syms_by_file.get(rel_path, set())
                    old_bases_map = {nid: b for nid, _, _, b in old_sym_set if b}
                    new_bases_map = {nid: b for nid, _, _, b in new_sym_set if b}
                    if old_bases_map != new_bases_map:
                        bases_changed = True
                    elif new_bases_map:
                        old_imp_rows = store.conn.execute(
                            "SELECT module_spec, is_relative, relative_level, imported_names_json, aliases_json FROM file_imports WHERE file_path = ? ORDER BY id",
                            (rel_path,),
                        ).fetchall()
                        old_imps = [
                            (
                                r["module_spec"],
                                int(r["is_relative"]),
                                int(r["relative_level"]),
                                r["imported_names_json"],
                                r["aliases_json"],
                            )
                            for r in old_imp_rows
                        ]
                        new_imps = [
                            (
                                imp.module_spec,
                                int(imp.is_relative),
                                int(imp.relative_level),
                                json.dumps(list(imp.imported_names)),
                                json.dumps([list(a) for a in imp.aliases]),
                            )
                            for imp in result.imports
                        ]
                        if old_imps != new_imps:
                            bases_changed = True
                    for _, sname, _, _ in old_sym_set ^ new_sym_set:
                        sym_diff_names.add(sname)
                store.upsert_parsed_file(result, skip_delete=full)
                parsed_count += 1

            # Incremental O(affected_files) edge resolution for small edits; full rebuild on full/bulk/delete/bases_changed
            if not full and not deleted_paths and not has_new_file and not bases_changed and 0 < parsed_count <= 25:
                affected = set(parsed_paths)
                if sym_diff_names:
                    sym_list = list(sym_diff_names)
                    for i in range(0, len(sym_list), 400):
                        chunk = sym_list[i : i + 400]
                        ph = ",".join("?" for _ in chunk)
                        for r in store.conn.execute(
                            f"SELECT DISTINCT file_path FROM call_sites WHERE short_name IN ({ph})",
                            chunk,
                        ).fetchall():
                            affected.add(r["file_path"])
                affected_list = sorted(affected)
                edges = self._build_edges_for_files(store, affected_list)
                store.clear_derived_edges_for_files(affected_list)
                store.insert_edges(edges)
                edges_written = len(edges)
            else:
                edges = self._build_edges_for_files(store, None)
                store.clear_derived_edges()
                store.insert_edges(edges)
                edges_written = len(edges)

            if full:
                new_node_hashes = {
                    r["id"]: r["content_hash"]
                    for r in store.conn.execute(
                        "SELECT id, content_hash FROM nodes WHERE kind IN ('File', 'Symbol')"
                    ).fetchall()
                }
            else:
                new_node_hashes = {}
                for i in range(0, len(touched_paths), 400):
                    chunk = touched_paths[i : i + 400]
                    ph = ",".join("?" for _ in chunk)
                    for r in store.conn.execute(
                        f"SELECT id, content_hash FROM nodes WHERE kind IN ('File', 'Symbol') AND file_path IN ({ph})",
                        chunk,
                    ).fetchall():
                        new_node_hashes[r["id"]] = r["content_hash"]
            extra_changed = {
                nid
                for nid, old_h in old_node_hashes.items()
                if nid not in new_node_hashes or new_node_hashes[nid] != old_h
            }
            extra_callers: set[str] = set()
            if v3_rehash_pending:
                # Only migrate notes/decisions whose source file's raw content_hash was unchanged since v2.
                v3_unchanged_nids: set[str] = set()
                if v3_unchanged_files:
                    uchunk = sorted(v3_unchanged_files)
                    for i in range(0, len(uchunk), 400):
                        chunk = uchunk[i : i + 400]
                        ph = ",".join("?" for _ in chunk)
                        for r in store.conn.execute(
                            f"SELECT id FROM nodes WHERE file_path IN ({ph})", chunk
                        ).fetchall():
                            v3_unchanged_nids.add(r["id"])
                for nid in v3_unchanged_nids:
                    old_h = old_node_hashes.get(nid)
                    new_h = new_node_hashes.get(nid)
                    if old_h and new_h and old_h != new_h:
                        store.conn.execute(
                            "UPDATE notes SET target_hash = ? WHERE target_id = ? AND target_hash = ?",
                            (new_h, nid, old_h),
                        )
                        store.conn.execute(
                            "UPDATE decisions SET target_hash = ? WHERE target_id = ? AND target_hash = ?",
                            (new_h, nid, old_h),
                        )
                    extra_changed.discard(nid)
                store.conn.execute(
                    "INSERT OR REPLACE INTO metadata(key, value) VALUES ('v3_rehash_pending', '0')"
                )
            for cid in extra_changed:
                extra_callers.update(old_callers_by_target.get(cid, ()))
            NoteManager(store).reconcile_freshness(
                extra_changed_targets=extra_changed,
                extra_caller_ids=extra_callers,
                newly_added_targets=set(new_node_hashes.keys()) - set(old_node_hashes.keys()),
            )

            store.commit()
            return IndexReport(
                repo_root=str(repo_root),
                db_path=str(db_path),
                total_files_seen=len(source_files),
                parsed_files=parsed_count,
                skipped_unchanged=skipped_count,
                deleted_files=len(deleted_paths),
                edges_written=edges_written,
            )
        finally:
            store.close()

    def _build_edges_for_files(
        self, store: GraphStore, target_files: list[str] | None
    ) -> list[EdgeRecord]:
        nodes = store.get_all_nodes_for_linking()
        file_nodes: dict[str, dict] = {}
        qname_by_file: dict[str, dict[str, str]] = {}
        names_by_file: dict[str, dict[str, list[str]]] = {}
        class_bases_by_file: dict[str, dict[str, list[str]]] = {}
        node_qname_by_id: dict[str, str] = {}
        symbols_by_name: dict[str, list[tuple[str, str]]] = {}
        test_nodes: dict[str, dict] = {}
        edges: list[EdgeRecord] = []

        target_set = set(target_files) if target_files is not None else None

        for n in nodes:
            if n["kind"] == NodeKind.FILE.value:
                file_nodes[n["file_path"]] = n
            elif n["kind"] == NodeKind.SYMBOL.value:
                qname_by_file.setdefault(n["file_path"], {})[n["qualified_name"]] = n["id"]
                names_by_file.setdefault(n["file_path"], {}).setdefault(n["name"], []).append(n["id"])
                node_qname_by_id[n["id"]] = n["qualified_name"]
                symbols_by_name.setdefault(n["name"], []).append((n["id"], n["file_path"]))
                if n["extra_json"]:
                    try:
                        ej = json.loads(n["extra_json"])
                        if ej.get("bases"):
                            class_bases_by_file.setdefault(n["file_path"], {})[n["qualified_name"]] = list(ej["bases"])
                    except Exception:
                        pass
            elif n["kind"] == NodeKind.TEST.value:
                test_nodes[n["id"]] = n

        # Reconstruct contains edges for target_files (or all files)
        for n in nodes:
            if target_set is not None and n["file_path"] not in target_set:
                continue
            if n["kind"] in {NodeKind.SYMBOL.value, NodeKind.TEST.value}:
                f_id = file_node_id(n["file_path"])
                parent_id = f_id
                qname = n["qualified_name"]
                if "." in qname and n["kind"] == NodeKind.SYMBOL.value:
                    parent_qname = qname.rsplit(".", 1)[0]
                    parent_id = qname_by_file.get(n["file_path"], {}).get(parent_qname, f_id)
                edges.append(
                    EdgeRecord(
                        source_id=parent_id,
                        target_id=n["id"],
                        kind=EdgeKind.CONTAINS,
                        confidence=Confidence.EXACT,
                        file_path=n["file_path"],
                        line=n["start_line"] or 0,
                    )
                )

        all_file_paths = set(file_nodes.keys())
        files_to_resolve = sorted(target_set & all_file_paths) if target_set is not None else sorted(all_file_paths)

        go_files_by_dir: dict[str, list[str]] = {}
        for f in sorted(all_file_paths):
            if f.endswith(".go"):
                go_files_by_dir.setdefault(PurePosixPath(f).parent.as_posix(), []).append(f)

        imports_by_file: dict[str, list[dict]] = {}
        calls_by_file: dict[str, list[dict]] = {}
        if target_set is None:
            for r in store.conn.execute("SELECT file_path, module_spec, is_relative, relative_level, line, imported_names_json, aliases_json FROM file_imports").fetchall():
                imports_by_file.setdefault(r["file_path"], []).append(dict(r))
            for r in store.conn.execute("SELECT caller_id, callee_name, is_dynamic, target_raw, file_path, line FROM call_sites").fetchall():
                calls_by_file.setdefault(r["file_path"], []).append(dict(r))
        else:
            for i in range(0, len(files_to_resolve), 400):
                chunk = files_to_resolve[i : i + 400]
                ph = ",".join("?" for _ in chunk)
                for r in store.conn.execute(
                    f"SELECT file_path, module_spec, is_relative, relative_level, line, imported_names_json, aliases_json FROM file_imports WHERE file_path IN ({ph})",
                    chunk,
                ).fetchall():
                    imports_by_file.setdefault(r["file_path"], []).append(dict(r))
                for r in store.conn.execute(
                    f"SELECT caller_id, callee_name, is_dynamic, target_raw, file_path, line FROM call_sites WHERE file_path IN ({ph})",
                    chunk,
                ).fetchall():
                    calls_by_file.setdefault(r["file_path"], []).append(dict(r))

        imported_files_by_file: dict[str, list[str]] = {}
        aliases_by_file: dict[str, dict[str, str]] = {}

        def _ensure_file_imports_and_aliases(fpath_i: str) -> tuple[list[str], dict[str, str]]:
            if fpath_i in imported_files_by_file:
                return imported_files_by_file[fpath_i], aliases_by_file[fpath_i]
            fnode_i = file_nodes.get(fpath_i)
            if fnode_i is None:
                imported_files_by_file[fpath_i] = []
                aliases_by_file[fpath_i] = {}
                return [], {}
            extra_i = json.loads(fnode_i["extra_json"] or "{}")
            lang_i = extra_i.get("language", "")
            imp_targets: list[str] = []
            al_map: dict[str, str] = {}
            if lang_i == "go":
                pkg_dir = PurePosixPath(fpath_i).parent.as_posix()
                for cand in go_files_by_dir.get(pkg_dir, ()):
                    if cand != fpath_i:
                        imp_targets.append(cand)
            if fpath_i not in imports_by_file and target_set is not None:
                imports_by_file[fpath_i] = [
                    dict(r)
                    for r in store.conn.execute(
                        "SELECT file_path, module_spec, is_relative, relative_level, line, imported_names_json, aliases_json FROM file_imports WHERE file_path = ?",
                        (fpath_i,),
                    ).fetchall()
                ]
            for imp in imports_by_file.get(fpath_i, ()):
                try:
                    for al, orig in json.loads(imp.get("aliases_json") or "[]"):
                        al_map[al] = orig
                except Exception:
                    pass
                for tf in self._resolve_imports(fpath_i, lang_i, imp, all_file_paths):
                    if tf not in imp_targets:
                        imp_targets.append(tf)
            imported_files_by_file[fpath_i] = imp_targets
            aliases_by_file[fpath_i] = al_map
            return imp_targets, al_map

        for fpath in files_to_resolve:
            fnode = file_nodes[fpath]
            extra = json.loads(fnode["extra_json"] or "{}")
            lang = extra.get("language", "")
            is_test_file = bool(extra.get("is_test_file", False))
            f_id = fnode["id"]
            imported_target_files, aliases_map = _ensure_file_imports_and_aliases(fpath)

            for imp in imports_by_file.get(fpath, ()):
                target_files_imp = self._resolve_imports(fpath, lang, imp, all_file_paths)
                if target_files_imp:
                    for tf in target_files_imp:
                        edges.append(
                            EdgeRecord(
                                source_id=f_id,
                                target_id=file_node_id(tf),
                                kind=EdgeKind.IMPORTS,
                                confidence=Confidence.EXACT,
                                target_raw=imp["module_spec"],
                                file_path=fpath,
                                line=imp.get("line", 0),
                            )
                        )
                else:
                    edges.append(
                        EdgeRecord(
                            source_id=f_id,
                            target_id=None,
                            kind=EdgeKind.IMPORTS,
                            confidence=Confidence.UNKNOWN,
                            target_raw=imp["module_spec"],
                            file_path=fpath,
                            line=imp.get("line", 0),
                        )
                    )

            for call in calls_by_file.get(fpath, ()):
                caller_id = call["caller_id"]
                callee = call["callee_name"]
                line = call.get("line", 0)
                if call.get("is_dynamic"):
                    edges.append(
                        EdgeRecord(
                            source_id=caller_id,
                            target_id=None,
                            kind=EdgeKind.CALLS,
                            confidence=Confidence.UNKNOWN,
                            target_raw=call.get("target_raw") or callee,
                            file_path=fpath,
                            line=line,
                        )
                    )
                    continue

                target_id, conf = self._resolve_call(
                    fpath,
                    callee,
                    node_qname_by_id.get(caller_id, ""),
                    imported_target_files,
                    qname_by_file,
                    names_by_file,
                    symbols_by_name,
                    class_bases_by_file=class_bases_by_file,
                    aliases_map=aliases_map,
                    get_file_imports_and_aliases=_ensure_file_imports_and_aliases,
                )
                edges.append(
                    EdgeRecord(
                        source_id=caller_id,
                        target_id=target_id,
                        kind=EdgeKind.CALLS,
                        confidence=conf,
                        target_raw=callee,
                        file_path=fpath,
                        line=line,
                    )
                )

                if is_test_file and caller_id in test_nodes and target_id is not None:
                    edges.append(
                        EdgeRecord(
                            source_id=caller_id,
                            target_id=target_id,
                            kind=EdgeKind.TESTS,
                            confidence=conf,
                            target_raw=callee,
                            file_path=fpath,
                            line=line,
                        )
                    )

        return edges

    def _resolve_imports(
        self,
        source_file: str,
        language: str,
        imp: dict,
        all_files: set[str],
    ) -> list[str]:
        spec = imp.get("module_spec", "")
        if not spec and not imp.get("is_relative"):
            return []

        src_dir = PurePosixPath(source_file).parent
        if language == "python":
            if imp.get("is_relative"):
                level = max(1, int(imp.get("relative_level", 1)))
                base = src_dir
                for _ in range(level - 1):
                    base = base.parent
                if not spec:
                    # `from . import sibling` -> check imported_names as sibling .py / package
                    try:
                        imp_names = json.loads(imp.get("imported_names_json") or "[]")
                    except Exception:
                        imp_names = []
                    resolved: list[str] = []
                    for nm in imp_names:
                        for cand in (
                            f"{(base / nm).as_posix()}.py",
                            f"{(base / nm / '__init__.py').as_posix()}",
                        ):
                            norm = os.path.normpath(cand).replace("\\", "/")
                            if norm in all_files and norm not in resolved:
                                resolved.append(norm)
                    if resolved:
                        return resolved
                rel_mod = spec.replace(".", "/") if spec else ""
                candidate_base = base / rel_mod if rel_mod else base
                for cand in (
                    f"{candidate_base.as_posix()}.py",
                    f"{(candidate_base / '__init__.py').as_posix()}",
                ):
                    norm = os.path.normpath(cand).replace("\\", "/")
                    if norm in all_files:
                        return [norm]
                return []

            mod_path = spec.replace(".", "/")
            for prefix in ("", "src/"):
                for suffix in (".py", "/__init__.py"):
                    cand = f"{prefix}{mod_path}{suffix}"
                    if cand in all_files:
                        return [cand]
            return []

        if language == "go":
            # Match internal Go package directory suffix against project .go files
            pkg_suffix = spec.strip("/")
            if pkg_suffix:
                matched = [
                    f
                    for f in sorted(all_files)
                    if f.endswith(".go")
                    and (
                        PurePosixPath(f).parent.as_posix() == pkg_suffix
                        or PurePosixPath(f).parent.as_posix().endswith(f"/{pkg_suffix}")
                    )
                ]
                if matched:
                    return matched
            return []

        if language == "rust":
            mod_path = spec.replace("crate::", "").replace("::", "/").strip("/")
            if mod_path:
                for prefix in ("", "src/"):
                    for cand in (f"{prefix}{mod_path}.rs", f"{prefix}{mod_path}/mod.rs"):
                        if cand in all_files:
                            return [cand]
                    parent_mod = mod_path.rsplit("/", 1)[0] if "/" in mod_path else ""
                    if parent_mod:
                        for cand in (f"{prefix}{parent_mod}.rs", f"{prefix}{parent_mod}/mod.rs"):
                            if cand in all_files:
                                return [cand]
            return []

        if language == "java":
            mod_path = spec.replace(".", "/").strip("/")
            if mod_path:
                for prefix in ("", "src/", "src/main/java/"):
                    cand = f"{prefix}{mod_path}.java"
                    if cand in all_files:
                        return [cand]
            return []

        if language in {"c", "cpp"}:
            norm = os.path.normpath((src_dir / spec).as_posix()).replace("\\", "/")
            if norm in all_files:
                return [norm]
            if spec in all_files:
                return [spec]
            return []

        # JS / TS relative imports
        if imp.get("is_relative"):
            joined = PurePosixPath(os.path.normpath((src_dir / spec).as_posix()))
            jstr = joined.as_posix()
            for ext in ("", ".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs", "/index.ts", "/index.tsx", "/index.js"):
                cand = f"{jstr}{ext}"
                if cand in all_files:
                    return [cand]
        return []

    def _resolve_call(
        self,
        source_file: str,
        callee: str,
        caller_qname: str,
        imported_files: list[str],
        qname_by_file: dict[str, dict[str, str]],
        names_by_file: dict[str, dict[str, list[str]]],
        symbols_by_name: dict[str, list[tuple[str, str]]],
        class_bases_by_file: dict[str, dict[str, list[str]]] | None = None,
        aliases_map: dict[str, str] | None = None,
        get_file_imports_and_aliases: Any = None,
    ) -> tuple[str | None, Confidence]:
        if not callee:
            return None, Confidence.UNKNOWN

        if aliases_map:
            if callee in aliases_map:
                callee = aliases_map[callee]
            elif "." in callee:
                head, tail = callee.split(".", 1)
                if head in aliases_map:
                    callee = f"{aliases_map[head]}.{tail}"

        local_qnames = qname_by_file.get(source_file, {})
        local_names = names_by_file.get(source_file, {})

        # 1. Exact qualified name match in same file
        if callee in local_qnames:
            return local_qnames[callee], Confidence.EXACT

        short_name = callee.split(".")[-1]

        # 2. self./this./cls. calls: resolve within caller's own enclosing class or its base classes (MRO)
        if callee.startswith(("self.", "this.", "cls.")):
            if "." in caller_qname:
                cls_qname = caller_qname.rsplit(".", 1)[0]
                candidate_qname = f"{cls_qname}.{short_name}"
                if candidate_qname in local_qnames:
                    return local_qnames[candidate_qname], Confidence.EXACT
                if class_bases_by_file:
                    queue: list[tuple[str, str]] = [(source_file, cls_qname)]
                    visited: set[tuple[str, str]] = set()
                    while queue and len(visited) < 20:
                        cf, cq = queue.pop(0)
                        if (cf, cq) in visited:
                            continue
                        visited.add((cf, cq))
                        cand = f"{cq}.{short_name}"
                        if cand in qname_by_file.get(cf, {}):
                            return qname_by_file[cf][cand], Confidence.EXACT
                        cf_imps, cf_aliases = (
                            get_file_imports_and_aliases(cf)
                            if get_file_imports_and_aliases is not None
                            else (imported_files, aliases_map or {})
                        )
                        for bname in class_bases_by_file.get(cf, {}).get(cq, ()):
                            b_short = bname.split(".")[-1]
                            if cf_aliases and b_short in cf_aliases:
                                b_short = cf_aliases[b_short].split(".")[-1]
                            if b_short in qname_by_file.get(cf, {}):
                                queue.append((cf, b_short))
                            for imp_f in cf_imps:
                                if b_short in qname_by_file.get(imp_f, {}):
                                    queue.append((imp_f, b_short))
            return None, Confidence.UNKNOWN

        has_receiver = "." in callee

        # 3. Bare call in same file: exact only when unambiguous in the file
        # (Skip method-only matches for common builtins like open() when no top-level def exists)
        if not has_receiver and callee not in _COMMON_BUILTIN_OR_METHOD_NAMES:
            local_hits = local_names.get(callee, [])
            if len(local_hits) == 1:
                return local_hits[0], Confidence.EXACT
            if len(local_hits) > 1:
                return local_hits[0], Confidence.HEURISTIC

        # 4. Imported files: bare call -> exact when unambiguous; receiver call -> heuristic
        for imp_file in imported_files:
            imp_names = names_by_file.get(imp_file, {})
            hits = imp_names.get(short_name, [])
            if hits:
                conf = Confidence.HEURISTIC if (has_receiver or len(hits) > 1) else Confidence.EXACT
                return hits[0], conf

        # 5. Unique global name match -> heuristic (skip common builtins/methods)
        if short_name in _COMMON_BUILTIN_OR_METHOD_NAMES:
            return None, Confidence.UNKNOWN
        candidates = symbols_by_name.get(short_name, [])
        if len(candidates) == 1:
            return candidates[0][0], Confidence.HEURISTIC

        return None, Confidence.UNKNOWN
