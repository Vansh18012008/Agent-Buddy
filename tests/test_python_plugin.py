"""Focused tests for the Python Tree-sitter plugin."""

from agent_buddy.models import SymbolKind
from agent_buddy.plugins.python_plugin import PythonPlugin


def test_python_classes_methods_nested_functions_and_calls() -> None:
    src = b'''
import os
from pkg.helpers import compute

class Greeter:
    def greet(self, name: str) -> str:
        def format_name(n: str) -> str:
            return n.strip()
        return compute(format_name(name))

def dynamic_caller(obj, attr: str):
    fn = getattr(obj, attr)
    return fn()
'''
    res = PythonPlugin().parse_file("app/greeter.py", src)
    assert res.has_syntax_errors is False
    assert res.is_test_file is False

    by_qname = {s.qualified_name: s for s in res.symbols}
    assert by_qname["Greeter"].kind == SymbolKind.CLASS
    assert by_qname["Greeter.greet"].kind == SymbolKind.METHOD
    assert by_qname["Greeter.greet.format_name"].kind == SymbolKind.FUNCTION
    assert "def greet(self, name: str) -> str" in by_qname["Greeter.greet"].signature

    imp_mods = {i.module_spec for i in res.imports}
    assert "os" in imp_mods
    assert "pkg.helpers" in imp_mods

    static_callees = {c.callee_name for c in res.calls if not c.is_dynamic}
    assert "compute" in static_callees
    assert "format_name" in static_callees

    dynamic_calls = [c for c in res.calls if c.is_dynamic]
    assert any("getattr" in c.target_raw for c in dynamic_calls)


def test_python_syntax_errors_still_recover_partial_symbols() -> None:
    src = b'''
def healthy() -> int:
    return 1

def broken(:
    return
'''
    res = PythonPlugin().parse_file("app/broken.py", src)
    assert res.has_syntax_errors is True
    names = {s.name for s in res.symbols}
    assert "healthy" in names


def test_python_test_file_emits_test_nodes() -> None:
    src = b'''
from app.greeter import Greeter

def test_greet_user():
    g = Greeter()
    assert g.greet(" Ada ") == "Ada"
'''
    res = PythonPlugin().parse_file("tests/test_greeter.py", src)
    assert res.is_test_file is True
    assert len(res.tests) == 1
    assert res.tests[0].name == "test_greet_user"
    assert any(c.caller_node_id == res.tests[0].node_id and c.callee_name == "Greeter" for c in res.calls)
