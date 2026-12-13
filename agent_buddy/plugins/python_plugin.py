"""Tree-sitter Python language plugin."""

from __future__ import annotations

from pathlib import Path

import tree_sitter
import tree_sitter_python

from agent_buddy.models import (
    CallRef,
    ImportRef,
    ParseResult,
    SymbolKind,
    SymbolRecord,
    TestRecord,
    file_node_id,
    sha256_bytes,
    symbol_node_id,
    test_node_id,
)
from agent_buddy.plugins.base import LanguagePlugin

_PY_LANGUAGE = tree_sitter.Language(tree_sitter_python.language())


def _is_python_test_file(rel_path: str) -> bool:
    p = Path(rel_path)
    name = p.name
    parts = set(p.parts[:-1])
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or "tests" in parts
        or "test" in parts
    )


def _node_text(node: tree_sitter.Node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _normalized_ast_hash(
    node: tree_sitter.Node,
    source: bytes,
    *,
    skip_docstring: bool = False,
) -> str:
    """Hash concatenated leaf-token bytes, skipping comments and optional leading docstring."""
    doc_range: tuple[int, int] | None = None
    if skip_docstring:
        defn = node.child_by_field_name("definition") if node.type == "decorated_definition" else node
        body = (defn or node).child_by_field_name("body")
        if body is not None and body.named_child_count > 0:
            first_stmt = body.named_children[0]
            if (
                first_stmt.type == "expression_statement"
                and first_stmt.named_child_count == 1
                and first_stmt.named_children[0].type == "string"
            ):
                doc_range = (first_stmt.start_byte, first_stmt.end_byte)

    tokens: list[bytes] = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.type == "comment":
            continue
        if doc_range is not None and cur.start_byte >= doc_range[0] and cur.end_byte <= doc_range[1]:
            continue
        if cur.child_count == 0:
            tok = source[cur.start_byte : cur.end_byte].strip()
            if tok:
                tokens.append(tok)
        else:
            for ch in reversed(cur.children):
                stack.append(ch)
    return sha256_bytes(b" ".join(tokens))


def _extract_signature(node: tree_sitter.Node, source: bytes) -> str:
    body = node.child_by_field_name("body")
    end_byte = body.start_byte if body is not None else node.end_byte
    header = source[node.start_byte : end_byte].decode("utf-8", errors="replace").strip()
    return " ".join(header.splitlines()).rstrip(":").strip()


class PythonPlugin(LanguagePlugin):
    """Extracts symbols, tests, imports, and calls from Python files."""

    name = "python"
    extensions = (".py",)

    def __init__(self) -> None:
        self._parser = tree_sitter.Parser(_PY_LANGUAGE)

    def parse_file(self, rel_path: str, source: bytes) -> ParseResult:
        tree = self._parser.parse(source)
        root = tree.root_node
        is_test_file = _is_python_test_file(rel_path)
        result = ParseResult(
            file_path=rel_path,
            language=self.name,
            content_hash=sha256_bytes(source),
            has_syntax_errors=root.has_error,
            is_test_file=is_test_file,
        )

        f_id = file_node_id(rel_path)
        self._occ: dict[str, int] = {}
        self._walk(
            node=root,
            source=source,
            rel_path=rel_path,
            is_test_file=is_test_file,
            scope_names=[],
            parent_kinds=[],
            current_owner_id=f_id,
            result=result,
        )
        return result

    def _walk(
        self,
        node: tree_sitter.Node,
        source: bytes,
        rel_path: str,
        is_test_file: bool,
        scope_names: list[str],
        parent_kinds: list[SymbolKind],
        current_owner_id: str,
        result: ParseResult,
    ) -> None:
        for child in node.children:
            target = child
            is_decorated = child.type == "decorated_definition"
            if is_decorated:
                defn = child.child_by_field_name("definition")
                if defn is not None:
                    target = defn

            if target.type == "class_definition":
                name_node = target.child_by_field_name("name")
                if name_node is None:
                    continue
                name = _node_text(name_node, source)
                new_scope = [*scope_names, name]
                qname = ".".join(new_scope)
                start_line = child.start_point[0] + 1 if is_decorated else target.start_point[0] + 1
                end_line = target.end_point[0] + 1
                bases: list[str] = []
                supers = target.child_by_field_name("superclasses")
                if supers is not None:
                    for arg in supers.named_children:
                        if arg.type in {"identifier", "attribute"}:
                            bases.append(_node_text(arg, source))
                        elif arg.type == "subscript":
                            val = arg.child_by_field_name("value")
                            if val is not None and val.type in {"identifier", "attribute"}:
                                bases.append(_node_text(val, source))
                self._occ[f"sym:{qname}"] = self._occ.get(f"sym:{qname}", 0) + 1
                sym_id = symbol_node_id(rel_path, qname, self._occ[f"sym:{qname}"])
                result.symbols.append(
                    SymbolRecord(
                        node_id=sym_id,
                        file_path=rel_path,
                        name=name,
                        qualified_name=qname,
                        kind=SymbolKind.CLASS,
                        signature=_extract_signature(target, source),
                        start_line=start_line,
                        end_line=end_line,
                        content_hash=_normalized_ast_hash(child if is_decorated else target, source, skip_docstring=True),
                        parent_node_id=current_owner_id,
                        bases=tuple(bases),
                    )
                )
                if is_decorated:
                    for sub in child.children:
                        if sub.type == "decorator":
                            self._walk(sub, source, rel_path, is_test_file, scope_names, parent_kinds, sym_id, result)
                body = target.child_by_field_name("body")
                if body is not None:
                    self._walk(
                        body,
                        source,
                        rel_path,
                        is_test_file,
                        new_scope,
                        [*parent_kinds, SymbolKind.CLASS],
                        sym_id,
                        result,
                    )

            elif target.type == "function_definition":
                name_node = target.child_by_field_name("name")
                if name_node is None:
                    continue
                name = _node_text(name_node, source)
                new_scope = [*scope_names, name]
                qname = ".".join(new_scope)
                start_line = child.start_point[0] + 1 if is_decorated else target.start_point[0] + 1
                end_line = target.end_point[0] + 1
                is_method = bool(parent_kinds and parent_kinds[-1] == SymbolKind.CLASS)
                kind = SymbolKind.METHOD if is_method else SymbolKind.FUNCTION
                fn_hash = _normalized_ast_hash(child if is_decorated else target, source, skip_docstring=True)

                is_test_fn = is_test_file and name.startswith("test_")
                if is_test_fn:
                    self._occ[f"test:{qname}"] = self._occ.get(f"test:{qname}", 0) + 1
                    owner_id = test_node_id(rel_path, qname, self._occ[f"test:{qname}"])
                    result.tests.append(
                        TestRecord(
                            node_id=owner_id,
                            file_path=rel_path,
                            name=name,
                            qualified_name=qname,
                            start_line=start_line,
                            end_line=end_line,
                            content_hash=fn_hash,
                        )
                    )
                else:
                    self._occ[f"sym:{qname}"] = self._occ.get(f"sym:{qname}", 0) + 1
                    owner_id = symbol_node_id(rel_path, qname, self._occ[f"sym:{qname}"])
                    result.symbols.append(
                        SymbolRecord(
                            node_id=owner_id,
                            file_path=rel_path,
                            name=name,
                            qualified_name=qname,
                            kind=kind,
                            signature=_extract_signature(target, source),
                            start_line=start_line,
                            end_line=end_line,
                            content_hash=fn_hash,
                            parent_node_id=current_owner_id,
                        )
                    )

                if is_decorated:
                    for sub in child.children:
                        if sub.type == "decorator":
                            self._walk(sub, source, rel_path, is_test_file, scope_names, parent_kinds, owner_id, result)
                body = target.child_by_field_name("body")
                if body is not None:
                    self._walk(
                        body,
                        source,
                        rel_path,
                        is_test_file,
                        new_scope,
                        [*parent_kinds, kind],
                        owner_id,
                        result,
                    )

            elif target.type == "import_statement":
                self._extract_import(target, source, rel_path, result)

            elif target.type == "import_from_statement":
                self._extract_import_from(target, source, rel_path, result)

            elif target.type == "call":
                self._extract_call(target, source, current_owner_id, result)
                self._walk(
                    target,
                    source,
                    rel_path,
                    is_test_file,
                    scope_names,
                    parent_kinds,
                    current_owner_id,
                    result,
                )

            else:
                self._walk(
                    target,
                    source,
                    rel_path,
                    is_test_file,
                    scope_names,
                    parent_kinds,
                    current_owner_id,
                    result,
                )

    def _extract_import(
        self,
        node: tree_sitter.Node,
        source: bytes,
        rel_path: str,
        result: ParseResult,
    ) -> None:
        line = node.start_point[0] + 1
        for child in node.named_children:
            if child.type == "dotted_name":
                result.imports.append(
                    ImportRef(source_file=rel_path, module_spec=_node_text(child, source), line=line)
                )
            elif child.type == "aliased_import":
                mod = child.child_by_field_name("name")
                alias = child.child_by_field_name("alias")
                if mod is not None:
                    mod_str = _node_text(mod, source)
                    aliases = ((_node_text(alias, source), mod_str),) if alias is not None else ()
                    result.imports.append(
                        ImportRef(source_file=rel_path, module_spec=mod_str, aliases=aliases, line=line)
                    )

    def _extract_import_from(
        self,
        node: tree_sitter.Node,
        source: bytes,
        rel_path: str,
        result: ParseResult,
    ) -> None:
        line = node.start_point[0] + 1
        mod_node = node.child_by_field_name("module_name")
        raw_mod = _node_text(mod_node, source) if mod_node is not None else ""
        rel_level = len(raw_mod) - len(raw_mod.lstrip("."))
        mod_spec = raw_mod.lstrip(".")
        names: list[str] = []
        aliases: list[tuple[str, str]] = []
        for child in node.children:
            if child == mod_node:
                continue
            if child.type == "dotted_name":
                names.append(_node_text(child, source))
            elif child.type == "aliased_import":
                orig = child.child_by_field_name("name")
                alias = child.child_by_field_name("alias")
                if orig is not None:
                    orig_str = _node_text(orig, source)
                    names.append(orig_str)
                    if alias is not None:
                        aliases.append((_node_text(alias, source), orig_str))
        result.imports.append(
            ImportRef(
                source_file=rel_path,
                module_spec=mod_spec,
                imported_names=tuple(names),
                is_relative=rel_level > 0,
                relative_level=rel_level,
                line=line,
                aliases=tuple(aliases),
            )
        )

    def _extract_call(
        self,
        node: tree_sitter.Node,
        source: bytes,
        owner_id: str,
        result: ParseResult,
    ) -> None:
        fn_node = node.child_by_field_name("function")
        if fn_node is None:
            return
        line = node.start_point[0] + 1
        raw = _node_text(fn_node, source)

        if fn_node.type == "identifier":
            if raw in {"getattr", "__import__", "eval", "exec"}:
                result.calls.append(
                    CallRef(
                        caller_node_id=owner_id,
                        callee_name=raw,
                        line=line,
                        is_dynamic=True,
                        target_raw=_node_text(node, source),
                    )
                )
            else:
                result.calls.append(CallRef(caller_node_id=owner_id, callee_name=raw, line=line))
        elif fn_node.type == "attribute":
            result.calls.append(CallRef(caller_node_id=owner_id, callee_name=raw, line=line))
        else:
            result.calls.append(
                CallRef(
                    caller_node_id=owner_id,
                    callee_name="",
                    line=line,
                    is_dynamic=True,
                    target_raw=raw,
                )
            )
