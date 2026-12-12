"""Integration tests for exclusions, SQLite store, and incremental indexing."""

from pathlib import Path

from agent_buddy.indexer import CodeIndexer
from agent_buddy.store import SCHEMA_VERSION, GraphStore


def test_exclusions_and_incremental_change_and_delete(tmp_path: Path) -> None:
    repo = tmp_path / "sample_repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / ".venv" / "lib").mkdir(parents=True)
    (repo / "node_modules" / "dep").mkdir(parents=True)

    (repo / ".venv" / "lib" / "ignored.py").write_text("def ignored(): pass\n", encoding="utf-8")
    (repo / "node_modules" / "dep" / "ignored.js").write_text("function ignoredJs() {}\n", encoding="utf-8")

    (repo / "pkg" / "math_ops.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    (repo / "pkg" / "runner.py").write_text(
        "from pkg.math_ops import add\n\ndef run():\n    return add(1, 2)\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_math.py").write_text(
        "from pkg.math_ops import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "graph.sqlite"
    indexer = CodeIndexer()

    rep1 = indexer.index(repo, db_path, full=True)
    assert rep1.total_files_seen == 3
    assert rep1.parsed_files == 3
    assert rep1.deleted_files == 0

    store = GraphStore(db_path, repo_id="test")
    stats1 = store.stats()
    assert stats1["metadata"]["schema_version"] == str(SCHEMA_VERSION)
    assert stats1["files"] == 3
    assert stats1["nodes"]["Test"] == 1
    assert any(e["kind"] == "tests" and e["confidence"] == "exact" for e in stats1["edges"])
    store.close()

    # Incremental no-op
    rep2 = indexer.index(repo, db_path, full=False)
    assert rep2.parsed_files == 0
    assert rep2.skipped_unchanged == 3

    # Modify one file and delete another
    (repo / "pkg" / "math_ops.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n\ndef mul(a: int, b: int) -> int:\n    return a * b\n",
        encoding="utf-8",
    )
    (repo / "pkg" / "runner.py").unlink()

    rep3 = indexer.index(repo, db_path, full=False)
    assert rep3.parsed_files == 1
    assert rep3.skipped_unchanged == 1
    assert rep3.deleted_files == 1

    store = GraphStore(db_path, repo_id="test")
    assert len(store.find_symbols("mul")) == 1
    assert len(store.find_symbols("run")) == 0
    assert store.stats()["files"] == 2
    store.close()
