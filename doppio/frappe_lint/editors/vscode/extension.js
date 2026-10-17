// frappe-lint client. Spawns `python3 -m doppio.frappe_lint.lsp.server`
// (stdio transport) via vscode-languageclient and wires up diagnostics.
//
// Zero-config by default: on activation, walks up from whatever
// workspace folder (or, if none, the active file) is open looking for
// sites/apps.txt -- the one file every Frappe bench has and nothing else
// does -- to find the bench root, then derives env/bin/python3 and
// apps/doppio from it. frappeLint.benchPythonPath/doppioPath in settings
// are optional overrides for a non-standard layout, never required.
//
// The server this connects to was verified end-to-end over the real LSP
// protocol (see ../../lsp/smoke_test.py). This file's wiring, and the
// bench-root auto-detection specifically, were confirmed against a real,
// already-running VS Code window in the session that built this -- not
// just the Extension Development Host.

const fs = require("fs");
const path = require("path");
const vscode = require("vscode");
const { LanguageClient, TransportKind } = require("vscode-languageclient/node");

let client;

function findBenchRoot(startPath) {
  let dir = startPath;
  for (let i = 0; i < 20; i++) {
    if (fs.existsSync(path.join(dir, "sites", "apps.txt"))) {
      return dir;
    }
    const parent = path.dirname(dir);
    if (parent === dir) return null;
    dir = parent;
  }
  return null;
}

function autoDetect() {
  const searchRoots = [];
  const folders = vscode.workspace.workspaceFolders;
  if (folders) {
    for (const f of folders) searchRoots.push(f.uri.fsPath);
  }
  const activeDoc = vscode.window.activeTextEditor && vscode.window.activeTextEditor.document;
  if (activeDoc && activeDoc.uri.scheme === "file") {
    searchRoots.push(path.dirname(activeDoc.uri.fsPath));
  }

  for (const root of searchRoots) {
    const benchRoot = findBenchRoot(root);
    if (!benchRoot) continue;
    const pythonPath = path.join(benchRoot, "env", "bin", "python3");
    const doppioPath = path.join(benchRoot, "apps", "doppio");
    if (fs.existsSync(pythonPath) && fs.existsSync(doppioPath)) {
      return { pythonPath, doppioPath, benchRoot };
    }
  }
  return null;
}

function resolveConfig() {
  const config = vscode.workspace.getConfiguration("frappeLint");
  const explicitPython = config.get("benchPythonPath");
  const explicitDoppio = config.get("doppioPath");
  if (explicitPython && explicitDoppio) {
    return { pythonPath: explicitPython, doppioPath: explicitDoppio, source: "settings.json" };
  }
  const detected = autoDetect();
  if (detected) {
    return {
      pythonPath: explicitPython || detected.pythonPath,
      doppioPath: explicitDoppio || detected.doppioPath,
      source: `auto-detected (bench root: ${detected.benchRoot})`,
    };
  }
  return null;
}

function startClient(resolved) {
  const serverOptions = {
    command: resolved.pythonPath,
    args: ["-m", "doppio.frappe_lint.lsp.server"],
    transport: TransportKind.stdio,
    options: { env: { ...process.env, PYTHONPATH: resolved.doppioPath } },
  };
  const clientOptions = {
    documentSelector: [{ scheme: "file", language: "python" }],
  };
  client = new LanguageClient("frappeLint", "frappe-lint", serverOptions, clientOptions);
  return client.start();
}

// ---- config authoring: multi-select field picker, "why no suggestions?", typing trigger ----
//
// The heavy lifting (which fields, what edit) lives in the language server and is tested over the
// real protocol (lsp/smoke_test.py); this is only the UI: a QuickPick with tick boxes, an output
// channel, and one document listener.

async function pickFields(uri, line, character, label) {
  if (!client) return;
  const editor = vscode.window.activeTextEditor;
  if (uri === undefined) {                       // run from the command palette: use the cursor
    if (!editor) return;
    uri = editor.document.uri.toString();
    line = editor.selection.active.line;
    character = editor.selection.active.character;
    label = "the list at the cursor";
  }
  let candidates;
  try {
    candidates = await vscode.commands.executeCommand("frappe-lint.fieldCandidates", uri, line, character);
  } catch (e) {
    vscode.window.showErrorMessage("frappe-lint: couldn't list fields (is the language server running?): " + e);
    return;
  }
  if (!candidates || candidates.length === 0) {
    vscode.window.showInformationMessage(
      "frappe-lint: nothing to add here -- either every field is already listed, or the cursor isn't in a " +
      "field list (run 'frappe-lint: Why no suggestions here?' to see why).");
    return;
  }
  const picks = await vscode.window.showQuickPick(
    candidates.map((c) => ({ label: c.label, description: c.detail, detail: c.documentation || undefined })),
    {
      canPickMany: true, matchOnDescription: true,
      title: "frappe-lint: add fields to " + label,
      placeHolder: "Type to filter, Space ticks a field, Enter adds every ticked field",
    });
  if (!picks || picks.length === 0) return;
  const edit = await vscode.commands.executeCommand(
    "frappe-lint.fieldEdit", uri, line, character, picks.map((p) => p.label));
  if (!edit) {
    vscode.window.showWarningMessage("frappe-lint: couldn't build the edit (does the file have a syntax error?).");
    return;
  }
  const we = new vscode.WorkspaceEdit();
  we.insert(vscode.Uri.parse(uri), new vscode.Position(edit.start[0], edit.start[1]), edit.new_text);
  await vscode.workspace.applyEdit(we);
  vscode.window.setStatusBarMessage("frappe-lint: added " + picks.length + " field(s)", 3000);
}

let explainChannel;
async function explainHere() {
  const editor = vscode.window.activeTextEditor;
  if (!editor || !client) return;
  const pos = editor.selection.active;
  let lines;
  try {
    lines = await vscode.commands.executeCommand("frappe-lint.explain", editor.document.uri.toString(), pos.line, pos.character);
  } catch (e) {
    vscode.window.showErrorMessage("frappe-lint: the language server isn't answering: " + e);
    return;
  }
  explainChannel = explainChannel || vscode.window.createOutputChannel("frappe-lint: suggestions");
  explainChannel.clear();
  explainChannel.appendLine("frappe-lint -- why suggestions do or don't appear at " +
    editor.document.fileName.split("/").pop() + ":" + (pos.line + 1) + ":" + (pos.character + 1));
  for (const l of lines || []) explainChannel.appendLine("  " + l);
  explainChannel.show(true);
}

// VS Code switches quick suggestions OFF inside Python strings, and trigger characters only fire on
// ' " , [ ... -- so typing `emp` inside an existing "..." never opened the list. Open it on the FIRST
// letter of a word typed inside a string, in files that contain a config (the server answers instantly,
// and answers nothing outside a config). Later letters just filter the open list.
function registerTypingTrigger(context) {
  let timer;
  context.subscriptions.push(vscode.workspace.onDidChangeTextDocument((e) => {
    const doc = e.document;
    if (doc.languageId !== "python" || e.contentChanges.length !== 1) return;
    const ch = e.contentChanges[0];
    if (ch.rangeLength !== 0 || ch.text.length !== 1 || !/[A-Za-z_]/.test(ch.text)) return;
    const editor = vscode.window.activeTextEditor;
    if (!editor || editor.document !== doc || doc.lineCount > 6000) return;
    const text = doc.lineAt(ch.range.start.line).text;
    const col = ch.range.start.character;
    if (col > 0 && /[A-Za-z0-9_]/.test(text[col - 1])) return;           // not the first letter of a word
    const quotes = (text.slice(0, col).match(/["']/g) || []).length;
    if (quotes % 2 === 0) return;                                          // not inside a string on this line
    if (!/(GET|POST)_CONFIGS/.test(doc.getText())) return;                 // not a config file
    clearTimeout(timer);
    timer = setTimeout(() => vscode.commands.executeCommand("editor.action.triggerSuggest"), 60);
  }));
}

function activate(context) {
  const resolved = resolveConfig();
  if (!resolved) {
    vscode.window.showWarningMessage(
      "frappe-lint: couldn't find a bench (no sites/apps.txt above this workspace/file) and no " +
      "explicit frappeLint.benchPythonPath/doppioPath set -- language server not started."
    );
    return;
  }
  context.subscriptions.push(startClient(resolved));
  context.subscriptions.push(vscode.commands.registerCommand("frappeLint.pickFields", pickFields));
  context.subscriptions.push(vscode.commands.registerCommand("frappeLint.explainHere", explainHere));
  registerTypingTrigger(context);
}

function deactivate() {
  return client ? client.stop() : undefined;
}

module.exports = { activate, deactivate };
