"""Equivalence tests proving incremental indexing produces identical edges to full indexing."""

import random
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


def test_randomized_incremental_equals_full_35_steps(tmp_path: Path) -> None:
    """Randomized 35-step edit sequence verifying incremental == full at every step."""
    rng = random.Random(2026)
    repo = tmp_path / "rand_repo"
    repo.mkdir()
    inc_db = tmp_path / "rand_inc.sqlite"

    mod_names = ["alpha", "beta", "gamma", "delta"]
    fn_pool = ["get", "parse", "compute", "helper", "render"]

    # State per module: imports (list[str]), funcs (dict[str, tuple[str, int]]), classes (list[str])
    state: dict[str, dict] = {
        m: {"exists": True, "imports": [], "funcs": {"compute": ("helper", 1)}, "classes": []}
        for m in mod_names
    }
    state["alpha"]["imports"] = ["beta"]
    state["beta"]["funcs"]["helper"] = ("compute", 2)

    def _render_module(m: str) -> str:
        st = state[m]
        lines = [f"import {imp}" for imp in sorted(set(st["imports"]))]
        for imp in sorted(set(st["imports"])):
            lines.append(f"from {imp} import get")
        lines.append("")
        for fname, (callee, val) in sorted(st["funcs"].items()):
            lines.append(f"def {fname}(x: int = {val}):")
            lines.append(f"    return {callee}(x) if x else {val}")
            lines.append("")
        for cname in sorted(set(st["classes"])):
            lines.append(f"class {cname}:")
            lines.append("    def run(self):")
            lines.append("        return 1")
            lines.append("    def go(self):")
            lines.append("        return self.run()")
            lines.append("")
        return "\n".join(lines) or "# empty\n"

    for m in mod_names:
        (repo / f"{m}.py").write_text(_render_module(m), encoding="utf-8")

    CodeIndexer().index(repo, inc_db, full=True)
    _assert_equivalent(repo, inc_db, tmp_path, 0)

    for step in range(1, 36):
        m = rng.choice(mod_names)
        op = rng.choice(["add_fn", "del_fn", "body_edit", "toggle_import", "toggle_class", "toggle_file"])
        st = state[m]

        if op == "toggle_file" and m != "alpha":
            st["exists"] = not st["exists"]
            p = repo / f"{m}.py"
            if st["exists"]:
                p.write_text(_render_module(m), encoding="utf-8")
            elif p.exists():
                p.unlink()
        else:
            if not st["exists"]:
                st["exists"] = True
            if op == "add_fn":
                fn = rng.choice(fn_pool)
                callee = rng.choice(fn_pool)
                st["funcs"][fn] = (callee, rng.randint(1, 99))
            elif op == "del_fn" and st["funcs"]:
                fn = rng.choice(list(st["funcs"].keys()))
                del st["funcs"][fn]
            elif op == "body_edit" and st["funcs"]:
                fn = rng.choice(list(st["funcs"].keys()))
                callee, _ = st["funcs"][fn]
                st["funcs"][fn] = (callee, rng.randint(100, 999))
            elif op == "toggle_import":
                other = rng.choice([x for x in mod_names if x != m])
                if other in st["imports"]:
                    st["imports"].remove(other)
                else:
                    st["imports"].append(other)
            elif op == "toggle_class":
                cname = rng.choice(["Worker", "Runner"])
                if cname in st["classes"]:
                    st["classes"].remove(cname)
                else:
                    st["classes"].append(cname)
            (repo / f"{m}.py").write_text(_render_module(m), encoding="utf-8")

        _assert_equivalent(repo, inc_db, tmp_path, step)
