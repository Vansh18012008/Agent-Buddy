"""Tree-sitter JavaScript / TypeScript language plugin."""

from __future__ import annotations

from pathlib import Path

import tree_sitter
import tree_sitter_javascript
import tree_sitter_typescript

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

_JS_LANGUAGE = tree_sitter.Language(tree_sitter_javascript.language())
_TS_LANGUAGE = tree_sitter.Language(tree_sitter_typescript.language_typescript())
_TSX_LANGUAGE = tree_sitter.Language(tree_sitter_typescript.language_tsx())

_TEST_CALLEES = {"it", "test", "describe"}


def _is_jsts_test_file(rel_path: str) -> bool:
    p = Path(rel_path)
    name = p.name
    parts = set(p.parts[:-1])
    return (
        ".test." in name
        or ".spec." in name
        or "tests" in parts
        or "__tests__" in parts
    )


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


def _extract_signature(node: tree_sitter.Node, source: bytes) -> str:
    body = node.child_by_field_name("body")
    end_byte = body.start_byte if body is not None else node.end_byte
    header = source[node.start_byte : end_byte].decode("utf-8", errors="replace").strip()
    return " ".join(header.splitlines()).rstrip("{").strip()


def _strip_quotes(text: str) -> str:
    if len(text) >= 2 and text[0] in ("'", '"', "`") and text[-1] == text[0]:
        return text[1:-1]
    return text


class JavaScriptTypeScriptPlugin(LanguagePlugin):
    """Extracts symbols, tests, imports, and calls from JS/JSX/TS/TSX files."""

    name = "javascript_typescript"
    extensions = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")

    def __init__(self) -> None:
        self._js_parser = tree_sitter.Parser(_JS_LANGUAGE)
        self._ts_parser = tree_sitter.Parser(_TS_LANGUAGE)
        self._tsx_parser = tree_sitter.Parser(_TSX_LANGUAGE)

    def _parser_for(self, rel_path: str) -> tuple[tree_sitter.Parser, str]:
        ext = Path(rel_path).suffix.lower()
        if ext in {".ts", ".mts", ".cts"}:
            return self._ts_parser, "typescript"
        if ext == ".tsx":
            return self._tsx_parser, "tsx"
        return self._js_parser, "javascript"

    def parse_file(self, rel_path: str, source: bytes) -> ParseResult:
        parser, lang_label = self._parser_for(rel_path)
        tree = parser.parse(source)
        root = tree.root_node
        is_test_file = _is_jsts_test_file(rel_path)
        result = ParseResult(
            file_path=rel_path,
            language=lang_label,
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
        current_owner_id: str,
        result: ParseResult,
    ) -> None:
        for child in node.children:
            self._visit_node(
                child, source, rel_path, is_test_file, scope_names, current_owner_id, result
            )

    def _visit_node(
        self,
        child: tree_sitter.Node,
        source: bytes,
        rel_path: str,
        is_test_file: bool,
        scope_names: list[str],
        current_owner_id: str,
        result: ParseResult,
    ) -> None:
        if child.type == "export_statement":
            if child.child_by_field_name("source") is not None:
                self._extract_import(child, source, rel_path, result)
            self._walk(
                child,
                source,
                rel_path,
                is_test_file,
                scope_names,
                current_owner_id,
                result,
            )
            return

        if child.type == "class_declaration":
            name_node = child.child_by_field_name("name")
            if name_node is None:
                return
            name = _node_text(name_node, source)
            new_scope = [*scope_names, name]
            qname = ".".join(new_scope)
            start_line = child.start_point[0] + 1
            end_line = child.end_point[0] + 1
            bases: list[str] = []
            for sub in child.children:
                if sub.type == "class_heritage":
                    for hc in sub.named_children:
                        if hc.type == "extends_clause":
                            for ec in hc.named_children:
                                if ec.type in {"identifier", "type_identifier", "member_expression"}:
                                    bases.append(_node_text(ec, source))
                        elif hc.type in {"identifier", "type_identifier", "member_expression"}:
                            bases.append(_node_text(hc, source))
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
                    start_line=start_line,
                    end_line=end_line,
                    content_hash=_normalized_ast_hash(child, source),
                    parent_node_id=current_owner_id,
                    bases=tuple(bases),
                )
            )
            body = child.child_by_field_name("body")
            if body is not None:
                self._walk(body, source, rel_path, is_test_file, new_scope, sym_id, result)

        elif child.type in {"function_declaration", "generator_function_declaration", "method_definition"} or (
            child.type in {"function_expression", "arrow_function"}
            and child.parent is not None
            and child.parent.type == "export_statement"
        ):
            name_node = child.child_by_field_name("name")
            if name_node is None:
                if child.parent is not None and child.parent.type == "export_statement":
                    name = "default"
                else:
                    self._walk(child, source, rel_path, is_test_file, scope_names, current_owner_id, result)
                    return
            else:
                name = _node_text(name_node, source)
            new_scope = [*scope_names, name]
            qname = ".".join(new_scope)
            start_line = child.start_point[0] + 1
            end_line = child.end_point[0] + 1
            kind = SymbolKind.METHOD if child.type == "method_definition" else SymbolKind.FUNCTION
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
                    start_line=start_line,
                    end_line=end_line,
                    content_hash=_normalized_ast_hash(child, source),
                    parent_node_id=current_owner_id,
                )
            )
            body = child.child_by_field_name("body")
            if body is not None:
                self._visit_node(body, source, rel_path, is_test_file, new_scope, sym_id, result)

        elif child.type in {"interface_declaration", "type_alias_declaration"}:
            name_node = child.child_by_field_name("name")
            if name_node is None:
                return
            name = _node_text(name_node, source)
            new_scope = [*scope_names, name]
            qname = ".".join(new_scope)
            start_line = child.start_point[0] + 1
            end_line = child.end_point[0] + 1
            kind = SymbolKind.INTERFACE if child.type == "interface_declaration" else SymbolKind.TYPE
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
                    start_line=start_line,
                    end_line=end_line,
                    content_hash=_normalized_ast_hash(child, source),
                    parent_node_id=current_owner_id,
                )
            )

        elif child.type in {"lexical_declaration", "variable_declaration"}:
            self._extract_var_functions(
                child, source, rel_path, is_test_file, scope_names, current_owner_id, result
            )

        elif child.type in {"public_field_definition", "field_definition"}:
            name_node = child.child_by_field_name("name")
            val_node = child.child_by_field_name("value")
            if name_node is not None and val_node is not None and val_node.type in {"arrow_function", "function_expression"}:
                name = _node_text(name_node, source)
                new_scope = [*scope_names, name]
                qname = ".".join(new_scope)
                start_line = child.start_point[0] + 1
                end_line = child.end_point[0] + 1
                self._occ[f"sym:{qname}"] = self._occ.get(f"sym:{qname}", 0) + 1
                sym_id = symbol_node_id(rel_path, qname, self._occ[f"sym:{qname}"])
                result.symbols.append(
                    SymbolRecord(
                        node_id=sym_id,
                        file_path=rel_path,
                        name=name,
                        qualified_name=qname,
                        kind=SymbolKind.METHOD,
                        signature=f"{name} = {_extract_signature(val_node, source)}",
                        start_line=start_line,
                        end_line=end_line,
                        content_hash=_normalized_ast_hash(child, source),
                        parent_node_id=current_owner_id,
                    )
                )
                body = val_node.child_by_field_name("body")
                if body is not None:
                    self._visit_node(body, source, rel_path, is_test_file, new_scope, sym_id, result)
            elif val_node is not None:
                self._visit_node(val_node, source, rel_path, is_test_file, scope_names, current_owner_id, result)

        elif child.type == "import_statement":
            self._extract_import(child, source, rel_path, result)

        elif child.type == "call_expression":
            self._handle_call_expression(
                child, source, rel_path, is_test_file, scope_names, current_owner_id, result
            )

        else:
            self._walk(
                child, source, rel_path, is_test_file, scope_names, current_owner_id, result
            )

    def _extract_var_functions(
        self,
        node: tree_sitter.Node,
        source: bytes,
        rel_path: str,
        is_test_file: bool,
        scope_names: list[str],
        current_owner_id: str,
        result: ParseResult,
    ) -> None:
        for decl in node.named_children:
            if decl.type != "variable_declarator":
                continue
            name_node = decl.child_by_field_name("name")
            val_node = decl.child_by_field_name("value")
            if name_node is None or val_node is None:
                continue
            if val_node.type in {"arrow_function", "function_expression"}:
                name = _node_text(name_node, source)
                new_scope = [*scope_names, name]
                qname = ".".join(new_scope)
                start_line = decl.start_point[0] + 1
                end_line = decl.end_point[0] + 1
                self._occ[f"sym:{qname}"] = self._occ.get(f"sym:{qname}", 0) + 1
                sym_id = symbol_node_id(rel_path, qname, self._occ[f"sym:{qname}"])
                result.symbols.append(
                    SymbolRecord(
                        node_id=sym_id,
                        file_path=rel_path,
                        name=name,
                        qualified_name=qname,
                        kind=SymbolKind.FUNCTION,
                        signature=f"{name} = {_extract_signature(val_node, source)}",
                        start_line=start_line,
                        end_line=end_line,
                        content_hash=_normalized_ast_hash(decl, source),
                        parent_node_id=current_owner_id,
                    )
                )
                body = val_node.child_by_field_name("body")
                if body is not None:
                    self._visit_node(body, source, rel_path, is_test_file, new_scope, sym_id, result)
            else:
                self._visit_node(val_node, source, rel_path, is_test_file, scope_names, current_owner_id, result)

    def _extract_import(
        self,
        node: tree_sitter.Node,
        source: bytes,
        rel_path: str,
        result: ParseResult,
    ) -> None:
        src_node = node.child_by_field_name("source")
        if src_node is None:
            return
        spec = _strip_quotes(_node_text(src_node, source))
        line = node.start_point[0] + 1
        names: list[str] = []
        aliases: list[tuple[str, str]] = []
        for child in node.named_children:
            if child.type == "import_clause":
                for sub in child.named_children:
                    if sub.type == "identifier":
                        names.append(_node_text(sub, source))
                    elif sub.type == "named_imports":
                        for spec_node in sub.named_children:
                            if spec_node.type == "import_specifier":
                                nm = spec_node.child_by_field_name("name")
                                al = spec_node.child_by_field_name("alias")
                                if nm is not None:
                                    nm_str = _node_text(nm, source)
                                    names.append(nm_str)
                                    if al is not None:
                                        aliases.append((_node_text(al, source), nm_str))
        result.imports.append(
            ImportRef(
                source_file=rel_path,
                module_spec=spec,
                imported_names=tuple(names),
                is_relative=spec.startswith("."),
                line=line,
                aliases=tuple(aliases),
            )
        )

    def _handle_call_expression(
        self,
        node: tree_sitter.Node,
        source: bytes,
        rel_path: str,
        is_test_file: bool,
        scope_names: list[str],
        current_owner_id: str,
        result: ParseResult,
    ) -> None:
        fn_node = node.child_by_field_name("function")
        args_node = node.child_by_field_name("arguments")
        if fn_node is None:
            return
        callee_raw = _node_text(fn_node, source)
        base_callee = callee_raw.split(".")[0]
        line = node.start_point[0] + 1

        if is_test_file and base_callee in _TEST_CALLEES and args_node is not None:
            named_args = [c for c in args_node.named_children]
            if named_args and named_args[0].type in {"string", "template_string"}:
                test_title = _strip_quotes(_node_text(named_args[0], source))
                new_scope = [*scope_names, test_title]
                qname = ".".join(new_scope)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                if base_callee in {"it", "test"}:
                    self._occ[f"test:{qname}"] = self._occ.get(f"test:{qname}", 0) + 1
                    t_id = test_node_id(rel_path, qname, self._occ[f"test:{qname}"])
                    result.tests.append(
                        TestRecord(
                            node_id=t_id,
                            file_path=rel_path,
                            name=test_title,
                            qualified_name=qname,
                            start_line=start_line,
                            end_line=end_line,
                            content_hash=_normalized_ast_hash(node, source),
                        )
                    )
                    owner_for_body = t_id
                else:
                    owner_for_body = current_owner_id
                for arg in named_args[1:]:
                    self._visit_node(arg, source, rel_path, is_test_file, new_scope, owner_for_body, result)
                return

        if callee_raw == "require" and args_node is not None:
            named_args = [c for c in args_node.named_children]
            if named_args and named_args[0].type in {"string", "template_string"}:
                spec = _strip_quotes(_node_text(named_args[0], source))
                if spec:
                    result.imports.append(
                        ImportRef(
                            source_file=rel_path,
                            module_spec=spec,
                            is_relative=spec.startswith("."),
                            line=line,
                        )
                    )
                return

        if fn_node.type == "identifier":
            if callee_raw == "eval":
                result.calls.append(
                    CallRef(
                        caller_node_id=current_owner_id,
                        callee_name=callee_raw,
                        line=line,
                        is_dynamic=True,
                        target_raw=_node_text(node, source),
                    )
                )
            else:
                result.calls.append(CallRef(caller_node_id=current_owner_id, callee_name=callee_raw, line=line))
        elif fn_node.type == "member_expression":
            obj_node = fn_node.child_by_field_name("object")
            prop_node = fn_node.child_by_field_name("property")
            if (
                obj_node is not None
                and prop_node is not None
                and (obj_node.type == "call_expression" or "\n" in callee_raw or len(callee_raw) > 120)
            ):
                compact_callee = f"?.{_node_text(prop_node, source)}"
            else:
                compact_callee = callee_raw
            result.calls.append(CallRef(caller_node_id=current_owner_id, callee_name=compact_callee, line=line))
            self._walk(fn_node, source, rel_path, is_test_file, scope_names, current_owner_id, result)
        else:
            result.calls.append(
                CallRef(
                    caller_node_id=current_owner_id,
                    callee_name="",
                    line=line,
                    is_dynamic=True,
                    target_raw=callee_raw,
                )
            )
            self._visit_node(fn_node, source, rel_path, is_test_file, scope_names, current_owner_id, result)

        if args_node is not None:
            self._walk(args_node, source, rel_path, is_test_file, scope_names, current_owner_id, result)
