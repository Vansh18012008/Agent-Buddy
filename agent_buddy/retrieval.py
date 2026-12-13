"""Task-oriented context retrieval using seed matching and Personalized PageRank."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from agent_buddy.models import Confidence, NodeKind, NoteStatus
from agent_buddy.notes import NoteManager
from agent_buddy.store import GraphStore

_STOPWORDS = frozenset(
    {
        "a", "an", "the", "in", "on", "at", "to", "for", "of", "and", "or",
        "is", "are", "be", "with", "that", "this", "it", "from", "by", "as",
        "if", "only", "when", "add", "fix", "test", "update", "change", "check",
        "no", "not", "do", "so", "up", "my", "we", "us", "use", "using",
    }
)


def tokenize_query(text: str) -> list[str]:
    """Split task text on punctuation, snake_case, and camelCase."""
    raw_parts = re.findall(r"[A-Za-z0-9_]+", text)
    tokens: list[str] = []
    seen: set[str] = set()
    for part in raw_parts:
        camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", part)
        for sub in camel_split.replace("_", " ").split():
            low = sub.lower()
            if len(low) >= 2 and low not in _STOPWORDS and low not in seen:
                seen.add(low)
                tokens.append(low)
        low_full = part.lower()
        if len(low_full) >= 2 and low_full not in _STOPWORDS and low_full not in seen:
            seen.add(low_full)
            tokens.append(low_full)
    return tokens


def approx_tokens(text: str) -> int:
    """Rough token estimate (~4 chars per token)."""
    return max(1, math.ceil(len(text) / 4))


def personalized_pagerank(
    adj: dict[str, list[tuple[str, float]]],
    seeds: dict[str, float],
    *,
    damping: float = 0.85,
    iterations: int = 25,
) -> dict[str, float]:
    """Compute Personalized PageRank over a weighted graph."""
    if not seeds:
        return {}
    total_seed = sum(seeds.values())
    if total_seed <= 0:
        return {}
    personal = {nid: w / total_seed for nid, w in seeds.items()}
    all_nodes = set(adj.keys()) | set(personal.keys())
    for neighbors in adj.values():
        for dst, _ in neighbors:
            all_nodes.add(dst)

    scores: dict[str, float] = {nid: personal.get(nid, 0.0) for nid in all_nodes}
    out_weight: dict[str, float] = {
        nid: sum(w for _, w in adj.get(nid, ())) for nid in all_nodes
    }

    for _ in range(iterations):
        new_scores: dict[str, float] = {
            nid: (1.0 - damping) * personal.get(nid, 0.0) for nid in all_nodes
        }
        dangling_mass = sum(
            scores[nid] for nid in all_nodes if out_weight.get(nid, 0.0) == 0.0
        )
        if dangling_mass > 0:
            for nid, p in personal.items():
                new_scores[nid] += damping * dangling_mass * p

        for src, neighbors in adj.items():
            w_sum = out_weight.get(src, 0.0)
            if w_sum <= 0 or scores[src] == 0.0:
                continue
            share = damping * scores[src] / w_sum
            for dst, w in neighbors:
                new_scores[dst] += share * w
        scores = new_scores
    return scores


class ContextRetriever:
    """Retrieves budget-limited task context from GraphStore without requiring MCP."""

    def __init__(self, store: GraphStore, repo_root: Path) -> None:
        self.store = store
        self.repo_root = repo_root.resolve()
        self.notes = NoteManager(store)

    def should_bypass(self, min_files_for_graph: int = 200) -> tuple[bool, str]:
        """Return (True, reason) when repo is small and has no saved notes/decisions."""
        if min_files_for_graph <= 0:
            return False, ""
        files_count = self.store.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        if files_count >= min_files_for_graph:
            return False, ""
        notes_count = self.store.conn.execute(
            "SELECT COUNT(*) FROM notes WHERE status != 'superseded'"
        ).fetchone()[0]
        decs_count = self.store.conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
        if notes_count == 0 and decs_count == 0:
            return (
                True,
                f"Repository has {files_count} files (<{min_files_for_graph}) and 0 saved notes/decisions; "
                "use ordinary file search (grep/read_file) directly.",
            )
        return False, ""

    def get_context(self, task: str, budget: int = 4000) -> dict[str, Any]:
        budget = max(100, int(budget))
        tokens = tokenize_query(task)
        conn = self.store.conn

        fts_hits = set(self.store.search_fts(tokens, limit=50))
        candidate_ids: set[str] = set(fts_hits)

        all_notes = self.notes.list_notes(include_superseded=False)
        all_decisions = self.notes.list_decisions()
        notes_by_target: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for n in all_notes:
            nt_low = n.text.lower()
            if any(len(tok) >= 3 and tok in nt_low for tok in tokens):
                candidate_ids.add(n.target_id)
            notes_by_target[n.target_id].append(
                {
                    "id": n.id,
                    "target_id": n.target_id,
                    "status": n.status.value,
                    "text": n.text,
                    "agent_name": n.agent_name,
                    "session_id": n.session_id,
                    "updated_at": n.updated_at,
                    "untrusted_prior_agent_output": True,
                }
            )
        decisions_by_target: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for d in all_decisions:
            decisions_by_target[d.target_id].append(
                {
                    "id": d.id,
                    "target_id": d.target_id,
                    "status": d.status.value,
                    "choice": d.choice,
                    "rationale": d.rationale,
                }
            )

        # Indexed SQL candidate lookup instead of full-table scan
        node_by_id: dict[str, dict[str, Any]] = {}
        if candidate_ids:
            clist = list(candidate_ids)
            for i in range(0, len(clist), 400):
                chunk = clist[i : i + 400]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"SELECT id, kind, name, qualified_name, symbol_kind, signature, file_path, start_line, end_line "
                    f"FROM nodes WHERE id IN ({ph}) AND kind IN ('File', 'Symbol', 'Test')",
                    chunk,
                ).fetchall():
                    node_by_id[r["id"]] = dict(r)
        for tok in tokens:
            if len(tok) < 3:
                continue
            like = f"%{tok}%"
            for r in conn.execute(
                "SELECT id, kind, name, qualified_name, symbol_kind, signature, file_path, start_line, end_line "
                "FROM nodes WHERE kind IN ('File', 'Symbol', 'Test') "
                "AND (LOWER(name) = ? OR file_path LIKE ? OR qualified_name LIKE ?) LIMIT 100",
                (tok, like, like),
            ).fetchall():
                node_by_id.setdefault(r["id"], dict(r))

        # 1. Seed scoring against names, qualified names, file paths, signatures, FTS5, and note text
        seeds: dict[str, float] = {}
        for nid, node in node_by_id.items():
            if node["kind"] not in {NodeKind.FILE.value, NodeKind.SYMBOL.value, NodeKind.TEST.value}:
                continue
            hay_name = f"{node['name']} {node['qualified_name']} {node['file_path']}".lower()
            hay_sig = (node["signature"] or "").lower()
            score = 3.0 if nid in fts_hits else 0.0
            for tok in tokens:
                if tok == node["name"].lower():
                    score += 4.0
                elif len(tok) >= 3 and tok in hay_name:
                    score += 2.0
                elif len(tok) >= 3 and tok in hay_sig:
                    score += 1.0
            for nt in notes_by_target.get(nid, []):
                nt_low = nt["text"].lower()
                for tok in tokens:
                    if len(tok) >= 3 and tok in nt_low:
                        score += 1.5
            if score > 0:
                seeds[nid] = score

        # Keep top 50 highest-scoring seeds to prevent dilution on huge monorepos
        if len(seeds) > 50:
            seeds = dict(sorted(seeds.items(), key=lambda kv: kv[1], reverse=True)[:50])

        # 2. Build 2-hop weighted subgraph around seeds for fast PPR
        adj: dict[str, list[tuple[str, float]]] = defaultdict(list)
        unknown_edges_total = 0
        if seeds:
            seed_ids = list(seeds.keys())
            hop1: set[str] = set(seed_ids)
            ph1 = ",".join("?" for _ in seed_ids)
            for er in conn.execute(
                f"SELECT source_id, target_id FROM edges WHERE confidence != 'unknown' AND target_id IS NOT NULL AND (source_id IN ({ph1}) OR target_id IN ({ph1}))",
                seed_ids + seed_ids,
            ).fetchall():
                hop1.add(er["source_id"])
                hop1.add(er["target_id"])

            hop_list = list(hop1)[:400]
            ph2 = ",".join("?" for _ in hop_list)
            edge_rows = conn.execute(
                f"SELECT source_id, target_id, kind, confidence FROM edges WHERE source_id IN ({ph2}) OR target_id IN ({ph2})",
                hop_list + hop_list,
            ).fetchall()
            for er in edge_rows:
                conf = er["confidence"]
                if conf == Confidence.UNKNOWN.value or er["target_id"] is None:
                    unknown_edges_total += 1
                    continue
                w = 1.0 if conf == Confidence.EXACT.value else 0.5
                if er["kind"] in {"calls", "tests"}:
                    w *= 1.2
                src, dst = er["source_id"], er["target_id"]
                adj[src].append((dst, w))
                adj[dst].append((src, w * 0.7))

        ppr = personalized_pagerank(adj, seeds) if seeds else {}

        missing_ppr_ids = [nid for nid in ppr if nid not in node_by_id]
        for i in range(0, len(missing_ppr_ids), 400):
            chunk = missing_ppr_ids[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            for r in conn.execute(
                f"SELECT id, kind, name, qualified_name, symbol_kind, signature, file_path, start_line, end_line "
                f"FROM nodes WHERE id IN ({ph}) AND kind IN ('File', 'Symbol', 'Test')",
                chunk,
            ).fetchall():
                node_by_id[r["id"]] = dict(r)

        # Rank Symbols, Files, and Tests
        ranked_symbols = sorted(
            [
                (ppr.get(nid, 0.0) + seeds.get(nid, 0.0) * 0.1, n)
                for nid, n in node_by_id.items()
                if n["kind"] == NodeKind.SYMBOL.value and (ppr.get(nid, 0.0) > 0 or nid in seeds)
            ],
            key=lambda x: x[0],
            reverse=True,
        )
        ranked_tests = sorted(
            [
                (ppr.get(nid, 0.0) + seeds.get(nid, 0.0) * 0.1, n)
                for nid, n in node_by_id.items()
                if n["kind"] == NodeKind.TEST.value and (ppr.get(nid, 0.0) > 0 or nid in seeds)
            ],
            key=lambda x: x[0],
            reverse=True,
        )

        ranked_files = sorted(
            [
                (ppr.get(nid, 0.0) + seeds.get(nid, 0.0) * 0.1, n)
                for nid, n in node_by_id.items()
                if n["kind"] == NodeKind.FILE.value and (ppr.get(nid, 0.0) > 0 or nid in seeds)
            ],
            key=lambda x: x[0],
            reverse=True,
        )
        # 3. Budgeted packing
        used_tokens = 0
        signatures: list[dict[str, Any]] = []
        fresh_notes: list[dict[str, Any]] = []
        flagged_notes: list[dict[str, Any]] = []
        decisions: list[dict[str, Any]] = []
        related_tests: list[dict[str, Any]] = []
        code_snippets: list[dict[str, Any]] = []
        omitted: list[dict[str, Any]] = []

        seen_note_ids: set[str] = set()
        seen_dec_ids: set[str] = set()

        def try_add(cost: int) -> bool:
            nonlocal used_tokens
            if used_tokens + cost > budget:
                return False
            used_tokens += cost
            return True

        # Tier 1: Signatures, fresh notes, flagged notes, and constraining decisions
        # Cap Tier 1 to ~50% of budget (and top 15 symbols) so tests & edit-site code fit compactly
        tier1_limit = max(60, int(budget * 0.50))
        for score, sym in ranked_symbols:
            if len(signatures) >= 15 or used_tokens >= tier1_limit:
                omitted.append({"kind": "signature", "id": sym["id"], "qualified_name": sym["qualified_name"]})
                continue
            sig_text = f"{sym['file_path']}:{sym['start_line']}-{sym['end_line']} {sym['qualified_name']} :: {sym['signature'] or sym['name']}"
            if not try_add(approx_tokens(sig_text)):
                omitted.append({"kind": "signature", "id": sym["id"], "qualified_name": sym["qualified_name"]})
                continue
            signatures.append(
                {
                    "id": sym["id"],
                    "file_path": sym["file_path"],
                    "qualified_name": sym["qualified_name"],
                    "symbol_kind": sym["symbol_kind"],
                    "signature": sym["signature"],
                    "start_line": sym["start_line"],
                    "end_line": sym["end_line"],
                    "score": round(score, 6),
                    "why": "seed match" if sym["id"] in seeds else "2-hop graph neighbor",
                }
            )
            for nt in notes_by_target.get(sym["id"], []):
                if nt["id"] in seen_note_ids:
                    continue
                seen_note_ids.add(nt["id"])
                cost = approx_tokens(nt["text"]) + 8
                if not try_add(cost):
                    omitted.append({"kind": "note", "id": nt["id"], "status": nt["status"]})
                    continue
                if nt["status"] == NoteStatus.FRESH.value:
                    fresh_notes.append(nt)
                else:
                    flagged_notes.append(nt)

            for dec in decisions_by_target.get(sym["id"], []):
                if dec["id"] in seen_dec_ids:
                    continue
                seen_dec_ids.add(dec["id"])
                cost = approx_tokens(dec["choice"] + " " + dec["rationale"]) + 8
                if try_add(cost):
                    decisions.append(dec)
                else:
                    omitted.append({"kind": "decision", "id": dec["id"]})

        # Also include notes and decisions attached to ranked File nodes (or files of ranked symbols)
        candidate_file_ids: list[str] = [f["id"] for _, f in ranked_files]
        for _, sym in ranked_symbols:
            fid = f"file:{sym['file_path']}"
            if fid not in candidate_file_ids:
                candidate_file_ids.append(fid)
        for fid in candidate_file_ids:
            for nt in notes_by_target.get(fid, []):
                if nt["id"] in seen_note_ids:
                    continue
                seen_note_ids.add(nt["id"])
                cost = approx_tokens(nt["text"]) + 8
                if not try_add(cost):
                    omitted.append({"kind": "note", "id": nt["id"], "status": nt["status"]})
                    continue
                if nt["status"] == NoteStatus.FRESH.value:
                    fresh_notes.append(nt)
                else:
                    flagged_notes.append(nt)
            for dec in decisions_by_target.get(fid, []):
                if dec["id"] in seen_dec_ids:
                    continue
                seen_dec_ids.add(dec["id"])
                cost = approx_tokens(dec["choice"] + " " + dec["rationale"]) + 8
                if try_add(cost):
                    decisions.append(dec)
                else:
                    omitted.append({"kind": "decision", "id": dec["id"]})

        # Also surface any non-fresh (deleted_target/stale/check) notes matching query tokens
        for nt_list in notes_by_target.values():
            for nt in nt_list:
                if nt["id"] in seen_note_ids:
                    continue
                if nt["status"] != NoteStatus.FRESH.value and any(
                    tok in nt["text"].lower() for tok in tokens
                ):
                    seen_note_ids.add(nt["id"])
                    if try_add(approx_tokens(nt["text"]) + 8):
                        flagged_notes.append(nt)
                    else:
                        omitted.append({"kind": "note", "id": nt["id"], "status": nt["status"]})

        # Tier 2: Related tests (top 5)
        for score, tst in ranked_tests[:5]:
            t_text = f"{tst['file_path']}:{tst['start_line']} {tst['qualified_name']}"
            if try_add(approx_tokens(t_text)):
                related_tests.append(
                    {
                        "id": tst["id"],
                        "file_path": tst["file_path"],
                        "qualified_name": tst["qualified_name"],
                        "start_line": tst["start_line"],
                        "score": round(score, 6),
                        "why": "seed match" if tst["id"] in seeds else "linked test",
                    }
                )
            else:
                omitted.append({"kind": "test", "id": tst["id"]})

        # Tier 3: Full source only for top likely edit sites (up to 2) within remaining budget
        for _, sym in ranked_symbols[:4]:
            if len(code_snippets) >= 2:
                break
            src_file = self.repo_root / sym["file_path"]
            if not src_file.is_file() or sym["start_line"] is None or sym["end_line"] is None:
                continue
            try:
                lines = src_file.read_text(encoding="utf-8", errors="replace").splitlines()
                start = max(1, int(sym["start_line"]))
                end = min(len(lines), int(sym["end_line"]))
                snippet = "\n".join(lines[start - 1 : end])
            except OSError:
                continue
            cost = approx_tokens(snippet) + 10
            if try_add(cost):
                code_snippets.append(
                    {
                        "id": sym["id"],
                        "file_path": sym["file_path"],
                        "start_line": start,
                        "end_line": end,
                        "why": "top edit-site candidate",
                        "code": snippet,
                    }
                )
            else:
                omitted.append({"kind": "code", "id": sym["id"], "approx_tokens": cost})

        # 4. Explicit uncertainty & fallback guidance
        syntax_err_files = [
            r["file_path"]
            for r in conn.execute("SELECT file_path FROM files WHERE has_syntax_errors = 1").fetchall()
        ]
        fallback_needed = not seeds or bool(omitted) or unknown_edges_total > 0 or bool(syntax_err_files)
        fallback_guidance = (
            "No direct graph seeds matched the task; use ordinary repository search (grep/read_file)."
            if not seeds
            else "Verify omitted items, flagged/stale notes, or dynamic/unknown calls with ordinary file search when needed."
            if fallback_needed
            else "Graph context is complete within budget."
        )

        return {
            "task": task,
            "budget_tokens": budget,
            "used_tokens": used_tokens,
            "seed_count": len(seeds),
            "signatures": signatures,
            "fresh_notes": fresh_notes,
            "flagged_notes": flagged_notes,
            "decisions": decisions,
            "related_tests": related_tests,
            "code_snippets": code_snippets,
            "omitted_count": len(omitted),
            "omitted": omitted[:5],
            "uncertainty": {
                "unknown_or_dynamic_edges": unknown_edges_total,
                "files_with_syntax_errors": syntax_err_files[:10],
                "has_flagged_notes": bool(flagged_notes),
            },
            "fallback_guidance": fallback_guidance,
        }

    def impact(self, symbol_or_id: str) -> dict[str, Any]:
        """Return direct callers, callees, and affected tests for matching symbol(s)."""
        conn = self.store.conn
        rows = conn.execute(
            "SELECT id, qualified_name, file_path, start_line FROM nodes "
            "WHERE id = ? OR (kind = 'Symbol' AND (qualified_name = ? OR name = ?)) "
            "ORDER BY file_path, start_line LIMIT 10",
            (symbol_or_id, symbol_or_id, symbol_or_id),
        ).fetchall()
        if not rows:
            return {"query": symbol_or_id, "found": False, "callers": [], "callees": [], "tests": []}
        sids = [r["id"] for r in rows]
        ph = ",".join("?" for _ in sids)
        callers = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT DISTINCT n.id, n.qualified_name, n.file_path, n.start_line, e.confidence
                FROM edges e JOIN nodes n ON n.id = e.source_id
                WHERE e.kind = 'calls' AND e.target_id IN ({ph})
                """,
                sids,
            ).fetchall()
        ]
        callees = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT DISTINCT n.id, n.qualified_name, n.file_path, n.start_line, e.confidence
                FROM edges e JOIN nodes n ON n.id = e.target_id
                WHERE e.kind = 'calls' AND e.source_id IN ({ph})
                """,
                sids,
            ).fetchall()
        ]
        tests = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT DISTINCT n.id, n.qualified_name, n.file_path, n.start_line, e.confidence
                FROM edges e JOIN nodes n ON n.id = e.source_id
                WHERE e.kind IN ('tests', 'calls') AND n.kind = 'Test' AND e.target_id IN ({ph})
                """,
                sids,
            ).fetchall()
        ]
        return {
            "query": symbol_or_id,
            "found": True,
            "symbol": dict(rows[0]),
            "matches": [dict(r) for r in rows],
            "callers": callers,
            "callees": callees,
            "tests": tests,
        }
