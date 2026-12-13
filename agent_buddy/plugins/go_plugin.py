"""Tree-sitter Go language plugin."""

from __future__ import annotations

from pathlib import Path

import tree_sitter
import tree_sitter_go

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

_GO_LANGUAGE = tree_sitter.Language(tree_sitter_go.language())


def _node_text(node: tree_sitter.Node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _normalized_ast_hash(node: tree_sitter.Node, source: bytes) -> str:
    """Hash concatenated leaf-token bytes, skipping comments."""
    tokens: list[bytes] = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.type == "comment":
            continue
        if cur.child_count == 0:
            tok = source[cur.start_byte : cur.end_byte].strip()
            if tok:
                tokens.append(tok)
        else:
            for ch in reversed(cur.children):
                stack.append(ch)
    return sha256_bytes(b" ".join(tokens))


def _extract_receiver_type(recv_node: tree_sitter.Node, source: bytes) -> str:
    """Safely extract Go receiver type name, handling malformed syntax and generics."""
    raw = _node_text(recv_node, source).strip("() ")
    if not raw:
        return ""
    # Strip generic type parameter list before splitting (e.g., 'm *Map[K, V]' -> 'm *Map')
    if "[" in raw:
        raw = raw.split("[", 1)[0].strip()
    parts = raw.split()
    if not parts:
        return ""
    return parts[-1].lstrip("*")


def _extract_signature(node: tree_sitter.Node, source: bytes) -> str:
    body = node.child_by_field_name("body")
    end_byte = body.start_byte if body is not None else node.end_byte
    header = source[node.start_byte : end_byte].decode("utf-8", errors="replace").strip()
    return " ".join(header.splitlines()).rstrip("{").strip()


class GoPlugin(LanguagePlugin):
    """Extracts symbols, tests, imports, and calls from Go files."""

    name = "go"
    extensions = (".go",)

    def __init__(self) -> None:
        self._parser = tree_sitter.Parser(_GO_LANGUAGE)

    def parse_file(self, rel_path: str, source: bytes) -> ParseResult:
        tree = self._parser.parse(source)
        root = tree.root_node
        is_test_file = Path(rel_path).name.endswith("_test.go")
        result = ParseResult(
            file_path=rel_path,
            language=self.name,
            content_hash=sha256_bytes(source),
            has_syntax_errors=root.has_error,
            is_test_file=is_test_file,
        )
        self._occ: dict[str, int] = {}
        self._walk(root, source, rel_path, is_test_file, f"file:{rel_path}", result)
        return result

    def _walk(
        self,
        node: tree_sitter.Node,
        source: bytes,
        rel_path: str,
        is_test_file: bool,
        current_owner_id: str,
        result: ParseResult,
    ) -> None:
        for child in node.children:
            if child.type == "import_declaration":
                self._extract_imports(child, source, rel_path, result)

            elif child.type == "type_declaration":
                for spec in child.named_children:
                    if spec.type == "type_spec":
                        name_node = spec.child_by_field_name("name")
                        type_node = spec.child_by_field_name("type")
                        if name_node is None:
                            continue
                        name = _node_text(name_node, source)
                        start_line = spec.start_point[0] + 1
                        end_line = spec.end_point[0] + 1
                        kind = (
                            SymbolKind.INTERFACE
                            if type_node is not None and type_node.type == "interface_type"
                            else SymbolKind.CLASS
                            if type_node is not None and type_node.type == "struct_type"
                            else SymbolKind.TYPE
                        )
                        self._occ[f"sym:{name}"] = self._occ.get(f"sym:{name}", 0) + 1
                        sym_id = symbol_node_id(rel_path, name, self._occ[f"sym:{name}"])
                        result.symbols.append(
                            SymbolRecord(
                                node_id=sym_id,
                                file_path=rel_path,
                                name=name,
                                qualified_name=name,
                                kind=kind,
                                signature=f"type {name}",
                                start_line=start_line,
                                end_line=end_line,
                                content_hash=_normalized_ast_hash(spec, source),
                                parent_node_id=current_owner_id,
                            )
                        )

            elif child.type in {"function_declaration", "method_declaration"}:
                name_node = child.child_by_field_name("name")
                if name_node is None:
                    continue
                name = _node_text(name_node, source)
                qname = name
                kind = SymbolKind.FUNCTION
                if child.type == "method_declaration":
                    kind = SymbolKind.METHOD
                    recv = child.child_by_field_name("receiver")
                    if recv is not None:
                        recv_txt = _extract_receiver_type(recv, source)
                        if recv_txt:
                            qname = f"{recv_txt}.{name}"

                start_line = child.start_point[0] + 1
                end_line = child.end_point[0] + 1
                fn_hash = _normalized_ast_hash(child, source)

                if is_test_file and name.startswith("Test"):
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
                            signature=_extract_signature(child, source),
                            start_line=start_line,
                            end_line=end_line,
                            content_hash=fn_hash,
                            parent_node_id=current_owner_id,
                        )
                    )

                body = child.child_by_field_name("body")
                if body is not None:
                    self._walk(body, source, rel_path, is_test_file, owner_id, result)

            elif child.type == "call_expression":
                fn_node = child.child_by_field_name("function")
                args_node = child.child_by_field_name("arguments")
                if fn_node is not None:
                    raw = _node_text(fn_node, source)
                    line = child.start_point[0] + 1
                    if fn_node.type in {"identifier", "selector_expression"}:
                        result.calls.append(CallRef(caller_node_id=current_owner_id, callee_name=raw, line=line))
                    else:
                        result.calls.append(
                            CallRef(
                                caller_node_id=current_owner_id,
                                callee_name="",
                                line=line,
                                is_dynamic=True,
                                target_raw=raw,
                            )
                        )
                    if fn_node.type not in {"identifier", "selector_expression"} or any(
                        ch.type == "call_expression" for ch in fn_node.children
                    ):
                        self._walk(fn_node, source, rel_path, is_test_file, current_owner_id, result)
                if args_node is not None:
                    self._walk(args_node, source, rel_path, is_test_file, current_owner_id, result)

            else:
                self._walk(child, source, rel_path, is_test_file, current_owner_id, result)

    def _extract_imports(
        self,
        node: tree_sitter.Node,
        source: bytes,
        rel_path: str,
        result: ParseResult,
    ) -> None:
        for child in node.named_children:
            if child.type == "import_spec":
                path_node = child.child_by_field_name("path")
                if path_node is not None:
                    spec = _node_text(path_node, source).strip('"')
                    result.imports.append(
                        ImportRef(source_file=rel_path, module_spec=spec, line=child.start_point[0] + 1)
                    )
            elif child.type == "import_spec_list":
                self._extract_imports(child, source, rel_path, result)
