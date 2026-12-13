"""Shared language-independent graph data model for Agent Buddy."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import StrEnum


class NodeKind(StrEnum):
    FILE = "File"
    SYMBOL = "Symbol"
    TEST = "Test"
    NOTE = "Note"
    DECISION = "Decision"


class SymbolKind(StrEnum):
    MODULE = "module"
    CLASS = "class"
    FUNCTION = "function"
    METHOD = "method"
    INTERFACE = "interface"
    TYPE = "type"


class EdgeKind(StrEnum):
    CONTAINS = "contains"
    IMPORTS = "imports"
    CALLS = "calls"
    TESTS = "tests"
    DESCRIBES = "describes"
    CONSTRAINS = "constrains"


class NoteStatus(StrEnum):
    FRESH = "fresh"
    STALE = "stale"
    CHECK = "check"
    DELETED_TARGET = "deleted_target"
    SUPERSEDED = "superseded"


class Confidence(StrEnum):
    EXACT = "exact"
    HEURISTIC = "heuristic"
    UNKNOWN = "unknown"


def sha256_bytes(data: bytes) -> str:
    """Return hex SHA-256 digest for raw bytes."""
    return hashlib.sha256(data).hexdigest()


def file_node_id(rel_path: str) -> str:
    """Return canonical node ID for a File."""
    return f"file:{rel_path}"


def symbol_node_id(rel_path: str, qualified_name: str, occurrence: int = 1) -> str:
    """Return canonical node ID for a Symbol (stable across line-number shifts)."""
    base = f"sym:{rel_path}:{qualified_name}"
    return base if occurrence <= 1 else f"{base}#{occurrence}"


def test_node_id(rel_path: str, qualified_name: str, occurrence: int = 1) -> str:
    """Return canonical node ID for a Test (stable across line-number shifts)."""
    base = f"test:{rel_path}:{qualified_name}"
    return base if occurrence <= 1 else f"{base}#{occurrence}"


@dataclass(frozen=True)
class SymbolRecord:
    """A parsed code symbol (class, function, method, interface, type)."""

    node_id: str
    file_path: str
    name: str
    qualified_name: str
    kind: SymbolKind
    signature: str
    start_line: int
    end_line: int
    content_hash: str
    parent_node_id: str | None = None
    bases: tuple[str, ...] = ()


@dataclass(frozen=True)
class TestRecord:
    """A parsed test case or test function."""

    node_id: str
    file_path: str
    name: str
    qualified_name: str
    start_line: int
    end_line: int
    content_hash: str
    last_result: str = "unknown"


@dataclass(frozen=True)
class ImportRef:
    """A raw import reference extracted from a source file."""

    source_file: str
    module_spec: str
    imported_names: tuple[str, ...] = ()
    is_relative: bool = False
    relative_level: int = 0
    line: int = 0
    aliases: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class CallRef:
    """A call site extracted from a symbol or test."""

    caller_node_id: str
    callee_name: str
    line: int
    is_dynamic: bool = False
    target_raw: str = ""


@dataclass(frozen=True)
class EdgeRecord:
    """A typed directed edge in the property graph."""

    source_id: str
    target_id: str | None
    kind: EdgeKind
    confidence: Confidence = Confidence.EXACT
    target_raw: str = ""
    file_path: str = ""
    line: int = 0


@dataclass(frozen=True)
class NoteRecord:
    """An agent-learned note attached to a File or Symbol."""

    id: str
    target_id: str
    text: str
    target_hash: str
    status: NoteStatus
    created_at: float
    updated_at: float
    agent_name: str | None = None
    session_id: str | None = None
    superseded_by: str | None = None


@dataclass(frozen=True)
class DecisionRecord:
    """An architectural or implementation decision constraining a File or Symbol."""

    id: str
    target_id: str
    choice: str
    rationale: str
    target_hash: str
    status: NoteStatus
    created_at: float
    updated_at: float
    agent_name: str | None = None
    session_id: str | None = None


@dataclass
class ParseResult:
    """Language-agnostic output returned by any LanguagePlugin."""

    file_path: str
    language: str
    content_hash: str
    has_syntax_errors: bool = False
    is_test_file: bool = False
    mtime_ns: int = 0
    file_size: int = 0
    symbols: list[SymbolRecord] = field(default_factory=list)
    tests: list[TestRecord] = field(default_factory=list)
    imports: list[ImportRef] = field(default_factory=list)
    calls: list[CallRef] = field(default_factory=list)
