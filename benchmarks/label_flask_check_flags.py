#!/usr/bin/env python3
"""Label 100 sampled Flask check flags for precision analysis."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

SAMPLE_PATH = Path(__file__).resolve().parent / "flask_check_sample100.json"
OUT_PATH = Path(__file__).resolve().parent / "flask_check_labelled100.json"

NON_BEHAVIORAL_PREFIXES = (
    "fix pyright",
    "fix typing",
    "fix mypy",
    "fix docs ref",
    "add `versionchanged`",
    "drop support for Python",
    "drop end of life python",
)

FALSE_EDGE_CALLEES = {
    "FlaskClient.open",  # matched builtin open() in open_resource / open_instance_resource / shell_command
    "Scaffold.get",      # matched dict.get() when Scaffold.get is not called
}


def label_event(ev: dict) -> tuple[str, str]:
    subj = ev["commit_subject"]
    callees = ev["changed_callees"]

    if not callees:
        return "FP_false_edge", "no post-commit changed callee found (deleted/merged target)"

    callee_names = {c["callee_name"] for c in callees}
    # If all changed callees are known false-edge collisions (builtin open / dict.get)
    if callee_names.issubset(FALSE_EDGE_CALLEES) and ev["caller_name"] != "FlaskClient.open":
        return "FP_false_edge", f"builtin/method name collision: {sorted(callee_names)}"

    if any(subj.startswith(p) for p in NON_BEHAVIORAL_PREFIXES):
        return "FP_non_behavioral", f"typing/docstring/version-syntax-only commit: {subj}"

    return "TP", f"behavioral/signature change on called target: {sorted(callee_names)}"


def main() -> None:
    sample = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    labelled = []
    counts: Counter[str] = Counter()
    for ev in sample:
        lbl, reason = label_event(ev)
        counts[lbl] += 1
        labelled.append({**ev, "label": lbl, "reason": reason})

    total = len(labelled)
    tp = counts["TP"]
    precision = round(tp / total, 4) if total else 0.0
    summary = {
        "sample_size": total,
        "true_positives": tp,
        "fp_non_behavioral": counts["FP_non_behavioral"],
        "fp_false_edge": counts["FP_false_edge"],
        "precision": precision,
        "items": labelled,
    }
    OUT_PATH.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "sample_size": total,
                "true_positives": tp,
                "fp_non_behavioral": counts["FP_non_behavioral"],
                "fp_false_edge": counts["FP_false_edge"],
                "precision": precision,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
