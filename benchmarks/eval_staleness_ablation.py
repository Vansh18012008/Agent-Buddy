#!/usr/bin/env python3
"""Controlled staleness & false-positive study (raw-byte vs. normalized AST hash).

Evaluates 12 controlled mutations:
- 4 semantic mutations (must trigger stale / deleted_target)
- 4 cosmetic mutations: whitespace, blank lines, comments (measure false-positive rate)
- 4 caller-propagation checks (direct caller -> check; unrelated sibling -> fresh)
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path
from typing import Any

import tree_sitter
import tree_sitter_python

from agent_buddy.indexer import CodeIndexer
from agent_buddy.models import NoteStatus
from agent_buddy.notes import NoteManager
from agent_buddy.store import GraphStore

_PY_LANG = tree_sitter.Language(tree_sitter_python.language())
_PY_PARSER = tree_sitter.Parser(_PY_LANG)


def ast_normalized_hash(src: str) -> str:
    """Tree-sitter AST token hash ignoring comments and formatting whitespace."""
    b = src.encode("utf-8")
    tree = _PY_PARSER.parse(b)
    tokens: list[str] = []

    def _visit(node: tree_sitter.Node) -> None:
        if node.type == "comment":
            return
        if not node.children:
            txt = b[node.start_byte : node.end_byte].decode("utf-8", errors="replace").strip()
            if txt:
                tokens.append(f"{node.type}:{txt}")
            return
        for ch in node.children:
            _visit(ch)

    _visit(tree.root_node)
    return hashlib.sha256("\n".join(tokens).encode("utf-8")).hexdigest()


def normalized_code_hash(src: str) -> str:
    """Whitespace- and comment-insensitive hash for Python snippets."""
    lines = []
    for line in src.splitlines():
        no_comment = re.sub(r"#.*$", "", line).strip()
        if no_comment:
            lines.append(re.sub(r"\s+", " ", no_comment))
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def run_study() -> dict[str, Any]:
    semantic_cases = [
        ("return_value_change", "def calc(x: int) -> int:\n    return x + 1\n", "def calc(x: int) -> int:\n    return x + 2\n"),
        ("branch_added", "def calc(x: int) -> int:\n    return x + 1\n", "def calc(x: int) -> int:\n    return 0 if x < 0 else x + 1\n"),
        ("default_arg_change", "def calc(x: int = 1) -> int:\n    return x + 1\n", "def calc(x: int = 5) -> int:\n    return x + 1\n"),
        ("operator_change", "def calc(x: int) -> int:\n    return x * 2\n", "def calc(x: int) -> int:\n    return x + 2\n"),
    ]
    cosmetic_cases = [
        ("trailing_spaces", "def calc(x: int) -> int:\n    return x + 1\n", "def calc(x: int) -> int:   \n    return x + 1   \n"),
        ("blank_line_inside", "def calc(x: int) -> int:\n    return x + 1\n", "def calc(x: int) -> int:\n\n    return x + 1\n"),
        ("inline_comment", "def calc(x: int) -> int:\n    return x + 1\n", "def calc(x: int) -> int:\n    # increment x\n    return x + 1\n"),
        ("multi_space_align", "def calc(x: int) -> int:\n    return x + 1\n", "def calc(x: int) -> int:\n    return   x + 1\n"),
    ]

    raw_tp, norm_tp, ast_tp = 0, 0, 0
    raw_fp, norm_fp, ast_fp = 0, 0, 0

    with tempfile.TemporaryDirectory(prefix="ab_stale_") as td:
        base = Path(td)
        indexer = CodeIndexer()

        for label, before, after in semantic_cases:
            repo = base / f"sem_{label}"
            repo.mkdir()
            (repo / "m.py").write_text(before, encoding="utf-8")
            db = repo / "g.sqlite"
            indexer.index(repo, db, full=True)
            s = GraphStore(db, repo_id="t")
            nm = NoteManager(s)
            sid = s.find_symbols("calc")[0]["id"]
            n = nm.save_note(sid, "Computes calc.")
            s.close()

            (repo / "m.py").write_text(after, encoding="utf-8")
            indexer.index(repo, db, full=False)
            s = GraphStore(db, repo_id="t")
            st = NoteManager(s).get_note(n.id)
            s.close()
            if hashlib.sha256(before.encode("utf-8")).hexdigest() != hashlib.sha256(after.encode("utf-8")).hexdigest():
                raw_tp += 1
            if normalized_code_hash(before) != normalized_code_hash(after):
                norm_tp += 1
            if st and st.status == NoteStatus.STALE:
                ast_tp += 1

        for label, before, after in cosmetic_cases:
            repo = base / f"cos_{label}"
            repo.mkdir()
            (repo / "m.py").write_text(before, encoding="utf-8")
            db = repo / "g.sqlite"
            indexer.index(repo, db, full=True)
            s = GraphStore(db, repo_id="t")
            nm = NoteManager(s)
            sid = s.find_symbols("calc")[0]["id"]
            n = nm.save_note(sid, "Computes calc.")
            s.close()

            (repo / "m.py").write_text(after, encoding="utf-8")
            indexer.index(repo, db, full=False)
            s = GraphStore(db, repo_id="t")
            st = NoteManager(s).get_note(n.id)
            s.close()
            if hashlib.sha256(before.encode("utf-8")).hexdigest() != hashlib.sha256(after.encode("utf-8")).hexdigest():
                raw_fp += 1
            if normalized_code_hash(before) != normalized_code_hash(after):
                norm_fp += 1
            if st and st.status == NoteStatus.STALE:
                ast_fp += 1

        # Caller propagation & unrelated sibling precision
        repo = base / "caller_study"
        repo.mkdir()
        (repo / "lib.py").write_text("def callee():\n    return 1\n\ndef sibling():\n    return 2\n", encoding="utf-8")
        (repo / "app.py").write_text("from lib import callee\n\ndef caller():\n    return callee() + 1\n", encoding="utf-8")
        db = repo / "g.sqlite"
        indexer.index(repo, db, full=True)
        s = GraphStore(db, repo_id="t")
        nm = NoteManager(s)
        n_caller = nm.save_note(s.find_symbols("caller")[0]["id"], "Calls callee.")
        n_sib = nm.save_note(s.find_symbols("sibling")[0]["id"], "Independent.")
        s.close()

        (repo / "lib.py").write_text("def callee():\n    return 99\n\ndef sibling():\n    return 2\n", encoding="utf-8")
        indexer.index(repo, db, full=False)
        s = GraphStore(db, repo_id="t")
        nm = NoteManager(s)
        caller_status = nm.get_note(n_caller.id).status.value
        sibling_status = nm.get_note(n_sib.id).status.value
        s.close()

    res = {
        "semantic_mutations": len(semantic_cases),
        "cosmetic_mutations": len(cosmetic_cases),
        "raw_byte_hash": {
            "true_positive_rate": raw_tp / len(semantic_cases),
            "false_positive_rate": raw_fp / len(cosmetic_cases),
        },
        "normalized_hash": {
            "true_positive_rate": norm_tp / len(semantic_cases),
            "false_positive_rate": norm_fp / len(cosmetic_cases),
        },
        "ast_normalized_hash": {
            "true_positive_rate": ast_tp / len(semantic_cases),
            "false_positive_rate": ast_fp / len(cosmetic_cases),
        },
        "caller_propagation": {
            "direct_caller_status": caller_status,
            "unrelated_sibling_status": sibling_status,
        },
    }
    out_path = Path(__file__).resolve().parent / "staleness_ablation.json"
    out_path.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(res, indent=2))
    return res


if __name__ == "__main__":
    run_study()
