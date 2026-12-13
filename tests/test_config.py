"""Tests for Phase 6 configuration loading and overrides."""

from pathlib import Path

from agent_buddy.config import load_config


def test_load_config_defaults_and_toml_override(tmp_path: Path) -> None:
    cfg_default = load_config(tmp_path)
    assert cfg_default.db_path == ".agent-buddy/graph.sqlite"
    assert cfg_default.context_budget == 4000
    assert cfg_default.max_workers == 1
    assert cfg_default.exclude_dirs == ()

    (tmp_path / ".agent-buddy.toml").write_text(
        'exclude_dirs = ["custom_gen", "tmp_out"]\n'
        'db_path = ".cache/buddy.sqlite"\n'
        "context_budget = 2500\n"
        "max_workers = 2\n",
        encoding="utf-8",
    )
    cfg = load_config(tmp_path)
    assert cfg.exclude_dirs == ("custom_gen", "tmp_out")
    assert cfg.db_path == ".cache/buddy.sqlite"
    assert cfg.context_budget == 2500
    assert cfg.max_workers == 2
    assert cfg.resolve_db_path(tmp_path) == (tmp_path / ".cache/buddy.sqlite").resolve()
