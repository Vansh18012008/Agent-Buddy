# Agent Code Graph: Project TODO

## Goal

Build a language-independent memory layer for coding agents. It records a navigable map of a repository, attaches agent-learned notes to the code those notes describe, and gives a resumed agent focused context about its task and what changed. Tree-sitter language plugins provide parsing, starting with Python and JavaScript/TypeScript. Later, use the same map to identify task overlap and schedule independent work safely.

The first research question is whether this reduces tokens spent re-understanding a project without reducing task quality. Scheduling is a separate, later question: it may reduce elapsed time, but can increase token use.

## Problem Statement

When an agent returns to a repository after a pause, it often has to rediscover its structure, relevant functions, and prior decisions by reading files again. This repeats exploration and spends tokens on knowledge the agent or a previous session already acquired. At the same time, splitting work across agents can cause duplicated effort or conflicting edits when their tasks touch the same code.

We want to preserve useful project understanding across sessions, connect it to the code it describes, and refresh or invalidate it when that code changes. A later scheduler can use the map to estimate which tasks share read or write areas.

## Existing Work and the Gap

These are starting points from the initial literature and tool scan, not an exhaustive review. Verify source details and reproduce relevant claims before using them as established results.

| Existing work | What it provides | Limitation or opportunity for this project |
| --- | --- | --- |
| Codebase-Memory (arXiv:2603.27277) | A Tree-sitter code graph in SQLite, exposed over MCP, with changed-file re-indexing. The cited report gives lower token use but lower answer quality than plain file exploration. | Explore whether notes tied to individual symbols, explicit freshness, and a quality-preserving fallback can improve resumed-task context. |
| Study of five code maps (arXiv:2611.07286) | Compares syntax, call, dependency, documentation, and hybrid maps for coding tasks. The cited results report 25–39% fewer tokens for bug finding and 17–26% fewer for bug fixing, but higher token use for test writing. | Use its task types and measures to design a fair evaluation, and identify where session-specific memory adds value beyond a map alone. |
| cgraphy and tokensave | Existing code-graph tools that can serve as practical baselines. | Compare against them rather than claiming the graph itself is novel. |
| Claude Code agent teams | Shared task coordination and dependencies between tasks. | Our possible contribution is predicting overlap from code areas and using that prediction to gate concurrency, not inventing shared task lists. |

### Our Specific Gap and Hypothesis

The project combines two ideas around one code map:

1. **Session memory tied to symbols:** save an agent's finding on the function or file it describes. Hash the code the note was based on, mark the note stale when that code changes, and flag direct callers for review when appropriate.
2. **Graph-aware task coordination:** estimate each task's read and write areas from the map, then serialize conflicting work and allow independent work to proceed concurrently.

**Hypothesis:** For suitable repositories and resumed coding tasks, focused graph context plus fresh symbol notes will reduce tokens spent before the first edit and total task tokens compared with plain exploration, while keeping task success and test outcomes comparable. The scheduler is a separate hypothesis: it can reduce wall-clock time enough to justify its coordination cost for independent tasks.

“Better” means measurable improvement on these outcomes, not a blanket claim that our tool beats all existing tools: token use, time to first edit, task success/quality, tests passed, elapsed time, and merge conflicts.

## Build Principles

- Start with Tree-sitter language plugins for Python, JavaScript/TypeScript, and Go; keep the core graph and memory layer inspectable.
- Store the graph and memory in SQLite. Keep source code authoritative: notes never override current code.
- Use a typed property graph with File, Symbol, Test, Note, Decision, and Task nodes, plus relationships such as `contains`, `calls`, `imports`, `tests`, `describes`, `constrains`, `reads`, `writes`, and `depends_on`.
- Provide one task-oriented `context(task, budget)` query instead of requiring an agent to traverse the graph one tool call at a time.
- Seed retrieval from task text matched against names and notes, then rank the connected neighborhood with personalized PageRank.
- Return signatures and fresh notes before full source. Include likely edit sites and respect a context/token budget.
- If parsing or retrieval is incomplete, tell the agent what is uncertain and allow ordinary repository search as a fallback.
- Treat scheduling as optional until the memory experiment shows value. Do not assume parallel work saves tokens.
- Keep agent integrations replaceable behind an adapter. Start with the unmodified Antigravity CLI if it can be launched and measured reliably, then add Copilot; defer Claude Code and Codex until they can be tested.

## Agent Integration Contract

Keep graph memory independent of agent vendors. The memory/MCP layer works for any agent that can call MCP tools; orchestration requires a CLI or SDK adapter.

```python
class AgentAdapter:
	def run(self, task, workdir, timeout) -> Result: ...
	max_parallel: int

# Result: status, answer, session_id, token_usage (None if unavailable)
```

Compare token usage only within the same agent and model. Never extract or handle an agent vendor's login tokens; invoke its unmodified, supported CLI or SDK.

## TODO and Order of Work

### Initial Planning Estimates

| Workstream | Rough estimate |
| --- | --- |
| Baseline and CLI feasibility | 1 week |
| Graph, notes, freshness, and MCP | 3 weeks |
| Scheduler and worktree merge gate | 3 weeks |
| Packaging, evaluation write-up, and polish | 2 weeks |

These are planning estimates, not commitments; revisit them after the baseline and parser prototype.

### Phase 0: Choose Test Projects and Record a Baseline

- [x] Select a maintained Python project and a TypeScript-first project with tests, permissive licenses, and useful code relationships: Flask and typescript-eslint.
- [x] Record repository URLs, exact commits, runtimes, test commands, and setup constraints in [PHASE_ZERO.md](PHASE_ZERO.md). Keep commits fixed during comparisons.
- [x] Verify and freeze the remaining nine resume tasks in [PHASE_ZERO.md](PHASE_ZERO.md), with acceptance checks, coverage evidence, and focused test commands; F1 was already piloted and frozen.
- [x] Run the baseline with plain file exploration and with an existing graph tool. Record input, output, cached, and thinking tokens when available; also record time to first edit, total time, success/quality, and tests passed. (All 10 pairs F1–F5, T1–T5 completed; 20/20 focused tests passed. See [PHASE_ZERO.md](PHASE_ZERO.md).)
- [x] Check whether `agy -p` returns, whether JSON exposes token counts, and whether a print timeout is available. It succeeds; the smoke-test result and token use are recorded in [PHASE_ZERO.md](PHASE_ZERO.md).
- [x] Check `agy` result status and verify the MCP path. The CLI did not discover project-local `.agents/mcp_config.json`; temporary CLI registration worked with scoped `mcp(server/tool)` permissions and was removed after each pilot.
- [x] Verify Antigravity MCP access through a temporary `agy mcp add` registration with least-privilege `mcp(server/tool)` rules; remove the registration after each pilot. The CLI did not discover the project-local `.agents/mcp_config.json` by itself.
- [x] Verify the account's supported concurrency before enabling workers. Default to one worker on a personal Pro login; make higher limits an explicit configuration for eligible API-key usage. (Verified sequential 1-worker execution on the personal Pro login; higher limits remain gated on API-key config.)
- [x] Verify launch overhead with one minimal prompt. It used 10,651 input tokens, so keep task launches meaningful and do not treat this smoke test as a task result.
- [x] Save the baseline procedure and raw results so later runs can be compared on the same project, tasks, agent, and model. Report results separately by language where the sample allows. (Saved in [run_baseline.py](benchmarks/phase0/run_baseline.py), `benchmarks/phase0/raw/`, and [PHASE_ZERO.md](PHASE_ZERO.md).)
- [x] Run the approved F2/T4 tranche in plain and cgraphy conditions; all focused tests passed. Actual cache-inclusive use was 2,479,346 tokens, exceeding the approved 1.0M cap.
- [x] Rebudget the remaining seven task pairs from actual telemetry and get fresh approval before any further agent runs. The previous 5.0M full-matrix cap is not reliable. (Rebudgeted to 12.0M cache-inclusive cap and approved for F3–F5 and T1–T5, plus final `T5 cgraphy` approval.)
- [x] Save the baseline procedure and raw results so later runs can be compared on the same project, tasks, agent, and model. Report results separately by language where the sample allows. (Saved in [run_baseline.py](benchmarks/phase0/run_baseline.py), `benchmarks/phase0/raw/`, and [PHASE_ZERO.md](PHASE_ZERO.md).)

**Exit check:** all 10 baseline tasks can be repeated reliably, and token/quality measurements are available or their limitations are documented.

### Phase 1: Build the Multi-Language Code Map

- [x] Create a command-line indexer with a language-plugin interface and Tree-sitter parsing. (`agent_buddy/cli.py`, `agent_buddy/plugins/base.py`)
- [x] Implement the first plugins for Python and JavaScript/TypeScript; keep language-specific extraction separate from the shared graph model. (`agent_buddy/plugins/python_plugin.py`, `agent_buddy/plugins/jsts_plugin.py`, `agent_buddy/models.py`)
- [x] Walk project files while excluding configured virtual environments, generated files, and version-control directories. (`agent_buddy/indexer.py`)
- [x] Record File and Symbol nodes with qualified names, kinds, signatures, line ranges, and content hashes. Extract `contains`, `imports`, and statically identifiable `calls` relationships.
- [x] Add Test nodes and `tests` relationships where test-to-symbol association can be identified; represent confidence or uncertainty rather than inventing links.
- [x] Mark unresolved or dynamic calls as unknown rather than inventing edges.
- [x] Store typed nodes and edges in SQLite with a schema version and repository identity. (`agent_buddy/store.py`, `schema_version=1`)
- [x] Support a full index first; then add incremental re-indexing for changed files and removal of deleted-file records.
- [x] Add focused tests for nested functions, methods, imports, calls, syntax errors, dynamic calls, and changed/deleted files in both language plugins. (`tests/test_python_plugin.py`, `tests/test_jsts_plugin.py`, `tests/test_indexer_incremental.py`)
- [x] Run the indexer on both selected projects and inspect representative graph results against their source. (Verified on Flask and `typescript-eslint`; recorded in [PHASE_ONE.md](PHASE_ONE.md).)

**Exit check:** both plugins produce a repeatable, inspectable graph through the shared model, and tests cover their known static-analysis limits.

### Phase 2: Add Notes and Freshness

- [x] Add notes linked to a symbol or file, including note text, creation time, source code hash, and optional agent/session provenance. (`agent_buddy/notes.py`, `agent_buddy/models.py`)
- [x] Add Decision records for choices and their rationale, linked to the File or Symbol they constrain. (`agent_buddy/notes.py`, `agent_buddy/store.py`)
- [x] Mark a note stale when the hash of its target code changes; do not silently present stale notes as current.
- [x] When a symbol changes, flag notes on its direct callers as “check” rather than automatically declaring them false.
- [x] Add operations to save, list, and retrieve notes, plus a way to refresh or supersede a note. (`NoteManager` + CLI `note-save`, `note-list`, `note-refresh`, `note-supersede`, `decision-save`, `decision-list`)
- [x] Test fresh, stale, deleted-target, and caller-check behavior. (`tests/test_notes_freshness.py`)

**Exit check:** code edits reliably change note status, and agents can distinguish current knowledge from potentially outdated knowledge.

### Phase 3: Expose Task Context Through MCP

- [x] Implement an MCP server with tools for task context and saving a note. Keep the storage and retrieval logic usable without MCP. (`agent_buddy/mcp_server.py`, `agent_buddy/retrieval.py`)
- [x] Implement `context(task, budget)`: match task text to names and notes to find seed nodes, then use personalized PageRank over relevant graph relationships to rank the neighborhood. (`agent_buddy/retrieval.py`)
- [x] Return relevant signatures and fresh notes first; include full code only for likely edit sites and only within budget.
- [x] Include related tests and constraining decisions when relevant; stop retrieval at the context budget and report what was omitted.
- [x] Make staleness, uncertainty, omitted results, and fallback guidance explicit in responses.
- [x] Configure the server for the selected agent and test a complete cycle: ask for context, perform a task, save a note, change code, and request context again. (Verified via in-memory MCP cycle in `tests/test_mcp_and_retrieval.py` and live `agy mcp add` smoke check in [PHASE_THREE.md](PHASE_THREE.md).)
- [x] Implement the Antigravity adapter first if the CLI feasibility check passes; implement Copilot next using its supported invocation path. Defer other adapters until they can be tested directly. (`agent_buddy/adapters.py`)

**Exit check:** an agent can retrieve useful, budget-limited context and save knowledge that is correctly refreshed or flagged after edits.

### Phase 4: Evaluate Memory Against Baselines

- [x] Run the same 10 tasks with plain exploration, an existing graph tool, and our graph-plus-memory system on the selected Python and TypeScript projects. (30 total runs across `plain`, `cgraphy`, and `agent_buddy`; see [PHASE_FOUR.md](PHASE_FOUR.md).)
- [x] Keep agent, model, task, project commit, and tool settings comparable within each measured comparison.
- [x] Record total tokens, tokens before first edit, elapsed time, task success/quality, tests passed, and failures or misleading notes. (Saved in `benchmarks/phase4/raw/` and [PHASE_FOUR.md](PHASE_FOUR.md); `T4 agent_buddy` hit 600s timeout after passing its focused test.)
- [x] Repeat runs where variability is material; report sample size and missing token measurements. (Reported `n=1` per task-condition, `5` per language, and missing `TTFE`/`TBFE` in Phase 0 `F1`/`F2`/`T4`.)
- [x] Decide whether the result supports the hypothesis, for which task types and languages, and whether graph overhead makes smaller repositories uneconomical. (Cold-start runs do not support a token win over `plain`, and small repos like Flask incur net overhead; documented in [PHASE_FOUR.md](PHASE_FOUR.md).)

**Exit check:** results include both efficiency and quality; do not claim a token win if success materially degrades.

### Phase 5: Add Graph-Aware Scheduling (Bonus)

- [x] Represent tasks with predicted read (`R`) and write (`W`) areas, dependencies, owner, and status. (`ScheduledTask` in `agent_buddy/scheduler.py`)
- [x] Apply explicit conflict rules: W/W overlap never runs together; W/R overlap is serialized when the write can affect the reader's assumptions or interface; R/R overlap is allowed; tasks with no overlap can run together. (`has_conflict` in `agent_buddy/scheduler.py`)
- [x] Add a scheduler that launches only dependency-ready, non-conflicting tasks and caps parallel workers by configuration. (`AsyncTaskScheduler`)
- [x] Prioritize ready tasks by the length of the dependency chain waiting on them, and assign an idle agent that already knows the code area when possible. (`critical_path_depths`, `_pick_owner`)
- [x] Use separate Git worktrees per worker; test changes before merging, merge one at a time, then update the graph and release task locks.
- [x] Run the orchestrator with Python `asyncio`; treat worker sessions as concurrent model waits while enforcing an adapter-specific maximum parallelism.
- [x] Use expiring lock leases and recovery for abandoned tasks. Pause and re-plan when an agent edits outside its predicted write area. (`LeaseManager`, `TaskStatus.NEEDS_REPLAN`)
- [x] Compare sequential and scheduled execution on independent and overlapping task sets. Measure wall-clock time, total tokens, test results, and merge conflicts. (`tests/test_scheduler.py`)
- [x] Keep one worker as the default for a personal Pro login; make the cap configurable and raise it only when the agent plan/API key supports it. (`max_workers=1` default, capped at `adapter.max_parallel`)

**Exit check:** scheduling improves elapsed time on suitable tasks without unacceptable conflict, quality, or token costs.

### Phase 6: Package and Share

- [x] Document installation, indexing, MCP configuration, note freshness, known parser limits, and evaluation method. ([README.md](README.md))
- [x] Add configuration for exclusions, storage location, context budget, and worker cap. (`agent_buddy/config.py`, `tests/test_config.py`)
- [x] Test on both the selected Python and TypeScript repositories, then on this project once it has enough code to be meaningful. (Verified on Flask, `typescript-eslint`, and `Agent_Agent` itself; recorded in [PHASE_SIX.md](PHASE_SIX.md).)
- [x] Publish results with limitations and reproducible task definitions; consider a paper only if the evaluation supports a clear contribution. (Published in [README.md](README.md), [PHASE_ZERO.md](PHASE_ZERO.md), and [PHASE_FOUR.md](PHASE_FOUR.md).)
- [x] Consider additional language plugins or a graph viewer only after the initial Python and TypeScript workflow is useful and measured. (Explicitly deferred in [PHASE_SIX.md](PHASE_SIX.md) based on Phase 4 findings.)

### Phase 7: Cross-Session Resumed-Memory Evaluation

- [x] Build a resumed-session benchmark harness that pre-populates session notes and decisions across tasks, introduces controlled code drift (`stale` and caller `check` states), and compares `plain` vs. `agent_buddy` on resumed tasks. (`benchmarks/phase7/run_resumed_eval.py`, verified `--dry-run`)
- [x] Measure total tokens, tokens before first edit, elapsed time, note hit/refresh rate, and test pass rate. (Live pair recorded in [PHASE_SEVEN.md](PHASE_SEVEN.md).)
- [x] Document findings in [PHASE_SEVEN.md](PHASE_SEVEN.md).

### Phase 8: Additional Language Plugins & Graph Viewer

- [x] Add a third Tree-sitter language plugin (e.g., Go or JSON/TOML/YAML config mapping; start with Go) through the shared `LanguagePlugin` interface. (`agent_buddy/plugins/go_plugin.py`)
- [x] Add a lightweight local HTTP graph viewer (`agent-buddy view <db>`) serving an interactive HTML/JSON view of nodes, edges, notes, and freshness status. (`agent_buddy/viewer.py`)
- [x] Add focused tests for the new plugin and graph viewer API. (`tests/test_go_plugin_and_viewer.py`)

### Phase 9: Live Multi-Worker Scheduling Benchmark

- [x] Add a reproducible scheduling benchmark runner (`benchmarks/phase9/run_schedule_bench.py`) comparing sequential (`max_workers=1`) vs. graph-scheduled (`max_workers>=2`) execution using `AsyncTaskScheduler` and `AntigravityAdapter` / configurable adapters.
- [x] Gate live multi-worker `agy` runs on explicit concurrency/quota approval while providing a deterministic dry-run/local-adapter mode for CI.
- [x] Document results and limitations in [PHASE_NINE.md](PHASE_NINE.md).

## Proposed Data Model

| Node | Core fields | Relationships |
| --- | --- | --- |
| File | path, content hash | contains symbols; imports files/modules |
| Symbol | qualified name, kind, signature, line range, content hash | calls symbols; is contained in a file |
| Test | name, last result | tests a Symbol |
| Note | text, target hash, timestamp, provenance, status | describes a symbol or file |
| Decision | choice, rationale | constrains a File or Symbol |
| Task | goal, status, owner | reads/writes code areas; depends on tasks |

Keep the initial schema small, but preserve these node and edge types in the design so retrieval and scheduling can share one graph.

## Risks and Guardrails

| Risk | Guardrail |
| --- | --- |
| A stale or incorrect note misleads the agent | Hash-based freshness, visible status, current source takes precedence, and tests for invalidation. |
| Static analysis misses dynamic calls | Mark uncertain edges, document limits, and retain ordinary search as a fallback. |
| Graph setup costs more than it saves on small repositories | Measure indexing and context overhead; allow the tool to skip or bypass the graph when it is not worthwhile. |
| A task's predicted write set is wrong | Detect out-of-scope edits, pause for re-planning, and run tests before merge. |
| Parallel runs increase cost or conflict | Keep scheduling out of the memory MVP, cap workers, and evaluate time and tokens separately. |
| Baseline comparisons are noisy or unfair | Fix task/project versions and agent/model settings, repeat runs where needed, and report missing metrics. |

## Decisions to Confirm During Phase 0

- [x] Choose the Python and TypeScript test repositories and the exact 10 resume tasks. (Flask `49943b5a` + `typescript-eslint` `9d219b51`; F1–F5 and T1–T5 frozen and baselined in [PHASE_ZERO.md](PHASE_ZERO.md).)
- [ ] Confirm the usable Antigravity CLI invocation, timeout behavior, and token reporting on this machine.
- [ ] Choose maintained Tree-sitter bindings/grammars, the shared indexing interface, SQLite schema, and MCP SDK.
- [ ] Set an initial context budget and decide how token estimates are calculated when an agent does not report usage.
- [ ] Keep the first release focused on graph, symbol notes, freshness, and context retrieval; defer scheduler implementation until memory has been evaluated.