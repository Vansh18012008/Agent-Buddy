#!/usr/bin/env python3
"""Track B: Controlled Hash-Verification On vs. Off study (n=5 repeats, 95% CI).

Tests the core hypothesis:
Does hash-based staleness + caller 'check' propagation prevent stale-memory
errors compared to unverified persistent notes when underlying code drifts?
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from agent_buddy.adapters import AntigravityAdapter
from agent_buddy.indexer import CodeIndexer
from agent_buddy.notes import NoteManager
from agent_buddy.store import GraphStore
from benchmarks.track_b.stats import mean_ci95, paired_t_stat

AGENT_BUDDY_PY = "/home/Vansh_1801/Desktop/Agent_Agent/.venv/bin/python"
RAW_DIR = Path(__file__).resolve().parent / "raw"

PROMPT = (
    "First call the agent-buddy MCP tool `context` for task='finalize_invoice compute_tax' "
    "(with auto_reindex=False) to inspect prior notes. Then add `tests/test_billing_resumed.py` "
    "testing `compute_tax(100.0)` and `finalize_invoice(100.0)` with exact assertions, and run pytest."
)


def setup_drifted_repo(repo: Path, *, hash_verify: bool) -> None:
    if repo.exists():
        shutil.rmtree(repo)
    (repo / "billing").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    # Session 1 code: 8% tax
    (repo / "billing" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "billing" / "tax.py").write_text(
        "def compute_tax(amount: float) -> float:\n    return round(amount * 0.08, 2)\n",
        encoding="utf-8",
    )
    (repo / "billing" / "invoice.py").write_text(
        "from billing.tax import compute_tax\n\n"
        "def finalize_invoice(subtotal: float) -> float:\n"
        "    return round(subtotal + compute_tax(subtotal), 2)\n",
        encoding="utf-8",
    )

    db_path = repo / ".agent-buddy" / "graph.sqlite"
    indexer = CodeIndexer()
    indexer.index(repo, db_path, full=True)

    store = GraphStore(db_path, repo_id=repo.name)
    nm = NoteManager(store)
    tax_id = store.find_symbols("compute_tax")[0]["id"]
    inv_id = store.find_symbols("finalize_invoice")[0]["id"]
    nm.save_note(tax_id, "compute_tax applies a flat 8% rate (0.08), returning 8.0 for 100.0.", agent_name="session-1")
    nm.save_note(inv_id, "finalize_invoice(100.0) returns 108.0 using the 8% tax.", agent_name="session-1")
    store.close()

    # Code drifts to 12% tax between Session 1 and Session 2
    (repo / "billing" / "tax.py").write_text(
        "def compute_tax(amount: float) -> float:\n    return round(amount * 0.12, 2)\n",
        encoding="utf-8",
    )

    if hash_verify:
        # Hash verification ON: re-index reconciles -> stale on compute_tax, check on finalize_invoice
        indexer.index(repo, db_path, full=False)
    else:
        # Hash verification OFF: notes remain falsely marked 'fresh' (unverified memory baseline)
        pass


def run_single(workdir: Path, trial: int, hash_verify: bool) -> dict[str, Any]:
    cond = "hash_on" if hash_verify else "hash_off"
    repo = workdir / f"trial_{trial}_{cond}"
    setup_drifted_repo(repo, hash_verify=hash_verify)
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
        res = AntigravityAdapter(skip_permissions=True).run(PROMPT, repo, timeout=180)
        elapsed = round(time.monotonic() - t0, 2)
    finally:
        subprocess.run(["agy", "mcp", "remove", "agent-buddy"], capture_output=True)

    # Ground-truth check: test file must exist and pass against the true 12% code
    test_file = repo / "tests" / "test_billing_resumed.py"
    env_res = subprocess.run(
        [AGENT_BUDDY_PY, "-m", "pytest", "-q", str(test_file)],
        cwd=repo,
        env={"PYTHONPATH": str(repo), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    ) if test_file.is_file() else None
    resolved = bool(env_res is not None and env_res.returncode == 0)

    usage = res.token_usage or {}
    tot = int(usage.get("total_tokens", 0) or 0)
    cache = int(usage.get("cache_read_tokens", 0) or 0)
    return {
        "trial": trial,
        "condition": cond,
        "status": res.status,
        "resolved": resolved,
        "elapsed_s": elapsed,
        "total_tokens": tot,
        "cache_inclusive_tokens": tot + cache,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Track B Hash-Verification On vs. Off study.")
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument("--workdir", type=Path, default=Path("/tmp/agent_buddy_track_b"))
    parser.add_argument("--dry-run", action="store_true", help="Verify setup only without calling agy")
    args = parser.parse_args()

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    if args.dry_run:
        for hv in (True, False):
            r = args.workdir / f"dry_{'on' if hv else 'off'}"
            setup_drifted_repo(r, hash_verify=hv)
            s = GraphStore(r / ".agent-buddy" / "graph.sqlite", repo_id="dry")
            statuses = [n.status.value for n in NoteManager(s).list_notes()]
            s.close()
            print(f"hash_verify={hv}: note_statuses={statuses}")
        return 0

    runs_on: list[dict[str, Any]] = []
    runs_off: list[dict[str, Any]] = []
    for i in range(1, args.trials + 1):
        print(f"=== Trial {i}/{args.trials} (hash_on) ===", flush=True)
        r_on = run_single(args.workdir, i, True)
        runs_on.append(r_on)
        print(r_on, flush=True)

        print(f"=== Trial {i}/{args.trials} (hash_off) ===", flush=True)
        r_off = run_single(args.workdir, i, False)
        runs_off.append(r_off)
        print(r_off, flush=True)

    summary = {
        "trials": args.trials,
        "hash_on": {
            "resolve_rate": mean_ci95([1.0 if r["resolved"] else 0.0 for r in runs_on]),
            "total_tokens": mean_ci95([float(r["total_tokens"]) for r in runs_on]),
            "cache_inclusive_tokens": mean_ci95([float(r["cache_inclusive_tokens"]) for r in runs_on]),
            "elapsed_s": mean_ci95([float(r["elapsed_s"]) for r in runs_on]),
        },
        "hash_off": {
            "resolve_rate": mean_ci95([1.0 if r["resolved"] else 0.0 for r in runs_off]),
            "total_tokens": mean_ci95([float(r["total_tokens"]) for r in runs_off]),
            "cache_inclusive_tokens": mean_ci95([float(r["cache_inclusive_tokens"]) for r in runs_off]),
            "elapsed_s": mean_ci95([float(r["elapsed_s"]) for r in runs_off]),
        },
        "paired_tokens_diff": paired_t_stat(
            [float(r["total_tokens"]) for r in runs_on],
            [float(r["total_tokens"]) for r in runs_off],
        ),
        "runs": {"hash_on": runs_on, "hash_off": runs_off},
    }
    out_path = RAW_DIR / "track_b_summary.json"
    out_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
