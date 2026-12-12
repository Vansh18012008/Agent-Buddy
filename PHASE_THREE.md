# Phase 3: Task Context Through MCP

## Status

Complete. Personalized PageRank context retrieval, the stdio MCP server, Antigravity and Copilot adapters, unit/integration tests, and a live `agy` MCP verification are complete.

## Goal & Exit Check

Expose task-oriented, budget-limited graph retrieval (`context(task, budget)`) and note/decision operations over MCP while keeping all storage and retrieval logic usable without MCP, and implement the Antigravity and Copilot adapters.

**Exit check:** an agent can retrieve useful, budget-limited context and save knowledge that is correctly refreshed or flagged after edits.

## Retrieval Design (`agent_buddy/retrieval.py`)

1. **Seed Matching:** Tokenize the task description (including `snake_case` and `camelCase` splits) and score `Symbol`, `File`, `Test`, `Note`, and `Decision` matches on names, qualified names, signatures, and note text.
2. **Personalized PageRank:** Run PPR (damping `0.85`, 25 iterations) over undirected/weighted neighborhood projections of `contains`, `imports`, `calls`, `tests`, `describes`, and `constrains` edges (`exact` weight `1.0`, `heuristic` weight `0.5`; `unknown` targetless edges excluded from propagation).
3. **Budget-Limited Packing (`budget` in approximate tokens, `chars / 4`):**
   - **Signatures & Fresh Notes first:** Include ranked symbol signatures, `fresh` notes, and constraining `Decision` records.
   - **Explicit Non-Fresh Warnings:** Surface `stale`, `check`, and `deleted_target` notes in a dedicated `flagged_notes` section so outdated knowledge is never silently treated as current.
   - **Related Tests:** Include `Test` nodes linked via `tests` or in the top neighborhood.
   - **Full Code for Likely Edit Sites:** Include source slices from `repo_root` only for top-ranked edit-site symbols/files and only while remaining budget allows.
   - **Omission & Uncertainty Reporting:** Stop at `budget`, report `omitted` counts/items, list files with syntax errors or unresolved dynamic calls in the neighborhood, and provide explicit fallback search guidance when seeds are weak or omitted.

## MCP Server & CLI (`agent_buddy/mcp_server.py`)

- `agent-buddy serve <repo_root> [--db <path>]` runs a stdio MCP server via `FastMCP("agent-buddy")` exposing:
  - `context(task, budget=4000, auto_reindex=True)`
  - `save_note(target_id, text, agent_name=None, session_id=None)`
  - `save_decision(target_id, choice, rationale, agent_name=None, session_id=None)`
  - `refresh_note(note_id, new_text=None)`
  - `supersede_note(old_note_id, new_text, agent_name=None, session_id=None)`
  - `reindex(full=False)`

## Agent Adapters (`agent_buddy/adapters.py`)

- `AgentAdapter` ABC (`run(task, workdir, timeout) -> AgentResult`, `max_parallel: int`).
- `AntigravityAdapter`: invokes `agy -p ... --output-format stream-json` with `max_parallel=1` default for personal Pro login.
- `CopilotAdapter`: invokes `copilot -p ...` with non-interactive checks (reports cleanly if CLI binary is not installed).

## Verification Log

- **Unit & MCP cycle tests:** `PYTHONPATH=. .venv/bin/python -m pytest -v` — **12 passed in 0.78s** (including `tests/test_mcp_and_retrieval.py` covering PPR ranking, budget stopping + omissions, fallback guidance, in-memory MCP `context -> save_note -> code edit -> context (stale) -> refresh_note (fresh)` cycle, and `AntigravityAdapter` / `CopilotAdapter`).
- **Live `agy` MCP verification:** Registered `agent-buddy` via `agy mcp add` pointing to `.venv/bin/python -m agent_buddy.cli serve`, invoked `agy -p` to call `context(task="NoteManager refresh_note", budget=1500)`, and observed `status=SUCCESS` returning `seed_count: 23` and `qualified_name: NoteManager.refresh_note` in `11.5s` (`18,105` CLI total tokens); removed temporary registration afterward.
