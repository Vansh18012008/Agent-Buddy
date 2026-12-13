#!/usr/bin/env python3
"""Store blind hand-labels for the 53 cluster-balanced Flask check events and compute cluster-bootstrap precision."""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from pathlib import Path

BALANCED_PATH = Path(__file__).resolve().parent / "flask_check_balanced.json"
OUT_PATH = Path(__file__).resolve().parent / "flask_check_balanced_labelled.json"

# Explicit blind hand-labels (0..52) from inspecting callee diffs + caller code:
#   TP: genuine call edge + behavioral/signature/runtime change in callee
#   FP_non_behavioral: genuine call edge, but only typing annotation / formatting / syntax-cleanup
#   FP_false_edge: caller does not actually call the flagged callee
HAND_LABELS: dict[int, tuple[str, str]] = {
    0: ("TP", "RequestContext.__init__ calls create_url_adapter; SERVER_NAME host/subdomain logic changed"),
    1: ("TP", "Flask.url_for calls create_url_adapter; SERVER_NAME host/subdomain logic changed"),
    2: ("TP", "AppContext.__init__ calls create_url_adapter; SERVER_NAME host/subdomain logic changed"),
    3: ("FP_non_behavioral", "stream_with_context overload/typing annotation change only"),
    4: ("FP_false_edge", "Flask.open_instance_resource calls builtin open(), not FlaskClient.open"),
    5: ("FP_false_edge", "Flask.open_resource calls builtin open(), not FlaskClient.open"),
    6: ("TP", "Flask.__call__ calls wsgi_app; error-ignoring runtime check changed"),
    7: ("FP_non_behavioral", "stream_with_context return type annotation change only"),
    8: ("FP_non_behavioral", "Config.__init__ -> App.__init__ only added `-> None` annotation"),
    9: ("FP_non_behavioral", "stream_with_context return type annotation change only"),
    10: ("TP", "render_template switched from current_app to app_ctx"),
    11: ("TP", "render_template switched from current_app to app_ctx"),
    12: ("TP", "render_template switched from current_app to app_ctx"),
    13: ("TP", "_CollectErrors dropped sys.version_info < 3.11 branch"),
    14: ("TP", "_CollectErrors dropped sys.version_info < 3.11 branch"),
    15: ("TP", "_CollectErrors dropped sys.version_info < 3.11 branch"),
    16: ("FP_false_edge", "Blueprint.__init__ calls super().__init__, not ScriptInfo.__init__"),
    17: ("TP", "FlaskCliRunner.__init__ -> ScriptInfo.__init__ added load_dotenv_defaults"),
    18: ("TP", "FlaskCliRunner.invoke -> ScriptInfo added load_dotenv_defaults"),
    19: ("TP", "Flask.process_response switched ctx._session to ctx._get_session()"),
    20: ("TP", "Flask.create_url_adapter added TRUSTED_HOSTS check"),
    21: ("TP", "Flask.create_url_adapter added TRUSTED_HOSTS check"),
    22: ("TP", "Flask.create_url_adapter added TRUSTED_HOSTS check"),
    23: ("TP", "create_app calls from_prefixed_env; removeprefix refactor"),
    24: ("TP", "App.auto_find_instance_path calls find_package; switched to PurePath.is_relative_to"),
    25: ("TP", "get_signing_serializer added SECRET_KEY_FALLBACKS"),
    26: ("TP", "get_signing_serializer added SECRET_KEY_FALLBACKS"),
    27: ("TP", "AppContext added _get_session"),
    28: ("TP", "AppContext.push updated for context/session"),
    29: ("TP", "AppContext.push updated for context/session"),
    30: ("TP", "FlaskGroup._load_plugin_commands dropped importlib_metadata fallback"),
    31: ("TP", "FlaskGroup._load_plugin_commands dropped importlib_metadata fallback"),
    32: ("TP", "TestRoutes.invoke -> FlaskGroup"),
    33: ("TP", "abort switched to ctx.app.aborter"),
    34: ("TP", "Flask.wsgi_app context merge changes"),
    35: ("TP", "AppContext context merge changes"),
    36: ("FP_non_behavioral", "EnvironBuilder assert parenthesization/formatting only"),
    37: ("FP_non_behavioral", "EnvironBuilder assert parenthesization/formatting only"),
    38: ("FP_non_behavioral", "Flask.__init__ assert parenthesization/formatting only"),
    39: ("TP", "AppContext.pop switched to _CollectErrors"),
    40: ("TP", "AppContext switched to _CollectErrors"),
    41: ("TP", "caller calls flask.session.get(); SecureCookieSession.get was removed"),
    42: ("TP", "Flask.process_response switched ctx.session to ctx._session"),
    43: ("TP", "caller calls flask.session.get(); SecureCookieSession.get was removed"),
    44: ("TP", "get_signing_serializer fixed key ordering for itsdangerous"),
    45: ("TP", "SecureCookieSessionInterface fixed key ordering"),
    46: ("TP", "get_signing_serializer fixed key ordering for itsdangerous"),
    47: ("TP", "EnvironBuilder changed query-string construction to f-string"),
    48: ("FP_non_behavioral", "ScriptInfo only changed local variable type annotation"),
    49: ("FP_non_behavioral", "ScriptInfo.load_app only changed local variable type annotation"),
    50: ("TP", "Response removed autocorrect_location_header = False"),
    51: ("TP", "Response removed autocorrect_location_header = False"),
    52: ("TP", "Response removed autocorrect_location_header = False"),
}


def main() -> None:
    balanced = json.loads(BALANCED_PATH.read_text(encoding="utf-8"))
    assert len(balanced) == len(HAND_LABELS), f"Expected {len(balanced)} labels, got {len(HAND_LABELS)}"

    counts: Counter[str] = Counter()
    by_commit: dict[str, list[int]] = defaultdict(list)
    items = []
    for idx, ev in enumerate(balanced):
        lbl, reason = HAND_LABELS[idx]
        counts[lbl] += 1
        is_tp = 1 if lbl == "TP" else 0
        by_commit[ev["commit"]].append(is_tp)
        items.append(
            {
                "index": idx,
                "commit": ev["commit"],
                "caller_name": ev["caller_name"],
                "changed_callees": [c["callee_name"] for c in ev["changed_callees"]],
                "label": lbl,
                "reason": reason,
            }
        )

    per_commit_prec = {c: sum(vs) / len(vs) for c, vs in by_commit.items()}
    macro_precision = sum(per_commit_prec.values()) / len(per_commit_prec)
    pooled_precision = counts["TP"] / len(balanced)

    # 10,000-resample cluster bootstrap over commit clusters
    rng = random.Random(42)
    commits = list(by_commit.keys())
    boot_macro: list[float] = []
    boot_pooled: list[float] = []
    for _ in range(10000):
        drawn = [rng.choice(commits) for _ in commits]
        boot_macro.append(sum(per_commit_prec[c] for c in drawn) / len(drawn))
        tp_sum = sum(sum(by_commit[c]) for c in drawn)
        n_sum = sum(len(by_commit[c]) for c in drawn)
        boot_pooled.append(tp_sum / n_sum)
    boot_macro.sort()
    boot_pooled.sort()

    summary = {
        "commits_with_check": len(commits),
        "balanced_sample_size": len(balanced),
        "true_positives": counts["TP"],
        "fp_non_behavioral": counts["FP_non_behavioral"],
        "fp_false_edge": counts["FP_false_edge"],
        "pooled_precision": round(pooled_precision, 4),
        "pooled_95ci": [round(boot_pooled[250], 4), round(boot_pooled[9750], 4)],
        "per_commit_macro_precision": round(macro_precision, 4),
        "per_commit_95ci": [round(boot_macro[250], 4), round(boot_macro[9750], 4)],
        "items": items,
    }
    OUT_PATH.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "items"}, indent=2))


if __name__ == "__main__":
    main()
