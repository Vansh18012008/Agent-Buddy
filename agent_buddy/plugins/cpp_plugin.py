"""Tree-sitter C / C++ language plugin."""

from __future__ import annotations

from pathlib import Path

import tree_sitter
import tree_sitter_c
import tree_sitter_cpp

from agent_buddy.models import (
    CallRef,
    ImportRef,
    ParseResult,
    SymbolKind,
    SymbolRecord,
    sha256_bytes,
    symbol_node_id,
)
from agent_buddy.plugins.base import LanguagePlugin

_C_LANGUAGE = tree_sitter.Language(tree_sitter_c.language())
_CPP_LANGUAGE = tree_sitter.Language(tree_sitter_cpp.language())


def _node_text(node: tree_sitter.Node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _normalized_ast_hash(node: tree_sitter.Node, source: bytes) -> str:
    """Hash concatenated leaf-token bytes, skipping C/C++ comments."""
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


def _extract_signature(node: tree_sitter.Node, source: bytes) -> str:
    body = node.child_by_field_name("body")
    end_byte = body.start_byte if body is not None else node.end_byte
    header = source[node.start_byte : end_byte].decode("utf-8", errors="replace").strip()
    return " ".join(header.splitlines()).rstrip("{").strip()


def _extract_func_name(decl: tree_sitter.Node | None, source: bytes) -> str:
    cur = decl
    while cur is not None:
        if cur.type in {"identifier", "field_identifier", "qualified_identifier", "destructor_name", "operator_name"}:
            return _node_text(cur, source).replace("::", ".")
        nxt = cur.child_by_field_name("declarator")
        if nxt is None:
            for ch in cur.named_children:
                if ch.type in {"identifier", "field_identifier", "qualified_identifier", "function_declarator", "pointer_declarator"}:
                    nxt = ch
                    break
        cur = nxt
    return ""


class CppPlugin(LanguagePlugin):
    """Extracts symbols, includes, and calls from C and C++ files."""

    name = "cpp"
    extensions = (".c", ".h", ".cpp", ".hpp", ".cc", ".cxx")

    def __init__(self) -> None:
        self._c_parser = tree_sitter.Parser(_C_LANGUAGE)
        self._cpp_parser = tree_sitter.Parser(_CPP_LANGUAGE)

    def parse_file(self, rel_path: str, source: bytes) -> ParseResult:
        ext = Path(rel_path).suffix.lower()
        parser = self._c_parser if ext in {".c", ".h"} else self._cpp_parser
        tree = parser.parse(source)
        root = tree.root_node
        is_test_file = "test" in Path(rel_path).parts or "tests" in Path(rel_path).parts or Path(rel_path).name.startswith("test_")
        result = ParseResult(
            file_path=rel_path,
            language="c" if ext == ".c" else self.name,
            content_hash=sha256_bytes(source),
            has_syntax_errors=root.has_error,
            is_test_file=is_test_file,
        )
        self._occ: dict[str, int] = {}
        self._walk(root, source, rel_path, [], f"file:{rel_path}", result)
        return result

    def _walk(
        self,
        node: tree_sitter.Node,
        source: bytes,
        rel_path: str,
        scope_names: list[str],
        current_owner_id: str,
        result: ParseResult,
    ) -> None:
        for child in node.children:
            if child.type in {"class_specifier", "struct_specifier"}:
                name_node = child.child_by_field_name("name")
                body = child.child_by_field_name("body")
                if name_node is None or body is None:
                    continue
                name = _node_text(name_node, source)
                new_scope = [*scope_names, name]
                qname = ".".join(new_scope)
                bases: list[str] = []
                for sub in child.children:
                    if sub.type == "base_class_clause":
                        for bc in sub.named_children:
                            if bc.type in {"type_identifier", "qualified_identifier"}:
                                bases.append(_node_text(bc, source).replace("::", "."))
                self._occ[f"sym:{qname}"] = self._occ.get(f"sym:{qname}", 0) + 1
                sym_id = symbol_node_id(rel_path, qname, self._occ[f"sym:{qname}"])
                result.symbols.append(
                    SymbolRecord(
                        node_id=sym_id,
                        file_path=rel_path,
                        name=name,
                        qualified_name=qname,
                        kind=SymbolKind.CLASS,
                        signature=_extract_signature(child, source),
                        start_line=child.start_point[0] + 1,
                        end_line=child.end_point[0] + 1,
                        content_hash=_normalized_ast_hash(child, source),
                        parent_node_id=current_owner_id,
                        bases=tuple(bases),
                    )
                )
                self._walk(body, source, rel_path, new_scope, sym_id, result)

            elif child.type == "function_definition":
                decl = child.child_by_field_name("declarator")
                raw_name = _extract_func_name(decl, source)
                if not raw_name:
                    continue
                short_name = raw_name.split(".")[-1]
                new_scope = [*scope_names, raw_name]
                qname = ".".join(new_scope)
                kind = SymbolKind.METHOD if (scope_names or "." in raw_name) else SymbolKind.FUNCTION
                self._occ[f"sym:{qname}"] = self._occ.get(f"sym:{qname}", 0) + 1
                owner_id = symbol_node_id(rel_path, qname, self._occ[f"sym:{qname}"])
                result.symbols.append(
                    SymbolRecord(
                        node_id=owner_id,
                        file_path=rel_path,
                        name=short_name,
                        qualified_name=qname,
                        kind=kind,
                        signature=_extract_signature(child, source),
                        start_line=child.start_point[0] + 1,
                        end_line=child.end_point[0] + 1,
                        content_hash=_normalized_ast_hash(child, source),
                        parent_node_id=current_owner_id,
                    )
                )
                body = child.child_by_field_name("body")
                if body is not None:
                    self._walk(body, source, rel_path, new_scope, owner_id, result)

            elif child.type == "preproc_include":
                path_node = child.child_by_field_name("path")
                if path_node is not None:
                    spec = _node_text(path_node, source).strip('"<> ')
                    if spec:
                        result.imports.append(
                            ImportRef(
                                source_file=rel_path,
                                module_spec=spec,
                                is_relative=_node_text(path_node, source).startswith('"'),
                                line=child.start_point[0] + 1,
                            )
                        )

            elif child.type == "call_expression":
                fn_node = child.child_by_field_name("function")
                args_node = child.child_by_field_name("arguments")
                if fn_node is not None:
                    raw = _node_text(fn_node, source).replace("::", ".").replace("->", ".")
                    line = child.start_point[0] + 1
                    if fn_node.type in {"identifier", "field_expression", "qualified_identifier"}:
                        result.calls.append(CallRef(caller_node_id=current_owner_id, callee_name=raw, line=line))
                    else:
                        result.calls.append(
                            CallRef(caller_node_id=current_owner_id, callee_name="", line=line, is_dynamic=True, target_raw=raw)
                        )
                    if fn_node.type != "identifier":
                        self._walk(fn_node, source, rel_path, scope_names, current_owner_id, result)
                if args_node is not None:
                    self._walk(args_node, source, rel_path, scope_names, current_owner_id, result)

            else:
                self._walk(child, source, rel_path, scope_names, current_owner_id, result)
