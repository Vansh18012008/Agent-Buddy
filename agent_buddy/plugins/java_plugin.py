"""Tree-sitter Java language plugin."""

from __future__ import annotations

import re
from pathlib import Path

import tree_sitter
import tree_sitter_java

from agent_buddy.models import (
    CallRef,
    ImportRef,
    ParseResult,
    SymbolKind,
    SymbolRecord,
    TestRecord,
    sha256_bytes,
    symbol_node_id,
    test_node_id,
)
from agent_buddy.plugins.base import LanguagePlugin

_JAVA_LANGUAGE = tree_sitter.Language(tree_sitter_java.language())


def _node_text(node: tree_sitter.Node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _normalized_ast_hash(node: tree_sitter.Node, source: bytes) -> str:
    """Hash concatenated leaf-token bytes, skipping Java comments."""
    tokens: list[bytes] = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.type in {"line_comment", "block_comment"}:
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
    return " ".join(header.splitlines()).rstrip("{").strip()


class JavaPlugin(LanguagePlugin):
    """Extracts symbols, tests, imports, and calls from Java (.java) files."""

    name = "java"
    extensions = (".java",)

    def __init__(self) -> None:
        self._parser = tree_sitter.Parser(_JAVA_LANGUAGE)

    def parse_file(self, rel_path: str, source: bytes) -> ParseResult:
        tree = self._parser.parse(source)
        root = tree.root_node
        p = Path(rel_path)
        is_test_file = "test" in p.parts or p.name.endswith("Test.java") or p.name.endswith("Tests.java")
        result = ParseResult(
            file_path=rel_path,
            language=self.name,
            content_hash=sha256_bytes(source),
            has_syntax_errors=root.has_error,
            is_test_file=is_test_file,
        )
        self._occ: dict[str, int] = {}
        self._walk(root, source, rel_path, is_test_file, [], f"file:{rel_path}", result)
        return result

    def _walk(
        self,
        node: tree_sitter.Node,
        source: bytes,
        rel_path: str,
        is_test_file: bool,
        scope_names: list[str],
        current_owner_id: str,
        result: ParseResult,
    ) -> None:
        for child in node.children:
            if child.type in {"class_declaration", "interface_declaration", "enum_declaration"}:
                name_node = child.child_by_field_name("name")
                if name_node is None:
                    continue
                name = _node_text(name_node, source)
                new_scope = [*scope_names, name]
                qname = ".".join(new_scope)
                kind = SymbolKind.INTERFACE if child.type == "interface_declaration" else SymbolKind.CLASS
                bases: list[str] = []
                sc = child.child_by_field_name("superclass")
                if sc is not None:
                    for sub in sc.named_children:
                        if sub.type in {"type_identifier", "scoped_type_identifier"}:
                            bases.append(_node_text(sub, source).split("<", 1)[0])
                self._occ[f"sym:{qname}"] = self._occ.get(f"sym:{qname}", 0) + 1
                sym_id = symbol_node_id(rel_path, qname, self._occ[f"sym:{qname}"])
                result.symbols.append(
                    SymbolRecord(
                        node_id=sym_id,
                        file_path=rel_path,
                        name=name,
                        qualified_name=qname,
                        kind=kind,
                        signature=_extract_signature(child, source),
                        start_line=child.start_point[0] + 1,
                        end_line=child.end_point[0] + 1,
                        content_hash=_normalized_ast_hash(child, source),
                        parent_node_id=current_owner_id,
                        bases=tuple(bases),
                    )
                )
                body = child.child_by_field_name("body")
                if body is not None:
                    self._walk(body, source, rel_path, is_test_file, new_scope, sym_id, result)

            elif child.type in {"method_declaration", "constructor_declaration"}:
                name_node = child.child_by_field_name("name")
                if name_node is None:
                    continue
                name = _node_text(name_node, source)
                new_scope = [*scope_names, name]
                qname = ".".join(new_scope)
                mods = [ch for ch in child.children if ch.type == "modifiers"]
                is_test_method = any("@Test" in _node_text(m, source) for m in mods)
                fn_hash = _normalized_ast_hash(child, source)
                start_line = child.start_point[0] + 1
                end_line = child.end_point[0] + 1
                if is_test_method:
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
                            kind=SymbolKind.METHOD,
                            signature=_extract_signature(child, source),
                            start_line=start_line,
                            end_line=end_line,
                            content_hash=fn_hash,
                            parent_node_id=current_owner_id,
                        )
                    )
                body = child.child_by_field_name("body")
                if body is not None:
                    self._walk(body, source, rel_path, is_test_file, new_scope, owner_id, result)

            elif child.type == "import_declaration":
                spec = re.sub(r"^import\s+(?:static\s+)?", "", _node_text(child, source)).rstrip(";").strip()
                if spec:
                    result.imports.append(
                        ImportRef(source_file=rel_path, module_spec=spec, line=child.start_point[0] + 1)
                    )

            elif child.type == "method_invocation":
                name_node = child.child_by_field_name("name")
                obj_node = child.child_by_field_name("object")
                args_node = child.child_by_field_name("arguments")
                if name_node is not None:
                    mname = _node_text(name_node, source)
                    callee = f"{_node_text(obj_node, source)}.{mname}" if obj_node is not None else mname
                    result.calls.append(
                        CallRef(caller_node_id=current_owner_id, callee_name=callee, line=child.start_point[0] + 1)
                    )
                if obj_node is not None and obj_node.type == "method_invocation":
                    self._walk(obj_node, source, rel_path, is_test_file, scope_names, current_owner_id, result)
                if args_node is not None:
                    self._walk(args_node, source, rel_path, is_test_file, scope_names, current_owner_id, result)

            else:
                self._walk(child, source, rel_path, is_test_file, scope_names, current_owner_id, result)
