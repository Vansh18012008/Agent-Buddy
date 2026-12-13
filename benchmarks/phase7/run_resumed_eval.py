#!/usr/bin/env python3
"""Phase 7: Cross-session resumed-memory evaluation harness.

Simulates Session 1 -> code drift -> Session 2 on a multi-file repository:
- Session 1: indexes repo and records notes + decisions on key symbols.
- Code drift: edits a core helper so its note becomes `stale` and a caller's
  note becomes `check`, while unrelated notes remain `fresh`.
- Session 2: runs a resumed coding task under `plain` vs `agent_buddy` MCP.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from agent_buddy.adapters import AntigravityAdapter
from agent_buddy.indexer import CodeIndexer
from agent_buddy.notes import NoteManager
from agent_buddy.store import GraphStore

AGENT_BUDDY_PY = "/home/Vansh_1801/Desktop/Agent_Agent/.venv/bin/python"


def setup_resumed_repo(repo: Path, *, with_agent_buddy: bool) -> dict[str, Any]:
    """Create a realistic multi-module Python repo with Session 1 notes and drift."""
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "tests").mkdir(parents=True, exist_ok=True)

    (repo / "src" / "tax.py").write_text(
        "def compute_tax(amount: float, rate: float = 0.08) -> float:\n"
        "    return round(amount * rate, 2)\n",
        encoding="utf-8",
    )
    (repo / "src" / "discounts.py").write_text(
        "def apply_coupon(amount: float, code: str | None) -> float:\n"
        "    if code == 'SAVE10':\n"
        "        return round(amount * 0.9, 2)\n"
        "    return amount\n",
        encoding="utf-8",
    )
    (repo / "src" / "invoice.py").write_text(
        "from src.discounts import apply_coupon\n"
        "from src.tax import compute_tax\n\n"
        "def finalize_invoice(subtotal: float, coupon: str | None = None) -> float:\n"
        "    discounted = apply_coupon(subtotal, coupon)\n"
        "    return round(discounted + compute_tax(discounted), 2)\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_invoice.py").write_text(
        "from src.invoice import finalize_invoice\n\n"
        "def test_finalize_invoice_no_coupon():\n"
        "    assert finalize_invoice(100.0) == 108.0\n",
        encoding="utf-8",
    )

    db_path = repo / ".agent-buddy" / "graph.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db_path, full=True)

    store = GraphStore(db_path, repo_id=repo.name)
    nm = NoteManager(store)
    tax_id = store.find_symbols("compute_tax")[0]["id"]
    disc_id = store.find_symbols("apply_coupon")[0]["id"]
    inv_id = store.find_symbols("finalize_invoice")[0]["id"]

    n_tax = nm.save_note(tax_id, "Uses default 8% tax rate and rounds to 2 decimals.", agent_name="session-1")
    n_disc = nm.save_note(disc_id, "Supports SAVE10 (10% off).", agent_name="session-1")
    n_inv = nm.save_note(inv_id, "Applies coupon before tax.", agent_name="session-1")
    nm.save_decision(inv_id, "Tax after discount", "Tax applies to discounted subtotal.", agent_name="session-1")
    store.close()

    # Controlled drift between Session 1 and Session 2:
    # compute_tax changes default rate to 0.10 -> n_tax becomes STALE, n_inv becomes CHECK, n_disc stays FRESH
    (repo / "src" / "tax.py").write_text(
        "def compute_tax(amount: float, rate: float = 0.10) -> float:\n"
        "    return round(amount * rate, 2)\n",
        encoding="utf-8",
    )
    indexer.index(repo, db_path, full=False)

    store = GraphStore(db_path, repo_id=repo.name)
    statuses = {n.id: n.status.value for n in NoteManager(store).list_notes()}
    store.close()

    if not with_agent_buddy:
        # Remove .agent-buddy for plain baseline so plain agent cannot read the DB
        import shutil
        shutil.rmtree(repo / ".agent-buddy", ignore_errors=True)

    return {
        "n_tax_status": statuses.get(n_tax.id),
        "n_disc_status": statuses.get(n_disc.id),
        "n_inv_status": statuses.get(n_inv.id),
    }


def run_resumed_pair(base_dir: Path, *, dry_run: bool = False) -> dict[str, Any]:
    task_prompt = (
        "In tests/test_invoice.py, add a regression test for finalize_invoice(100.0, 'SAVE10') "
        "reflecting the current tax and discount behavior, and run pytest."
    )
    results: dict[str, Any] = {}
    for cond in ("plain", "agent_buddy"):
        repo = base_dir / f"resumed_{cond}"
        if repo.exists():
            import shutil
            shutil.rmtree(repo)
        drift_info = setup_resumed_repo(repo, with_agent_buddy=(cond == "agent_buddy"))
        if dry_run:
            results[cond] = {"drift_info": drift_info, "dry_run": True}
            continue

        if cond == "agent_buddy":
            db_path = repo / ".agent-buddy" / "graph.sqlite"
            subprocess.run(["agy", "mcp", "remove", "agent-buddy"], capture_output=True)
            subprocess.run(
                [
                    "agy", "mcp", "add", "agent-buddy",
                    AGENT_BUDDY_PY, "-m", "agent_buddy.cli", "serve", str(repo), "--db", str(db_path),
                ],
                check=True,
                capture_output=True,
            )
        try:
            t0 = time.monotonic()
            res = AntigravityAdapter(skip_permissions=True).run(task_prompt, repo, timeout=180)
            elapsed = round(time.monotonic() - t0, 2)
        finally:
            if cond == "agent_buddy":
                subprocess.run(["agy", "mcp", "remove", "agent-buddy"], capture_output=True)

        test_res = subprocess.run(
            [AGENT_BUDDY_PY, "-m", "pytest", "-q"],
            cwd=repo,
            capture_output=True,
            text=True,
        )
        results[cond] = {
            "drift_info": drift_info,
            "status": res.status,
            "elapsed_s": elapsed,
            "token_usage": res.token_usage,
            "test_rc": test_res.returncode,
        }
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 7 resumed-memory evaluation.")
    parser.add_argument("--workdir", type=Path, default=Path("/tmp/agent_buddy_phase7"))
    parser.add_argument("--dry-run", action="store_true", help="Verify setup and drift states without calling agy")
    args = parser.parse_args()
    out = run_resumed_pair(args.workdir, dry_run=args.dry_run)
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
