"""Project configuration loader for Agent Buddy."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AgentBuddyConfig:
    """Configuration for exclusions, storage location, context budget, and worker cap."""

    exclude_dirs: tuple[str, ...] = ()
    db_path: str = ".agent-buddy/graph.sqlite"
    context_budget: int = 4000
    max_workers: int = 1
    min_files_for_graph: int = 200
    doc_files: tuple[str, ...] = ("CLAUDE.md", "AGENTS.md", "docs/**/*.md")
    lock_file: str = ".agent-buddy-lock.json"
    fail_on_check: bool = False

    def resolve_db_path(self, repo_root: Path, override: Path | None = None) -> Path:
        if override is not None:
            return override.resolve()
        p = Path(self.db_path)
        return p.resolve() if p.is_absolute() else (repo_root.resolve() / p).resolve()


def load_config(repo_root: Path) -> AgentBuddyConfig:
    """Load `.agent-buddy.toml` or `.agent-buddy.json` from repo_root if present."""
    root = repo_root.resolve()
    toml_path = root / ".agent-buddy.toml"
    json_path = root / ".agent-buddy.json"

    data: dict = {}
    if toml_path.is_file():
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    elif json_path.is_file():
        data = json.loads(json_path.read_text(encoding="utf-8"))

    if isinstance(data, dict):
        raw_section = data.get("agent_buddy", data)
        if not isinstance(raw_section, dict):
            raise ValueError("`agent_buddy` configuration section must be a mapping/table.")
        section = raw_section
    else:
        raise ValueError("Configuration root must be a mapping/table.")

    raw_excludes = section.get("exclude_dirs", ())
    if isinstance(raw_excludes, str) or not isinstance(raw_excludes, (list, tuple, set)):
        raise ValueError("`exclude_dirs` must be a list of directory names, not a string.")
    excludes = tuple(str(x) for x in raw_excludes)
    db_path = str(section.get("db_path", ".agent-buddy/graph.sqlite"))
    budget = max(100, int(section.get("context_budget", 4000)))
    max_workers = max(1, int(section.get("max_workers", 1)))
    min_files = max(0, int(section.get("min_files_for_graph", 200)))
    raw_docs = section.get("doc_files", ("CLAUDE.md", "AGENTS.md", "docs/**/*.md"))
    if isinstance(raw_docs, str) or not isinstance(raw_docs, (list, tuple, set)):
        raise ValueError("`doc_files` must be a list of glob patterns, not a string.")
    doc_files = tuple(str(x) for x in raw_docs)
    lock_file = str(section.get("lock_file", ".agent-buddy-lock.json"))
    fail_on_check = bool(section.get("fail_on_check", False))
    return AgentBuddyConfig(
        exclude_dirs=excludes,
        db_path=db_path,
        context_budget=budget,
        max_workers=max_workers,
        min_files_for_graph=min_files,
        doc_files=doc_files,
        lock_file=lock_file,
        fail_on_check=fail_on_check,
    )
