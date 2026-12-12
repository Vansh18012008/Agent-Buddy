# Phase 0: Benchmark Preparation

## Status

Project/runtime preparation and all 10 matched baseline task pairs (F1–F5 on Flask, T1–T5 on typescript-eslint; 20 runs total) are complete, and all focused test suites passed. Raw telemetry and the runner script are saved under `benchmarks/phase0/`.

## Benchmark Repositories

| Language | Repository | Pinned commit | License | Runtime | Test command |
| --- | --- | --- | --- | --- | --- |
| Python | [pallets/flask](https://github.com/pallets/flask) | `49943b5a94413a530761350f04e896f76e8d620e` | BSD-3-Clause | Python 3.14.6; project requires Python >=3.11 | `python -m pytest -q` |
| TypeScript | [typescript-eslint/typescript-eslint](https://github.com/typescript-eslint/typescript-eslint) | `9d219b51a1d7136b89735d88e9432167a8301f38` | MIT | Node 22.23.3 for this checkout; root engine says Node `^18.18.0 || ^20.9.0 || >=21.1.0` | Root `pnpm test`; package-level fallback below |

Both checkouts are shallow and detached at the listed commits under `../Agent_Agent-benchmarks/repos/`, outside the project workspace. Flask's test environment is isolated at `../Agent_Agent-benchmarks/venv-flask/`.

## Environment Findings

- `agy` version: 1.1.13. It supports `-p`, `--output-format json`, and `--print-timeout`.
- Post-pilot `agy usage`: 99% weekly quota and 96% five-hour quota remaining (reported 2026-12-12).
- Before the approved F2/T4 tranche, `agy usage` reported 99% weekly and 96% five-hour quota remaining. After the tranche it reported 97% weekly and 89% five-hour remaining; neither display provides a raw token ceiling.
- `agy models` timed out while listing models, but a direct print-mode smoke test succeeded.
- Minimal smoke command: `agy -p 'Reply exactly READY. Do not use tools or modify files.' --output-format json --print-timeout 30s`.
- Smoke result: `SUCCESS`, response `READY`, duration 3.36 seconds, 10,651 input tokens, 29 output tokens, 27 thinking tokens, 10,680 total tokens. This is launch-overhead data, not a coding-task baseline.
- Python: 3.14.6. Flask environment setup succeeded with `pip install -e . pytest asgiref python-dotenv`.
- Node default remains 20.20.2. Node 22.23.3 was installed side-by-side using `nvm`; the default alias was not changed.
- TypeScript-eslint pins pnpm 12.25.1. `corepack pnpm install --frozen-lockfile` first failed under Node 20 because 50 transitive packages require Node 22.22.2+ and the repository postinstall expects a `pnpm` shim. Enabling Corepack's pnpm shim and using Node 22.23.3 resolved setup; the frozen install succeeded.
- `uv` and `rg` are not installed. Neither is required for the selected test commands. Corepack and Git are available.
- Existing graph baseline selected: cgraphy 0.1.2 (MIT), which documents Python and TypeScript support, Tree-sitter extraction, PageRank, incremental indexing, and MCP context tools.
- cgraphy is installed in `../Agent_Agent-benchmarks/venv-cgraphy/`. Its declared lower-bound dependency resolved to `tree-sitter-language-pack` 2.1.1, which removed the `get_parser` API cgraphy imports. Pinning `tree-sitter-language-pack==0.13.0` in the isolated environment restored compatibility.
- cgraphy is installed in `../Agent_Agent-benchmarks/venv-cgraphy/`. Its declared lower-bound dependencies resolved incompatibly (`tree-sitter-language-pack` 2.1.1 removed the `get_parser` API; MCP SDK 2.3.0 removed the v1 `FastMCP` module). Pins `tree-sitter-language-pack==0.13.0` and `mcp==1.30.0` restored compatibility in the isolated environment.
- cgraphy indexed the clean Flask F1 worktree: 210 files, 1,832 graph nodes.

## Test Readiness

| Project/scope | Command | Result |
| --- | --- | --- |
| Flask full suite | `../Agent_Agent-benchmarks/venv-flask/bin/python -m pytest -q` from the Flask checkout | 494 passed in 1.48s |
| TypeScript-eslint scope-manager package | `GITHUB_ACTIONS=true pnpm exec vitest run --config packages/scope-manager/vitest.config.mts --reporter=dot --no-file-parallelism` from the TypeScript-eslint checkout | 37 files and 545 tests passed in 1.46s |
| TypeScript-eslint full root suite | `pnpm test` | Invoked, but the terminal integration switched to an alternate buffer and did not capture a result. Do not count as a full-suite pass. |
| Flask F1 pilot | `PYTHONPATH=src ../Agent_Agent-benchmarks/venv-flask/bin/python -m pytest -q tests/test_helpers.py` from the F1 worktree | 36 passed in 0.20s |
| Flask F1 plain clean pilot | Same focused command from `worktrees/flask-f1-plain-clean/` | 36 passed in 0.16s |
| Flask F1 cgraphy pilot | Same focused command from `worktrees/flask-f1-cgraph/` | 36 passed in 0.18s |

Use the package-level test command above for the first TypeScript task pilot. Before the full 10-task comparison, decide whether to rerun and capture the full monorepo suite through CI logs or use package-scoped test targets for all TypeScript tasks.
The TypeScript full root suite was not captured; use the focused package commands frozen below for task validation.

## F1 Plain-Exploration Pilot

- Task: add a regression test for `url_for` anchor encoding with a space and non-ASCII text, preserving the route and query.
- Starting commit: `49943b5a94413a530761350f04e896f76e8d620e`.
- Worktree: `../Agent_Agent-benchmarks/worktrees/flask-f1-pilot/`.
- Result: one test added to `tests/test_helpers.py`; no implementation change was needed. The assertion checks `/items/book?q=test#section%20caf%C3%A9`.
- Validation: 36 tests passed in `tests/test_helpers.py`; `git diff --check` passed; only `tests/test_helpers.py` changed.
- Permissions: the first headless call was denied `read_file` and made no changes. The retry used session-only `--settings` allow-rules for the two specific source/test paths and the one test-file write path. No blanket permission bypass was used.
- CLI usage returned for the denied attempt: 43,279 input, 1,659 output, 587 thinking, 185,609 cache-read, 44,938 total tokens.
- CLI usage returned for the resumed attempt: 51,156 input, 4,919 output, 2,965 thinking, 253,097 cache-read, 56,075 total tokens.
- The calls share one conversation ID, so do not sum these usage records as independent task totals until the CLI's aggregation semantics are confirmed. The pilot is clearly expensive; do not launch the remaining tasks until quota and a lower-overhead workflow are agreed.

## F1 cgraphy Pilot Attempt

- This initial attempt did not count as a graph-assisted task result. The subsequent fresh comparison below succeeded.
- cgraphy index: successful, 210 files and 1,832 nodes, on the same Flask commit as the plain pilot.
- MCP config: added only in the disposable graph worktree at `.agents/mcp_config.json`, pointing to the isolated cgraphy virtualenv.
- Antigravity did not expose cgraphy tools in the print-mode session. `agy mcp list` reported no configured MCP servers, and the agent reported that its cgraphy tools were unavailable. No repository files changed.
- Attempt usage: 10,784 input, 2,277 output, 1,984 thinking, 0 cache-read, 13,061 total tokens.
- The first project-local config attempt was not discovered by `agy`; the later temporary CLI registration worked after fixing the MCP SDK pin and using the exact `mcp(server/tool)` allow-rule. The temporary server was removed after the pilot.

## Fresh F1 Comparison

Both runs started from commit `49943b5a94413a530761350f04e896f76e8d620e` in separate clean worktrees and used fresh Antigravity conversations. The task was to add a regression test for `_anchor` percent-encoding of a space and non-ASCII text while preserving the route and query. Both agents correctly found that the implementation already handled this and added only a test.

| Condition | Worktree | CLI-reported total | Input | Output | Thinking | Cache read | Duration | Validation |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Plain file exploration | `worktrees/flask-f1-plain-clean/` | 65,226 | 58,810 | 6,416 | 4,674 | 145,015 | 40.1s | 36 tests passed |
| cgraphy MCP context | `worktrees/flask-f1-cgraph/` | 45,716 | 39,084 | 6,632 | 4,152 | 154,387 | 51.7s | 36 tests passed |

This one pair reports about 30% fewer total tokens for cgraphy, while taking about 12 seconds longer. Cache-read counts are shown separately exactly as returned by the CLI and are not added to total; confirm the CLI accounting semantics before final reporting. The two test implementations are similar but not byte-identical. This is a pilot, not a result: `n=1`, no blind task-quality review, and cgraphy cold-indexing time was not measured. Earlier denied/setup attempts are excluded from this paired comparison but remain real experiment overhead.

## Frozen Resume Tasks

F1 remains frozen from the matched pilot. The following nine prompts were checked against the pinned source, existing tests, and API/AST documentation. Run each exact prompt in a fresh worktree and fresh Antigravity conversation in both conditions. The task is test-focused; make the smallest implementation fix only if the stated behavior is currently wrong.

### F2: In-Memory Attachment Name

**Frozen prompt:** In Flask, add a regression test for `send_file(io.BytesIO(b"payload"), as_attachment=True, download_name="report.txt")`. Assert the response body and that `Content-Disposition` is an attachment using `report.txt`. Change implementation only if the test reveals incorrect behavior.

**Coverage checked:** `src/flask/helpers.py` documents file-like input and `download_name`; `tests/test_helpers.py::TestSendfile` covers a file path, static-file caching, and `send_from_directory`, but has no `download_name` or `Content-Disposition` assertion.

**Acceptance/test:** body is `b"payload"`; disposition is attachment and includes `filename=report.txt`. Run `PYTHONPATH=src /home/Vansh_1801/Desktop/Agent_Agent-benchmarks/venv-flask/bin/python -m pytest -q tests/test_helpers.py` from a fresh Flask worktree.

### F3: Repeated Filtered Flash Retrieval

**Frozen prompt:** In Flask, add a regression test that flashes messages in two categories, calls `get_flashed_messages(with_categories=True, category_filter=["error"])`, then calls it again without a filter in the same request. Assert the first result is filtered and the second still contains every original message in order. Change implementation only if the test reveals incorrect behavior.

**Coverage checked:** `src/flask/helpers.py::get_flashed_messages` documents that repeated calls in one request return the same messages and filters into a new list. `tests/test_basic.py::test_extended_flashing` covers individual filtered retrievals, but each uses a new client/request; it does not test successive calls with different filters in one request.

**Acceptance/test:** first result contains only the error tuple; second contains all flashed tuples, in flash order. Run `PYTHONPATH=src /home/Vansh_1801/Desktop/Agent_Agent-benchmarks/venv-flask/bin/python -m pytest -q tests/test_basic.py` from a fresh Flask worktree.

### F4: String Response Status

**Frozen prompt:** In Flask, add a regression test for `make_response("Accepted", "202 Accepted")`. Assert the response body and numeric status code. Change implementation only if the test reveals incorrect behavior.

**Coverage checked:** `src/flask/app.py::Flask.make_response` documents tuple status as either string or integer. `tests/test_basic.py::test_make_response` covers integer statuses, but not a string status.

**Acceptance/test:** body is `b"Accepted"` and `status_code` is `202`. Run `PYTHONPATH=src /home/Vansh_1801/Desktop/Agent_Agent-benchmarks/venv-flask/bin/python -m pytest -q tests/test_basic.py` from a fresh Flask worktree.

### F5: Nested Request-Context Teardown

**Frozen prompt:** In Flask, add a regression test that pushes the same request context twice, then pops it once and verifies teardown has not run. Pop it a second time and verify request and app-context teardown each run exactly once, in that order. Change implementation only if the test reveals incorrect behavior.

**Coverage checked:** `src/flask/ctx.py::RequestContext.push/pop` documents repeated pushes and cleanup after matching pops. `tests/test_reqctx.py::test_teardown_on_pop` covers one push/pop; `tests/test_appctx.py::test_context_refcounts` covers nested app contexts, not repeated pushes of one request context.

**Acceptance/test:** no teardown after the first pop; exactly `request`, then `app` after the final pop. Run `PYTHONPATH=src /home/Vansh_1801/Desktop/Agent_Agent-benchmarks/venv-flask/bin/python -m pytest -q tests/test_reqctx.py` from a fresh Flask worktree.

### T1: Resource-Declaration Scope

**Frozen prompt:** In typescript-eslint scope-manager, add regression coverage for `using` and `await using` declarations inside a nested block. Assert each resource binding is owned by that block, references inside resolve to it, and an outer same-named binding is resolved again after the block. Change implementation only if the test reveals incorrect scope behavior.

**Coverage checked:** `packages/types/src/generated/ast-spec.ts` documents `UsingDeclaration` and its `using` / `await using` kinds. Existing scope-manager fixtures and tests have no resource-declaration cases.

**Acceptance/test:** both declaration kinds resolve within the block and do not leak over an outer binding. Run `GITHUB_ACTIONS=true pnpm exec vitest run --config packages/scope-manager/vitest.config.mts --reporter=dot --no-file-parallelism` from the pinned typescript-eslint checkout.

### T2: Arrow Capture Across Shadowing

**Frozen prompt:** In typescript-eslint scope-manager, add a regression test with an outer `let value`, a nested block that declares another `value`, and an arrow function inside that block that reads `value`. Assert the arrow reference resolves to the inner binding, while a read after the block resolves to the outer binding. Change implementation only if the test reveals incorrect resolution.

**Coverage checked:** `es6-block-scope.test.ts` tests nested lexical shadowing, `es6-arrow-function-expression.test.ts` tests arrow scopes, and `references.test.ts` tests closure resolution through nested functions; none combines shadowing with a captured arrow reference.

**Acceptance/test:** the arrow's read points to the inner variable and the post-block read points to the outer variable. Run the scope-manager Vitest command above.

### T3: `satisfies` Counts as a Type Use
**Frozen prompt:** In typescript-eslint `no-unused-vars`, add a valid test where a type-only import is referenced only by a `satisfies` expression, such as `import type { Shape } from './types'; const shape = { x: 1 } satisfies Shape;`. Assert the import is not reported unused. Change implementation only if the test reveals incorrect behavior.

**Coverage checked:** `no-unused-vars.test.ts` covers type-only imports used in `typeof` and other type positions, but contains no `satisfies` case. The rule's source recognizes TypeScript type references; this task tests that newer expression form.

**Acceptance/test:** no unused-variable diagnostic for `Shape`. From `packages/eslint-plugin`, run `GITHUB_ACTIONS=true pnpm exec vitest run --config vitest.config.mts --reporter=dot --no-file-parallelism tests/rules/no-unused-vars/no-unused-vars.test.ts`.

### T4: Dynamic Deferred Import AST
**Frozen prompt:** In typescript-eslint typescript-estree, add a public-parser regression test for `import.defer('./dependency')`. Assert the result is an `ImportExpression` with `phase: 'defer'`, the correct source literal, and correct source range. Change implementation only if the test reveals incorrect conversion.

**Coverage checked:** `packages/types/src/generated/ast-spec.ts` documents `ImportExpression.phase`; `packages/typescript-estree/src/convert.ts` converts `import.defer()`. Existing tests exercise static `import defer` through a native-adapter helper, but do not test the public parser's dynamic `import.defer()` output.

**Acceptance/test:** the public `parse` result exposes the deferred phase and expected source/range. From `packages/typescript-estree`, run `GITHUB_ACTIONS=true pnpm exec vitest run --config vitest.config.mts --project 'typescript-estree (isolated)' --reporter=dot --no-file-parallelism "$PWD/tests/lib/parse.test.ts"`.

### T5: Static Deferred Import AST
**Frozen prompt:** In typescript-eslint typescript-estree, add a public-parser regression test for `import defer * as dependency from './dependency'`. Assert the resulting `ImportDeclaration` has `phase: 'defer'`, the namespace specifier, source literal, and source range. Change implementation only if the test reveals incorrect conversion.

**Coverage checked:** `packages/types/src/generated/ast-spec.ts` documents `ImportDeclaration.phase`; `native-node-adapter.test.ts` checks the low-level phase-modifier helper for static imports, but existing tests do not assert the complete public-parser AST for a deferred import.

**Acceptance/test:** the public `parse` result preserves phase, specifier, source, and range. Use the same `parse.test.ts` command as T4.

## Measurement Protocol

1. Freeze task wording, acceptance assertions, and test commands. Store each task prompt once and reuse it verbatim in every condition.
2. For each task, start from a fresh worktree at the pinned commit. Do not carry edits, notes, or agent session state between conditions.
3. Compare plain repository exploration with one existing graph tool and, later, our implementation. Keep the agent, model, prompt, runtime, and task commit fixed within each comparison.
4. Capture each run's raw JSON, task condition, start/end timestamps, `status`, `session_id`, token counts, time to first edit, elapsed time, changed files, acceptance checks, and test result.
5. Score correctness against the acceptance assertions and human-review rubric; record incomplete answers and regressions, not only passing tests.
6. Report Python and TypeScript results separately. Include indexing/setup overhead and context-tool calls in the graph-tool totals.

The smoke test used 10,651 input tokens for a trivial launch; the corrected full-matrix budget below includes cache-read tokens and supersedes the earlier estimate.
## Revised Token Budget

Antigravity's `total_tokens` equaled `input_tokens + output_tokens` in both pilots; `cache_read_tokens` was reported separately. Since the experiment counts cached tokens too, the planning estimate adds cache reads to the CLI total.

| Condition | `total_tokens` | `cache_read_tokens` | Cache-inclusive count |
| --- | ---: | ---: | ---: |
| Plain F1 | 65,226 | 145,015 | 210,241 |
| cgraphy F1 | 45,716 | 154,387 | 200,103 |
| One task pair | 110,942 | 299,402 | 410,344 |

For 10 task pairs, the pilot-based nominal estimate is **4,103,440 cache-inclusive tokens**. A 20% contingency gives **4,924,128**, so use a rounded **5.0M-token cap** for the full matrix. For a first tranche of two task pairs (F2 and T4, each run plain and cgraphy), the nominal estimate is **820,688**; use a **1.0M-token cap** and stop for review before continuing. These are rough estimates from one task pair, include no reliable variance estimate, and do not price local cgraphy indexing time. The CLI's quota percentages (99% weekly, 96% five-hour remaining) do not expose a raw token ceiling.
Pre-tranche estimate only: for 10 task pairs, the pilot-based nominal estimate was **4,103,440 cache-inclusive tokens**. A 20% contingency gave **4,924,128** (rounded to a proposed **5.0M** full-matrix budget). The proposed first two pairs (F2 and T4, plain plus cgraphy) were estimated at **820,688** (rounded to a **1.0M** cap). These estimates used one task pair and did not price local indexing time. The actual F2/T4 tranche below exceeded its cap; neither proposed cap is valid for future runs. The CLI's quota percentages do not expose a raw token ceiling.

**Approval gate:** No additional agent runs are authorized by this budget review. Approval is needed before starting the two-pair tranche; the full matrix would require a separate go-ahead after reviewing that tranche.
**Current approval state:** The user approved the F2/T4 tranche; its actual cache-inclusive usage exceeded the 1.0M cap. Based on actual telemetry (Flask mean 373,436 cache-inclusive tokens/pair across F1 and F2; TypeScript 2,142,818 cache-inclusive tokens/pair for T4), the remaining 7 task pairs (3 Flask: F3–F5; 4 TypeScript: T1–T5) are estimated at **9,691,580** nominal (**11,629,896** with 20% contingency). The user approved running all 7 remaining task pairs under a **12.0M cache-inclusive token cap**.

## F2/T4 Tranche Results

Each condition used a fresh Antigravity conversation and a separate worktree at the pinned commit. Cache-inclusive usage here is `total_tokens + cache_read_tokens`, matching the budget definition.

| Task | Condition | `total_tokens` | `cache_read_tokens` | Cache-inclusive | Duration | Focused test result |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| F2 | Plain | 38,713 | 64,293 | 103,006 | 35.4s | 36 passed |
| F2 | cgraphy | 51,881 | 181,641 | 233,522 | 57.6s | 36 passed |
| T4 | Plain | 105,237 | 213,569 | 318,806 | 65.4s | 81 passed |
| T4 | cgraphy | 181,537 | 1,642,475 | 1,824,012 | 141.4s | 80 passed |
| **Total** | 4 agent runs | **377,368** | **2,101,978** | **2,479,346** | — | All passed |

The tranche exceeded its 1,000,000-token cap by **1,479,346**. The T4 cgraphy run alone exceeded the cap. This also invalidates the earlier 1.0M first-tranche estimate; the 5.0M full-matrix cap is not reliable and must be recalculated from more task data before any further runs. T4 plain added two assertions (`parse` and `parseAndGenerateServices`), while T4 cgraphy added one public `parse` assertion; both cover the frozen acceptance behavior. Graph worktrees also contain cgraphy-generated `.gitignore` changes; task edits are confined to the intended tests.

## Immediate Next Actions

- [x] Verify and freeze the remaining nine tasks against each project's existing tests and documentation; F1 was already frozen.
- [x] Choose an existing graph tool: cgraphy 0.1.2. Record its version, install, dependency pin, and index result above.
- [x] Verify cgraphy MCP startup and Antigravity tool access with a reversible `agy mcp add` / `remove` registration and least-privilege `mcp(server/tool)` rules.
- [x] Run matched fresh F1 pilots for plain exploration and cgraphy; results and limitations are recorded above.
- [x] Revisit the 10-task budget using cache-inclusive pilot telemetry; record a 5.0M cap for the full matrix and a 1.0M cap for the F2/T4 first tranche.
- [x] Revisit the initial budget using cache-inclusive pilot telemetry; the resulting caps were estimates and are superseded by the over-cap tranche results below.
- [x] Get approval and run F2 and T4 in both conditions. All four focused test suites passed, but cache-inclusive use exceeded the approved 1.0M cap; stop further runs.
- [x] Rebudget the remaining seven tasks using the actual tranche data and request fresh approval before any additional agent sessions. (Approved 2026-12-12: 9.69M nominal / 11.63M with 20% contingency, rounded to a **12.0M** cache-inclusive cap for F3–F5 and T1–T5.)
- [x] Run the remaining seven task pairs (F3–F5, T1–T3, T5) in fresh worktrees under plain and cgraphy conditions using `benchmarks/phase0/run_baseline.py` (with final `T5 cgraphy` approved after the 12.0M cap was reached at `T5 plain`), verify focused tests, and save raw telemetry under `benchmarks/phase0/raw/`.

## Full 10-Task Baseline Results

All 20 runs used `agy` CLI 1.1.13 (`-p --output-format stream-json --dangerously-skip-permissions --print-timeout 600s` for F3–F5, T1–T3, T5; sequential 1-worker execution on the personal Pro login). F1, F2, and T4 values are carried from the earlier pilot/tranche tables above (`time_to_first_edit` and `index_duration_s` were not recorded in those initial runs).

### Python (Flask) — F1–F5

| Task | Condition | Input | Output | Thinking | CLI `total_tokens` | `cache_read_tokens` | Cache-inclusive | Duration | TTFE | Index time | Focused test |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| F1 | Plain | 58,810 | 6,416 | 4,674 | 65,226 | 145,015 | 210,241 | 40.1s | — | — | 36 passed |
| F1 | cgraphy | 39,084 | 6,632 | 4,152 | 45,716 | 154,387 | 200,103 | 51.7s | — | — | 36 passed |
| F2 | Plain | — | — | — | 38,713 | 64,293 | 103,006 | 35.4s | — | — | 36 passed |
| F2 | cgraphy | — | — | — | 51,881 | 181,641 | 233,522 | 57.6s | — | — | 36 passed |
| F3 | Plain | 55,067 | 6,501 | 4,603 | 61,568 | 293,615 | 355,183 | 86.7s | 79.0s | — | Passed |
| F3 | cgraphy | 49,829 | 4,750 | 2,789 | 54,579 | 243,984 | 298,563 | 73.0s | 68.6s | 1.2s | Passed |
| F4 | Plain | 54,661 | 3,608 | 1,645 | 58,269 | 239,668 | 297,937 | 85.0s | 78.2s | — | Passed |
| F4 | cgraphy | 54,109 | 3,714 | 1,724 | 57,823 | 279,583 | 337,406 | 64.6s | 54.1s | 1.2s | Passed |
| F5 | Plain | 69,966 | 5,527 | 3,190 | 75,493 | 488,917 | 564,410 | 75.6s | 66.8s | — | Passed |
| F5 | cgraphy | 61,178 | 5,469 | 3,103 | 66,647 | 363,249 | 429,896 | 67.0s | 61.6s | 1.1s | Passed |
| **Flask Plain** | 5 runs | — | — | — | **299,269** | **1,231,508** | **1,530,777** | **322.8s** | — | — | 5/5 passed |
| **Flask cgraphy** | 5 runs | — | — | — | **276,646** | **1,222,844** | **1,499,490** | **313.9s** | — | — | 5/5 passed |

### TypeScript (`typescript-eslint`) — T1–T5

| Task | Condition | Input | Output | Thinking | CLI `total_tokens` | `cache_read_tokens` | Cache-inclusive | Duration | TTFE | Index time | Focused test |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| T1 | Plain | 123,258 | 16,495 | 8,113 | 139,753 | 1,546,560 | 1,686,313 | 190.7s | 151.7s | — | Passed |
| T1 | cgraphy | 149,013 | 20,320 | 9,978 | 169,333 | 2,207,338 | 2,376,671 | 249.6s | 203.2s | 62.1s | Passed |
| T2 | Plain | 113,454 | 12,054 | 8,303 | 125,508 | 1,362,372 | 1,487,880 | 188.6s | 141.9s | — | Passed |
| T2 | cgraphy | 129,095 | 12,932 | 7,811 | 142,027 | 1,924,759 | 2,066,786 | 238.2s | 140.2s | 63.4s | Passed |
| T3 | Plain | 51,240 | 4,012 | 2,209 | 55,252 | 252,263 | 307,515 | 208.1s | 46.6s | — | Passed |
| T3 | cgraphy | 36,361 | 2,524 | 1,123 | 38,885 | 144,492 | 183,377 | 54.8s | 29.7s | 62.8s | Passed |
| T4 | Plain | — | — | — | 105,237 | 213,569 | 318,806 | 65.4s | — | — | 81 passed |
| T4 | cgraphy | — | — | — | 181,537 | 1,642,475 | 1,824,012 | 141.4s | — | — | 80 passed |
| T5 | Plain | 208,404 | 24,025 | 16,903 | 232,429 | 4,084,438 | 4,316,867 | 603.1s | 275.1s | — | Passed |
| T5 | cgraphy | 201,400 | 24,450 | 15,201 | 225,850 | 4,341,825 | 4,567,675 | 387.4s | 298.3s | 62.8s | Passed |
| **TS Plain** | 5 runs | — | — | — | **658,179** | **7,459,202** | **8,117,381** | **1,255.9s** | — | — | 5/5 passed |
| **TS cgraphy** | 5 runs | — | — | — | **757,632** | **10,260,889** | **11,018,521** | **1,071.4s** | — | — | 5/5 passed |

### Concurrency and Artifacts

- **Account concurrency:** Verified sequential 1-worker execution on the personal Pro login (`agy` CLI 1.1.13). Higher concurrency remains gated on explicit API-key configuration.
- **Reproducible runner:** [run_baseline.py](benchmarks/phase0/run_baseline.py)
- **Raw telemetry:** `benchmarks/phase0/raw/<task>_<condition>.jsonl` and `benchmarks/phase0/raw/<task>_<condition>.summary.json` for F3–F5 and T1–T3, T5.
