"""Tree-sitter Rust language plugin."""

from __future__ import annotations

from pathlib import Path

import tree_sitter
import tree_sitter_rust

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

_RUST_LANGUAGE = tree_sitter.Language(tree_sitter_rust.language())


def _node_text(node: tree_sitter.Node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _normalized_ast_hash(node: tree_sitter.Node, source: bytes) -> str:
    """Hash concatenated leaf-token bytes, skipping line/block comments."""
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


class RustPlugin(LanguagePlugin):
    """Extracts symbols, tests, imports, and calls from Rust (.rs) files."""

    name = "rust"
    extensions = (".rs",)

    def __init__(self) -> None:
        self._parser = tree_sitter.Parser(_RUST_LANGUAGE)

    def parse_file(self, rel_path: str, source: bytes) -> ParseResult:
        tree = self._parser.parse(source)
        root = tree.root_node
        is_test_file = "tests" in Path(rel_path).parts or Path(rel_path).name.endswith("_test.rs")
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
        prev_was_test_attr = False
        for child in node.children:
            if child.type == "attribute_item":
                txt = _node_text(child, source)
                prev_was_test_attr = prev_was_test_attr or ("test" in txt)
                continue

            if child.type in {"struct_item", "enum_item", "trait_item"}:
                name_node = child.child_by_field_name("name")
                if name_node is None:
                    prev_was_test_attr = False
                    continue
                name = _node_text(name_node, source)
                qname = ".".join([*scope_names, name])
                kind = SymbolKind.INTERFACE if child.type == "trait_item" else SymbolKind.CLASS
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
                    )
                )
                prev_was_test_attr = False

            elif child.type == "impl_item":
                type_node = child.child_by_field_name("type")
                body = child.child_by_field_name("body")
                impl_name = _node_text(type_node, source).split("<", 1)[0].strip() if type_node is not None else ""
                new_scope = [*scope_names, impl_name] if impl_name else scope_names
                if body is not None:
                    self._walk(body, source, rel_path, is_test_file, new_scope, current_owner_id, result)
                prev_was_test_attr = False

            elif child.type == "function_item":
                name_node = child.child_by_field_name("name")
                if name_node is None:
                    prev_was_test_attr = False
                    continue
                name = _node_text(name_node, source)
                new_scope = [*scope_names, name]
                qname = ".".join(new_scope)
                start_line = child.start_point[0] + 1
                end_line = child.end_point[0] + 1
                fn_hash = _normalized_ast_hash(child, source)
                if prev_was_test_attr:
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
                    kind = SymbolKind.METHOD if scope_names else SymbolKind.FUNCTION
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
                prev_was_test_attr = False
                body = child.child_by_field_name("body")
                if body is not None:
                    self._walk(body, source, rel_path, is_test_file, new_scope, owner_id, result)

            elif child.type == "use_declaration":
                arg = child.child_by_field_name("argument")
                if arg is not None:
                    spec = _node_text(arg, source).split("{", 1)[0].rstrip(":")
                    if spec:
                        result.imports.append(
                            ImportRef(source_file=rel_path, module_spec=spec, line=child.start_point[0] + 1)
                        )
                prev_was_test_attr = False

            elif child.type == "call_expression":
                fn_node = child.child_by_field_name("function")
                args_node = child.child_by_field_name("arguments")
                if fn_node is not None:
                    raw = _node_text(fn_node, source).replace("::", ".")
                    line = child.start_point[0] + 1
                    if fn_node.type in {"identifier", "field_expression", "scoped_identifier"}:
                        result.calls.append(CallRef(caller_node_id=current_owner_id, callee_name=raw, line=line))
                    else:
                        result.calls.append(
                            CallRef(caller_node_id=current_owner_id, callee_name="", line=line, is_dynamic=True, target_raw=raw)
                        )
                    if fn_node.type != "identifier":
                        self._walk(fn_node, source, rel_path, is_test_file, scope_names, current_owner_id, result)
                if args_node is not None:
                    self._walk(args_node, source, rel_path, is_test_file, scope_names, current_owner_id, result)
                prev_was_test_attr = False

            else:
                prev_was_test_attr = False
                self._walk(child, source, rel_path, is_test_file, scope_names, current_owner_id, result)
