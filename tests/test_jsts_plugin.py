"""Focused tests for the JavaScript/TypeScript Tree-sitter plugin."""

from agent_buddy.models import SymbolKind
from agent_buddy.plugins.jsts_plugin import JavaScriptTypeScriptPlugin


def test_ts_classes_methods_nested_arrow_and_imports() -> None:
    src = b'''
import { formatName } from './helpers';

export interface Config {
  prefix: string;
}

export class Service {
  run(name: string): string {
    const inner = (v: string) => v.trim();
    return formatName(inner(name));
  }
}

export function dispatch(handlers: Record<string, () => void>, key: string) {
  return handlers[key]();
}
'''
    res = JavaScriptTypeScriptPlugin().parse_file("src/service.ts", src)
    assert res.has_syntax_errors is False
    assert res.language == "typescript"

    by_qname = {s.qualified_name: s for s in res.symbols}
    assert by_qname["Config"].kind == SymbolKind.INTERFACE
    assert by_qname["Service"].kind == SymbolKind.CLASS
    assert by_qname["Service.run"].kind == SymbolKind.METHOD
    assert by_qname["Service.run.inner"].kind == SymbolKind.FUNCTION
    assert by_qname["dispatch"].kind == SymbolKind.FUNCTION

    assert any(i.module_spec == "./helpers" and i.is_relative for i in res.imports)

    static_callees = {c.callee_name for c in res.calls if not c.is_dynamic}
    assert "formatName" in static_callees
    assert "inner" in static_callees

    dynamic_calls = [c for c in res.calls if c.is_dynamic]
    assert any("handlers[key]" in c.target_raw for c in dynamic_calls)


def test_ts_syntax_errors_preserve_flag_and_partial_symbols() -> None:
    src = b'''
export function validFn(): number {
  return 42;
}

export function brokenFn( {
  return 0;
}
'''
    res = JavaScriptTypeScriptPlugin().parse_file("src/broken.ts", src)
    assert res.has_syntax_errors is True
    assert any(s.name == "validFn" for s in res.symbols)


def test_ts_vitest_test_nodes_extracted() -> None:
    src = b'''
import { describe, it, expect } from 'vitest';
import { validFn } from './broken';

describe('suite', () => {
  it('calls validFn', () => {
    expect(validFn()).toBe(42);
  });
});
'''
    res = JavaScriptTypeScriptPlugin().parse_file("tests/broken.test.ts", src)
    assert res.is_test_file is True
    assert len(res.tests) == 1
    assert res.tests[0].name == "calls validFn"
    assert any(c.caller_node_id == res.tests[0].node_id and c.callee_name == "validFn" for c in res.calls)
