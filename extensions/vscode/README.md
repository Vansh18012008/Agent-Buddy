# Agent Buddy Doc Guard (VS Code / Cursor Extension)

Highlights `stale`, `deleted_target`, `unresolved_anchor`, and caller `check` warnings directly inside `CLAUDE.md`, `AGENTS.md`, and `docs/**/*.md` using `agent-buddy check-docs --format json`.

## Local Development / Install

1. Ensure `agent-buddy` is installed in your Python environment (`pip install -e .`).
2. Open `extensions/vscode` in VS Code or Cursor and press `F5` (Extension Development Host), or package with `npx @vscode/vsce package` and install the `.vsix`.
3. Configure `agentBuddy.pythonPath` if using a virtualenv (e.g. `/path/to/.venv/bin/python`).
