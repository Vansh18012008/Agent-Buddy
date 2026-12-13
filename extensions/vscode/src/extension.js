const vscode = require("vscode");
const { execFile } = require("child_process");
const path = require("path");

/** @param {vscode.ExtensionContext} context */
function activate(context) {
  const diagnostics = vscode.languages.createDiagnosticCollection("agent-buddy");
  const statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  statusBar.command = "agentBuddy.checkDocs";
  context.subscriptions.push(diagnostics, statusBar);

  function getWorkspaceRoot() {
    const folders = vscode.workspace.workspaceFolders;
    return folders && folders.length > 0 ? folders[0].uri.fsPath : null;
  }

  function runCli(args, cwd) {
    const cfg = vscode.workspace.getConfiguration("agentBuddy");
    const py = cfg.get("pythonPath", "python3");
    return new Promise((resolve) => {
      execFile(py, ["-m", "agent_buddy.cli", ...args], { cwd, maxBuffer: 5 * 1024 * 1024 }, (err, stdout, stderr) => {
        resolve({ code: err && typeof err.code === "number" ? err.code : 0, stdout, stderr });
      });
    });
  }

  async function refreshDocs() {
    const root = getWorkspaceRoot();
    if (!root) return;
    const cfg = vscode.workspace.getConfiguration("agentBuddy");
    const args = ["check-docs", root, "--format", "json"];
    if (cfg.get("strict", false)) args.push("--strict");
    if (cfg.get("implicit", false)) args.push("--implicit");

    const res = await runCli(args, root);
    if (!res.stdout) return;
    let report;
    try {
      report = JSON.parse(res.stdout);
    } catch {
      return;
    }

    diagnostics.clear();
    const byUri = new Map();
    for (const f of report.findings || []) {
      if (f.status === "fresh") continue;
      const absPath = path.join(root, f.doc_path);
      const uri = vscode.Uri.file(absPath);
      const lineIdx = Math.max(0, (f.line || 1) - 1);
      const range = new vscode.Range(lineIdx, 0, lineIdx, 200);
      const isError =
        f.status === "stale" ||
        f.status === "deleted_target" ||
        f.status === "unresolved_anchor" ||
        (report.strict && f.status === "check");
      const sev = isError ? vscode.DiagnosticSeverity.Error : vscode.DiagnosticSeverity.Warning;
      const diag = new vscode.Diagnostic(range, `[agent-buddy:${f.status}] ${f.message}`, sev);
      diag.source = "agent-buddy";
      const key = uri.toString();
      if (!byUri.has(key)) byUri.set(key, { uri, list: [] });
      byUri.get(key).list.push(diag);
    }
    for (const { uri, list } of byUri.values()) {
      diagnostics.set(uri, list);
    }

    const c = report.counts || {};
    const bad = (c.stale || 0) + (c.deleted_target || 0) + (c.unresolved_anchor || 0);
    const warn = (c.check || 0) + (c.unlocked || 0);
    if (bad > 0) {
      statusBar.text = `$(error) Docs: ${bad} stale`;
    } else if (warn > 0) {
      statusBar.text = `$(warning) Docs: ${warn} check`;
    } else {
      statusBar.text = `$(check) Docs Fresh (${c.fresh || 0})`;
    }
    statusBar.show();
  }

  context.subscriptions.push(
    vscode.commands.registerCommand("agentBuddy.checkDocs", refreshDocs),
    vscode.commands.registerCommand("agentBuddy.docSync", async () => {
      const root = getWorkspaceRoot();
      if (!root) return;
      await runCli(["doc-sync", root], root);
      await refreshDocs();
      vscode.window.showInformationMessage("Agent Buddy: .agent-buddy-lock.json synced.");
    }),
    vscode.commands.registerCommand("agentBuddy.docFix", async () => {
      const root = getWorkspaceRoot();
      if (!root) return;
      await runCli(["doc-fix", root], root);
      await refreshDocs();
      vscode.window.showInformationMessage("Agent Buddy: moved doc anchors repaired.");
    }),
    vscode.workspace.onDidSaveTextDocument(() => {
      refreshDocs();
    }),
    vscode.workspace.onDidOpenTextDocument((doc) => {
      if (doc.languageId === "markdown") refreshDocs();
    })
  );

  refreshDocs();
}

function deactivate() {}

module.exports = { activate, deactivate };
