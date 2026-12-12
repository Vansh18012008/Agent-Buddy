"""Abstract interface for Tree-sitter language plugins."""

from __future__ import annotations

from abc import ABC, abstractmethod

from agent_buddy.models import ParseResult


class LanguagePlugin(ABC):
    """Extracts language-agnostic File, Symbol, Test, Import, and Call records."""

    name: str
    extensions: tuple[str, ...]

    @abstractmethod
    def parse_file(self, rel_path: str, source: bytes) -> ParseResult:
        """Parse source bytes for rel_path and return a ParseResult."""
