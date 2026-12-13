# Do `CLAUDE.md` and `AGENTS.md` Silently Rot in Real Projects?
### An Empirical Study Across 56 Public GitHub Repositories (Zero-LLM)

---

## 1. What Agent Buddy Does (In Plain English)

Software teams increasingly keep a `CLAUDE.md` or `AGENTS.md` file in their repository—an instruction manual telling AI coding assistants (and new human teammates) how the codebase works, which functions enforce security or invariants, and which files are safe to edit.

**The problem:** Code changes every day, while `CLAUDE.md` and `AGENTS.md` rarely get updated in the same pull request. Once a documented function's behavior changes—or a helper it relies on changes—the instruction manual becomes **silently wrong**. An AI agent reading stale instructions will confidently follow outdated rules.

**How Agent Buddy solves this (without an AI/LLM or cloud account):**
1. **Links docs to code:** Developers either add invisible HTML comments (like `<!-- agent-buddy: sym:src/auth.py:verify_token -->`) or use `--implicit` mode, which automatically matches backticked names like `` `verify_token` `` in existing Markdown files.
2. **Fingerprints code structure, not formatting:** Using Tree-sitter (the same parser used in modern code editors), Agent Buddy computes a structural fingerprint (AST hash) for each function, class, or file across **Python, JavaScript/TypeScript, Go, Rust, Java, and C/C++**. Adding comments, blank lines, or docstrings does **not** change the fingerprint (`0%` cosmetic false positives). Changing actual logic **does**.
3. **Tracks ripple effects (`CHECK` warnings):** Agent Buddy also builds a call graph of which functions call which. If `verify_token` changes, Agent Buddy warns not only on docs anchored to `verify_token` (`STALE`), but also on docs anchored to functions that *call* `verify_token` (`CHECK`).
4. **Runs anywhere in seconds:** A tiny JSON lockfile (`.agent-buddy-lock.json`) is committed to Git, and `agent-buddy check-docs` runs locally as a Git hook or in GitHub Actions—zero servers, zero API keys, zero LLM tokens.

---

## 2. Why We Ran This Study (RQ4)

Before asking teams to add a doc-freshness check to CI, we wanted hard evidence on a simple question:

> **In real open-source repositories that already commit `CLAUDE.md` or `AGENTS.md`, how often do normal code commits silently invalidate documented symbols without updating the docs?**

---

## 3. Exact Procedure

We wrote a fully automated, zero-LLM replay script ([benchmarks/eval_real_doc_drift.py](../benchmarks/eval_real_doc_drift.py)) and ran it on real public GitHub repositories:

1. **Repository discovery:** We searched GitHub for non-fork, non-archived repositories with root `CLAUDE.md` or `AGENTS.md` files across Python, TypeScript, JavaScript, Go, Rust, Java, C, and C++, cloning **56** compact repositories (`--depth=40` to `60`).
2. **Baseline locking (no edits to repo docs):** For each repository, we checked out the latest commit that added or updated `CLAUDE.md` / `AGENTS.md` (while leaving at least 3 subsequent commits to evaluate, or the earliest commit in the clone window). Using `doc-sync --implicit`, Agent Buddy matched unambiguous backticked symbol and file references in existing docs and recorded their structural AST hashes and callee hashes.
   - **35 of the 56 repositories** had both unambiguous code anchors (`1,218` total anchors) and subsequent code-only commits (`668` total commits). *(The other 21 had prose-only docs with 0 backticked symbol/file matches or 0 subsequent code commits in the window.)*
3. **Commit-by-commit replay:** For each subsequent commit up to `HEAD`:
   - If the commit edited `AGENTS.md` or `CLAUDE.md`, the baseline was refreshed (the author updated the docs).
   - Otherwise, `check-docs --implicit` compared the live codebase against the baseline lockfile. Any commit that newly triggered a `STALE`, `DELETED_TARGET`, or caller `CHECK` warning was counted as a **silent-drift commit**.

---

## 4. Headline Results

Across **35 active repositories**, **1,218 documented anchors**, and **668 code-only commits** (up to 30 commits per repo):

| Metric | Result | Plain-English Meaning |
| --- | ---: | --- |
| **Repositories with silent drift** | **24 / 35 (68.6%)** | Roughly **2 out of 3** active repos silently drifted from their own `CLAUDE.md` / `AGENTS.md` |
| **Code-only commits causing new drift** | **90 / 668 (13.5%)** | Roughly **1 in every 7 code commits** silently invalidated a documented symbol or its caller |
| **Documented anchors drifted by `HEAD`** | **345 / 1,218 (28.3%)** | **246 `STALE`** (direct target changed) + **99 `CHECK`** (direct callee changed) |

### Breakdown by Primary Language

| Language | Active Repos | Repos with Drift | Matched Anchors | Code-Only Commits | Silent-Drift Commits | Commit Drift Rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Python | 10 | 10 (100%) | 695 | 207 | 50 | **24.2%** |
| C | 2 | 2 (100%) | 24 | 27 | 6 | **22.2%** |
| Rust | 8 | 6 (75.0%) | 216 | 129 | 23 | **17.8%** |
| TypeScript | 3 | 1 (33.3%) | 25 | 35 | 2 | **5.7%** |
| Java | 3 | 1 (33.3%) | 14 | 43 | 2 | **4.7%** |
| Go | 6 | 3 (50.0%) | 121 | 137 | 6 | **4.4%** |
| C++ | 2 | 1 (50.0%) | 99 | 60 | 1 | **1.7%** |
| JavaScript | 1 | 0 (0.0%) | 24 | 30 | 0 | **0.0%** |
| **Total** | **35** | **24 (68.6%)** | **1,218** | **668** | **90** | **13.5%** |

---

## 5. How Accurate & Precise Are These Alerts?

A natural follow-up question is: *when Agent Buddy flags a doc as `STALE` or `CHECK`, can developers trust the alert, or is it noisy?* Across our companion zero-LLM accuracy benchmarks:

| Quality Dimension | Measured Score | What It Means in Practice |
| --- | ---: | --- |
| **Semantic vs. Cosmetic `STALE` Accuracy** ([eval_staleness_ablation.py](../benchmarks/eval_staleness_ablation.py)) | **100% True Positive / 0% False Positive** | Adding comments, docstrings, or reformatting whitespace never triggers `STALE` (whereas raw-byte hashing triggers **100% false positives**). |
| **Caller `CHECK`-Flag Precision** ([score_balanced_labels.py](../benchmarks/score_balanced_labels.py)) | **80.0% per-commit macro precision** (95% CI `[61.7%, 95.0%]`; **77.4%** pooled, `41/53`) | Blind hand-labelling of `53` cluster-balanced `CHECK` events across `20` `pallets/flask` commits shows ~4 out of 5 ripple-effect warnings reflect genuine behavioral/signature changes. |
| **Internal Call-Graph Recall** ([eval_call_recall.py](../benchmarks/eval_call_recall.py)) | **91.1% overall recall (`163/179`)** | Against Python `ast`+MRO ground truth in `src/flask/`: **100.0%** cross-file imports (`31/31`), **100.0%** inherited `self.` calls (`19/19`), **90.3%** same-class `self.` calls (`84/93`), and **80.0%** same-file bare calls (`28/35`). |
| **Incremental = Full Equivalence** ([eval_flask_replay.py](../benchmarks/eval_flask_replay.py)) | **100 / 100 real commits** (`0` divergences) | Incremental indexing produces the exact same structural graph edges as a full rebuild across 100 `pallets/flask` commits and 35 randomized edit sequences. |

---

## 6. Real-World Examples Observed

All examples below are taken directly from [benchmarks/real_doc_drift_results.json](../benchmarks/real_doc_drift_results.json):

| Repository | Language | Stars | Docs | Anchors | Commits Replayed | Silent-Drift Commits | `HEAD` State (`stale` / `check`) | Example Drifting Commit |
| --- | --- | ---: | --- | ---: | ---: | ---: | --- | --- |
| `HDFGroup/hdf5-json` | Python | 81 | `CLAUDE.md` | 186 | 30 | **14 (46.7%)** | `45` / `23` | `8170790659` (*fix vlen initializer*) → `src/h5json/hdf5db.py` (`stale`) |
| `libgit2/pygit2` | Python | 1,736 | `AGENTS.md` | 78 | 18 | **10 (55.6%)** | `10` / `4` | `4a4b749b70` (*Release 1.21.0*) → `pygit2/_build.py` (`stale`) |
| `janderswag/docuchat.app` | Python | 38 | `CLAUDE.md` | 157 | 30 | **10 (33.3%)** | `37` / `21` | `521c7518c5` (*fix(updater): launcher-owned relaunch*) → `pipeline/static/app.js` (`stale`) |
| `BayramAnnakov/claude-reflect` | Python | 2,025 | `CLAUDE.md` | 9 | 30 | **8 (26.7%)** | `6` / `1` | `e20d648634` (*feat: Add --model flag*) → `scripts/compare_detection.py` (`check`) |
| `mike-bronner/zed-laravel` | Rust | 113 | `CLAUDE.md` | 48 | 18 | **6 (33.3%)** | `10` / `4` | `a6342cb18a` (*fix: mask the whole credential*) → `laravel-lsp/src/main.rs` (`check`) |
| `ringsaturn/tzf-rs` | Rust | 112 | `AGENTS.md`, `CLAUDE.md` | 30 | 26 | **5 (19.2%)** | `12` / `6` | `cc364726f3` (*fix(clippy): use as_chunks*) → `src/tzb/mod.rs` (`stale`) |
| `cgreen-devs/cgreen` | C | 181 | `CLAUDE.md` | 21 | 20 | **5 (25.0%)** | `5` / `2` | `2784d1cdfd` (*Print full-width hex constraint values*) → `src/constraint.c` (`stale`) |
| `tonbo-io/fusio` | Rust | 407 | `AGENTS.md`, `CLAUDE.md` | 33 | 22 | **4 (18.2%)** | `7` / `1` | `5232d43042` (*refactor: add monotic time method*) → `sym:fusio/src/executor/mod.rs:Timer` (`stale`) |
| `gogpu/gg` | Go | 173 | `AGENTS.md` | 43 | 30 | **4 (13.3%)** | `2` / `4` | `8021af7d7d` (*fix(gpu): premultiply stencil colors*) → `GPURenderSession` (`check`) |
| `jwwelbor/AgentMap` | Python | 11 | `AGENTS.md` | 120 | 30 | **3 (10.0%)** | `60` / `21` | `6e250e2df7` (*govern physical LLM attempts*) → `LLMService` (`stale`) & `LLMContainer` (`check`) |
| `hoangsonww/JWT-Module` | TypeScript | 12 | `CLAUDE.md` | 20 | 30 | **2 (6.7%)** | `9` / `0` | `3581f48b51` (*feat(docs): enhance docs*) → `src/api/app.ts` (`stale`) |
| `digitalpetri/opc-ua-demo-server` | Java | 118 | `AGENTS.md`, `CLAUDE.md` | 2 | 30 | **2 (6.7%)** | `2` / `0` | `bb6e3d709f` (*Read build metadata from classpath*) → `OpcUaDemoServer.java` (`stale`) |
| `hyperb1iss/uchroma` | Python | 52 | `AGENTS.md`, `CLAUDE.md` | 109 | 3 | **1 (33.3%)** | `0` / `6` | `ab05c7fe4a` (*fix(hid): add timeouts*) → `uchroma/server/device_base.py` (`check`) |

---

## 7. Threats to Validity & Limitations

- **Implicit matching vs. explicit anchors:** Real-world repos did not yet contain `<!-- agent-buddy: ... -->` comments, so we used `--implicit` mode (`doc_suggest`), which only locks unambiguous backticked symbol and file references. Prose-only rules without backticked identifiers are not covered.
- **Structural drift vs. semantic contradiction:** A `STALE` or `CHECK` alert proves that the referenced symbol's AST (or a direct callee's AST) changed after the doc was written—not every code change invalidates every prose claim, which is why Agent Buddy surfaces warnings for human/CI review (with optional `?mode=signature` to ignore body-only edits).
- **Window size:** Each repository was replayed across up to 30 commits within a `--depth=40`–`60` shallow clone; longer histories would likely show even higher cumulative `HEAD` drift.

---

## 8. Reproducing This Study

```bash
# Run on any local directory of cloned GitHub repos
PYTHONPATH=. .venv/bin/python benchmarks/eval_real_doc_drift.py /path/to/repos/* \
  --max-commits 30 --workers 4 --out benchmarks/real_doc_drift_results.json
```

Raw per-repository JSON output is checked into [benchmarks/real_doc_drift_results.json](../benchmarks/real_doc_drift_results.json).
