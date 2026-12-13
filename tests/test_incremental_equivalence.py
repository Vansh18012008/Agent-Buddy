"""Equivalence tests proving incremental indexing produces identical edges to full indexing."""

from pathlib import Path

from agent_buddy.indexer import CodeIndexer
from agent_buddy.store import GraphStore


def _edge_set(db_path: Path) -> set[tuple[str, str, str | None, str, str]]:
    store = GraphStore(db_path, repo_id="eq")
    try:
        rows = store.conn.execute(
            "SELECT kind, source_id, target_id, confidence, target_raw FROM edges"
        ).fetchall()
        return {
            (r["kind"], r["source_id"], r["target_id"], r["confidence"], r["target_raw"])
            for r in rows
        }
    finally:
        store.close()


def _assert_equivalent(repo: Path, inc_db: Path, tmp_path: Path, step: int) -> None:
    indexer = CodeIndexer()
    indexer.index(repo, inc_db, full=False)
    full_db = tmp_path / f"full_{step}.sqlite"
    indexer.index(repo, full_db, full=True)
    assert _edge_set(inc_db) == _edge_set(full_db), f"Mismatch at step {step}"


def test_incremental_equals_full_across_edit_sequence(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    inc_db = tmp_path / "inc.sqlite"

    # Initial repo
    (repo / "lib.py").write_text(
        "def helper(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    (repo / "classes.py").write_text(
        "class A:\n    def run(self):\n        return 1\n"
        "    def go(self):\n        return self.run()\n",
        encoding="utf-8",
    )
    (repo / "app.py").write_text(
        "from lib import helper\nfrom missing_mod import future_fn\n\n"
        "def main():\n    return helper(1) + future_fn()\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_app.py").write_text(
        "from app import main\n\ndef test_main():\n    assert main() == 2\n",
        encoding="utf-8",
    )

    CodeIndexer().index(repo, inc_db, full=True)
    _assert_equivalent(repo, inc_db, tmp_path, 0)

    # 1. Body-only edit
    (repo / "lib.py").write_text(
        "def helper(x: int) -> int:\n    return x + 42\n",
        encoding="utf-8",
    )
    _assert_equivalent(repo, inc_db, tmp_path, 1)

    # 2. Rename a symbol
    (repo / "lib.py").write_text(
        "def compute_helper(x: int) -> int:\n    return x + 42\n",
        encoding="utf-8",
    )
    _assert_equivalent(repo, inc_db, tmp_path, 2)

    # 3. Add a same-named method in another class (changes bare-call uniqueness)
    (repo / "classes.py").write_text(
        "class A:\n    def run(self):\n        return 1\n"
        "    def go(self):\n        return self.run()\n\n"
        "class B:\n    def run(self):\n        return 2\n",
        encoding="utf-8",
    )
    _assert_equivalent(repo, inc_db, tmp_path, 3)

    # 4. Change import in caller
    (repo / "app.py").write_text(
        "from lib import compute_helper\nfrom missing_mod import future_fn\n\n"
        "def main():\n    return compute_helper(1) + future_fn()\n",
        encoding="utf-8",
    )
    _assert_equivalent(repo, inc_db, tmp_path, 4)

    # 5. Move function between files
    (repo / "lib.py").write_text("", encoding="utf-8")
    (repo / "moved_lib.py").write_text(
        "def compute_helper(x: int) -> int:\n    return x + 42\n",
        encoding="utf-8",
    )
    _assert_equivalent(repo, inc_db, tmp_path, 5)

    # 6. Add new file resolving previously-unknown import
    (repo / "missing_mod.py").write_text(
        "def future_fn():\n    return 10\n",
        encoding="utf-8",
    )
    _assert_equivalent(repo, inc_db, tmp_path, 6)

    # 7. Delete a file
    (repo / "lib.py").unlink()
    _assert_equivalent(repo, inc_db, tmp_path, 7)
