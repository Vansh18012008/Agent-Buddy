"""Tests for code-anchored documentation staleness linter (`docs_guard.py`)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from agent_buddy.docs_guard import check_docs, doc_suggest, doc_sync, format_report


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)


def test_docs_guard_semantic_vs_cosmetic_caller_check_and_move_suggestion(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    auth = repo / "src" / "auth.py"
    api = repo / "src" / "api.py"
    auth.write_text(
        "def verify_token(tok: str) -> bool:\n"
        '    """Verify token."""\n'
        "    return bool(tok)\n",
        encoding="utf-8",
    )
    api.write_text(
        "from src.auth import verify_token\n\n"
        "def handle_request(tok: str) -> bool:\n"
        "    return verify_token(tok)\n",
        encoding="utf-8",
    )
    (repo / "CLAUDE.md").write_text(
        "# Auth Rules\n"
        "<!-- agent-buddy: sym:src/auth.py:verify_token, sym:src/api.py:handle_request -->\n"
        "`verify_token` checks token presence.\n",
        encoding="utf-8",
    )
    _init_git_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    sync_res = doc_sync(repo)
    assert sync_res["anchors_locked"] == 2 and not sync_res["unresolved"]
    assert (repo / ".agent-buddy-lock.json").is_file()

    # Fresh check
    rep0 = check_docs(repo)
    assert rep0.exit_code == 0 and rep0.counts["fresh"] == 2

    # Cosmetic edit (docstring + comment + whitespace) must remain fresh
    auth.write_text(
        "def verify_token(tok: str) -> bool:\n"
        '    """Updated docstring."""\n'
        "    # harmless comment\n"
        "    return   bool(tok)\n",
        encoding="utf-8",
    )
    rep_cos = check_docs(repo)
    assert rep_cos.exit_code == 0 and rep_cos.counts["fresh"] == 2

    # Semantic edit to verify_token -> verify_token is STALE, direct caller handle_request is CHECK
    auth.write_text(
        "def verify_token(tok: str) -> bool:\n"
        "    return len(tok) > 5\n",
        encoding="utf-8",
    )
    rep_sem = check_docs(repo)
    assert rep_sem.exit_code == 1
    by_tid = {f.target_id: f for f in rep_sem.findings}
    assert by_tid["sym:src/auth.py:verify_token"].status == "stale"
    assert by_tid["sym:src/api.py:handle_request"].status == "check"
    assert "sym:src/auth.py:verify_token" in by_tid["sym:src/api.py:handle_request"].changed_callees

    # Strict mode promotes check to ::error in GitHub format
    gh_out = format_report(rep_sem, fmt="github", strict=True)
    assert "::error file=CLAUDE.md,line=2::" in gh_out
    assert check_docs(repo, strict=True).exit_code == 1

    # Move verify_token to src/tokens.py -> deleted_target with moved_to suggestion
    (repo / "src" / "tokens.py").write_text(auth.read_text(encoding="utf-8"), encoding="utf-8")
    auth.unlink()
    rep_mv = check_docs(repo)
    by_tid_mv = {f.target_id: f for f in rep_mv.findings}
    assert by_tid_mv["sym:src/auth.py:verify_token"].status == "deleted_target"
    assert by_tid_mv["sym:src/auth.py:verify_token"].moved_to == "sym:src/tokens.py:verify_token"


def test_docs_guard_base_ref_mode_and_doc_suggest_and_glob(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "lib.py").write_text("def compute(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    (repo / "app.py").write_text("from lib import compute\n\ndef main() -> int:\n    return compute(2)\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text(
        "<!-- agent-buddy: sym:app.py:main -->\n"
        "`main` delegates to `compute`.\n",
        encoding="utf-8",
    )
    (repo / "docs" / "overview.md").write_text(
        "<!-- agent-buddy: file:*.py -->\nAll Python files.\n",
        encoding="utf-8",
    )
    _init_git_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=repo, check=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=repo, check=True)

    # doc_suggest finds unanchored `compute` in AGENTS.md
    suggs = doc_suggest(repo)
    assert any(s["identifier"] == "compute" and s["target_id"] == "sym:lib.py:compute" for s in suggs)

    # Modify lib.py without lockfile, check against --base main -> app.py:main gets CHECK
    (repo / "lib.py").write_text("def compute(x: int) -> int:\n    return x * 10\n", encoding="utf-8")
    rep = check_docs(repo, base_ref="main")
    by_tid = {f.target_id: f for f in rep.findings}
    assert by_tid["sym:app.py:main"].status == "check"
    assert by_tid["file:*.py"].status == "stale"

    # Strict fails on CHECK, JSON serializes cleanly
    rep_strict = check_docs(repo, base_ref="main", strict=True)
    assert rep_strict.exit_code == 1
    parsed = json.loads(format_report(rep_strict, fmt="json"))
    assert parsed["counts"]["check"] == 1


def test_cli_doc_commands_and_mcp_check_docs_integration(tmp_path: Path) -> None:
    import asyncio
    from agent_buddy.cli import main as cli_main
    from agent_buddy.mcp_server import create_mcp_server

    repo = tmp_path / "repo"
    repo.mkdir()
    mod = repo / "calc.py"
    mod.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (repo / "CLAUDE.md").write_text(
        "<!-- agent-buddy: sym:calc.py:add -->\n"
        "`add` returns the sum of two ints.\n",
        encoding="utf-8",
    )
    _init_git_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    assert cli_main(["doc-sync", str(repo)]) == 0
    assert cli_main(["check-docs", str(repo), "--format", "github"]) == 0
    assert cli_main(["doc-suggest", str(repo)]) == 0
    assert cli_main(["install-hook", str(repo)]) == 0
    assert (repo / ".git" / "hooks" / "pre-push").is_file()

    # Edit calc.py -> check-docs exits 1, MCP check_docs & context() surface warning
    mod.write_text("def add(a: int, b: int) -> int:\n    return a + b + 1\n", encoding="utf-8")
    assert cli_main(["check-docs", str(repo)]) == 1

    mcp = create_mcp_server(repo)
    tool_names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert "check_docs" in tool_names
    res_check = asyncio.run(mcp.call_tool("check_docs", {}))
    assert "stale" in str(res_check)
    res_ctx = asyncio.run(mcp.call_tool("context", {"task": "add"}))
    assert "doc_warnings" in str(res_ctx)

    # install-hook refuses to overwrite foreign hook without --force
    hook_path = repo / ".git" / "hooks" / "pre-push"
    hook_path.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")
    assert cli_main(["install-hook", str(repo)]) == 2
    assert cli_main(["install-hook", str(repo), "--force"]) == 0
    assert "# agent-buddy-hook" in hook_path.read_text(encoding="utf-8")


def test_callee_hashes_in_lockfile_and_fenced_doc_suggest(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "lib.py").write_text("def unanchored_callee():\n    return 1\n", encoding="utf-8")
    (repo / "app.py").write_text("from lib import unanchored_callee\n\ndef entry():\n    return unanchored_callee()\n", encoding="utf-8")
    (repo / "CLAUDE.md").write_text(
        "<!-- agent-buddy: sym:app.py:entry -->\n"
        "`entry` calls `unanchored_callee`.\n"
        "```python\n"
        "`unanchored_callee`\n"
        "```\n",
        encoding="utf-8",
    )
    _init_git_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    # doc_suggest ignores fenced block and suggests unanchored_callee only once (from line 2)
    suggs = doc_suggest(repo)
    assert [s["line"] for s in suggs if s["identifier"] == "unanchored_callee"] == [2]

    doc_sync(repo)
    # Lockfile records callee_hashes for sym:app.py:entry
    lock_data = json.loads((repo / ".agent-buddy-lock.json").read_text(encoding="utf-8"))
    assert "sym:lib.py:unanchored_callee" in lock_data["anchors"]["CLAUDE.md::sym:app.py:entry"]["callee_hashes"]

    # Edit unanchored callee -> lockfile-only check_docs catches CHECK even without --base!
    (repo / "lib.py").write_text("def unanchored_callee():\n    return 99\n", encoding="utf-8")
    rep = check_docs(repo)
    assert rep.counts["check"] == 1
    assert rep.findings[0].changed_callees == ("sym:lib.py:unanchored_callee",)

    # doc-sync clears the check warning
    doc_sync(repo)
    assert check_docs(repo).counts["fresh"] == 1


def test_class_anchor_callee_hashes_inline_triple_backticks_and_small_repo_mcp(tmp_path: Path) -> None:
    import asyncio
    from agent_buddy.cli import main as cli_main
    from agent_buddy.mcp_server import create_mcp_server

    repo = tmp_path / "repo"
    repo.mkdir()
    lib = repo / "lib.py"
    lib.write_text("def ext_helper():\n    return 1\n", encoding="utf-8")
    svc = repo / "svc.py"
    svc.write_text(
        "from lib import ext_helper\n\n"
        "class Service:\n"
        "    def _internal(self):\n        return 2\n"
        "    def run(self):\n        return self._internal() + ext_helper()\n",
        encoding="utf-8",
    )
    (repo / "AGENTS.md").write_text(
        "```inline_triple_backtick``` example at start of line\n"
        "<!-- agent-buddy: sym:svc.py:Service -->\n"
        "`Service` coordinates `ext_helper`.\n",
        encoding="utf-8",
    )
    _init_git_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    doc_sync(repo)
    lock_data = json.loads((repo / ".agent-buddy-lock.json").read_text(encoding="utf-8"))
    ch = lock_data["anchors"]["AGENTS.md::sym:svc.py:Service"]["callee_hashes"]
    assert "sym:lib.py:ext_helper" in ch
    assert "sym:svc.py:Service._internal" not in ch

    # Edit lib.py -> Service anchor gets CHECK; also test MCP context() on <200-file repo
    mcp = create_mcp_server(repo)
    lib.write_text("def ext_helper():\n    return 42\n", encoding="utf-8")
    res_ctx = asyncio.run(mcp.call_tool("context", {"task": "Service", "auto_reindex": True}))
    assert "doc_warnings" in str(res_ctx) and "check" in str(res_ctx)

    # install-hook on missing directory returns 2 cleanly
    assert cli_main(["install-hook", str(tmp_path / "missing_dir")]) == 2


def test_signature_mode_doc_suggest_apply_doc_fix_and_implicit_mode(tmp_path: Path) -> None:
    from agent_buddy.cli import main as cli_main
    from agent_buddy.docs_guard import doc_fix

    repo = tmp_path / "repo"
    repo.mkdir()
    auth = repo / "auth.py"
    auth.write_text("def verify_token(tok: str) -> bool:\n    return bool(tok)\n", encoding="utf-8")
    claude = repo / "CLAUDE.md"
    claude.write_text("# Docs\n- `verify_token` checks auth.\n", encoding="utf-8")
    _init_git_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    # 1. Implicit mode: zero HTML comments needed
    assert cli_main(["doc-sync", str(repo), "--implicit"]) == 0
    assert cli_main(["check-docs", str(repo), "--implicit"]) == 0
    auth.write_text("def verify_token(tok: str) -> bool:\n    return len(tok) > 3\n", encoding="utf-8")
    assert cli_main(["check-docs", str(repo), "--implicit"]) == 1

    # 2. doc-suggest --dry-run and --apply
    dry = doc_suggest(repo, dry_run=True)
    assert isinstance(dry, dict) and dry["applied"] is False and "<!-- agent-buddy: sym:auth.py:verify_token -->" in dry["diff"]
    assert "<!-- agent-buddy:" not in claude.read_text(encoding="utf-8")
    assert cli_main(["doc-suggest", str(repo), "--apply"]) == 0
    assert "<!-- agent-buddy: sym:auth.py:verify_token -->" in claude.read_text(encoding="utf-8")

    # 3. ?mode=signature ignores body edits, catches signature edits
    claude.write_text(
        "# Docs\n<!-- agent-buddy: sym:auth.py:verify_token?mode=signature -->\n- `verify_token` checks auth.\n",
        encoding="utf-8",
    )
    doc_sync(repo)
    auth.write_text("def verify_token(tok: str) -> bool:\n    return len(tok) > 99\n", encoding="utf-8")
    assert check_docs(repo).counts["fresh"] == 1
    auth.write_text("def verify_token(tok: str, strict: bool = True) -> bool:\n    return len(tok) > 99\n", encoding="utf-8")
    assert check_docs(repo).counts["stale"] == 1
    doc_sync(repo)

    # 4. doc-fix rewrites moved symbol anchor (preserving ?mode=signature) and re-syncs
    (repo / "tokens.py").write_text(auth.read_text(encoding="utf-8"), encoding="utf-8")
    auth.unlink()
    assert check_docs(repo).counts["deleted_target"] == 1
    fix_res = doc_fix(repo)
    assert fix_res["fixed_anchors"] == 1
    assert "sym:tokens.py:verify_token?mode=signature" in claude.read_text(encoding="utf-8")
    assert check_docs(repo).counts["fresh"] == 1


def test_rust_java_cpp_plugins_and_doc_coverage(tmp_path: Path) -> None:
    from agent_buddy.cli import main as cli_main
    from agent_buddy.docs_guard import doc_coverage
    from agent_buddy.indexer import CodeIndexer

    repo = tmp_path / "polyglot"
    repo.mkdir()
    (repo / "lib.rs").write_text(
        "use crate::util::helper;\n"
        "pub struct Engine { pub ready: bool }\n"
        "impl Engine {\n"
        "    pub fn run(&self) { helper(); }\n"
        "}\n"
        "#[test]\n"
        "fn test_engine() { helper(); }\n",
        encoding="utf-8",
    )
    (repo / "util.rs").write_text("pub fn helper() {}\n", encoding="utf-8")
    (repo / "App.java").write_text(
        "import pkg.Base;\n"
        "public class App extends Base {\n"
        "    public void start() { work(); }\n"
        "    public void work() {}\n"
        "    @Test\n"
        "    public void testStart() { start(); }\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "core.hpp").write_text(
        "struct Config { int port; };\n"
        "int compute(int x);\n",
        encoding="utf-8",
    )
    (repo / "core.cpp").write_text(
        '#include "core.hpp"\n'
        "int compute(int x) { return x + 1; }\n"
        "int main() { return compute(1); }\n",
        encoding="utf-8",
    )

    db = tmp_path / "graph.sqlite"
    res = CodeIndexer().index(repo, db, full=True)
    assert res.parsed_files == 5

    from agent_buddy.plugins.cpp_plugin import CppPlugin
    from agent_buddy.plugins.java_plugin import JavaPlugin
    from agent_buddy.plugins.rust_plugin import RustPlugin

    rs_a = RustPlugin().parse_file("lib.rs", b"pub fn f() -> i32 { 1 }\n")
    rs_b = RustPlugin().parse_file("lib.rs", b"// comment\npub fn f() -> i32 {\n  1\n}\n")
    assert rs_a.symbols[0].content_hash == rs_b.symbols[0].content_hash

    jv_a = JavaPlugin().parse_file("A.java", b"import com.example.static_utils.Foo;\nclass A { void f() {} }\n")
    assert jv_a.imports[0].module_spec == "com.example.static_utils.Foo"
    jv_b = JavaPlugin().parse_file("A.java", b"/* doc */\nclass A {\n  void f() {}\n}\n")
    assert jv_a.symbols[0].content_hash == jv_b.symbols[0].content_hash

    cp_a = CppPlugin().parse_file("a.cpp", b"int f() { return 1; }\n")
    cp_b = CppPlugin().parse_file("a.cpp", b"// note\nint f() {\n  return 1;\n}\n")
    assert cp_a.symbols[0].content_hash == cp_b.symbols[0].content_hash

    # Anchor App class in AGENTS.md so its descendants count as covered
    (repo / "AGENTS.md").write_text(
        "<!-- agent-buddy: sym:App.java:App -->\nApp class.\n",
        encoding="utf-8",
    )
    cov = doc_coverage(repo, db, top=5)
    assert cov["total_symbols"] > 0
    assert cov["covered_symbols"] >= 1
    blind_names = [b["qualified_name"] for b in cov["blind_spots"]]
    assert "helper" in blind_names
    assert "App" not in blind_names
    assert "App.start" not in blind_names
    assert cli_main(["doc-coverage", str(repo), "--db", str(db), "--format", "json"]) == 0


def test_rust_stacked_test_attr_and_doc_fix_prefix_boundary(tmp_path: Path) -> None:
    from agent_buddy.docs_guard import doc_fix
    from agent_buddy.plugins.rust_plugin import RustPlugin

    rs = RustPlugin().parse_file(
        "lib.rs",
        b"#[test]\n#[should_panic]\n#[ignore]\nfn panics() { }\n",
    )
    assert len(rs.tests) == 1
    assert rs.tests[0].name == "panics"

    repo = tmp_path / "prefix_fix"
    repo.mkdir()
    old_py = repo / "old.py"
    old_py.write_text(
        "def foo_bar():\n    return 1\n\ndef foo():\n    return 2\n",
        encoding="utf-8",
    )
    agents = repo / "AGENTS.md"
    agents.write_text(
        "<!-- agent-buddy: sym:old.py:foo_bar, sym:old.py:foo -->\nHelpers.\n",
        encoding="utf-8",
    )
    doc_sync(repo)

    # Move only `foo` to `new.py` while keeping `foo_bar` in `old.py`
    old_py.write_text("def foo_bar():\n    return 1\n", encoding="utf-8")
    (repo / "new.py").write_text("def foo():\n    return 2\n", encoding="utf-8")

    fix_res = doc_fix(repo)
    assert fix_res["fixed_anchors"] == 1
    updated = agents.read_text(encoding="utf-8")
    assert "sym:old.py:foo_bar, sym:new.py:foo -->" in updated
    assert check_docs(repo).counts["fresh"] == 2
