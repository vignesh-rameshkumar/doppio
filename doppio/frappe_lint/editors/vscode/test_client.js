// Unit test for extension.js against a FAKE vscode API (no VS Code needed): the multi-select field
// picker flow, the palette fallback, and the typing trigger. The server side of all of this is covered
// over the real LSP protocol by ../../lsp/smoke_test.py; this covers the client glue.
//
//   node editors/vscode/test_client.js        (run from frappe_lint/, inside a bench)
// Drives extension.js against a fake `vscode` API.
const Module = require("module"); const path = require("path");
const EXT = __dirname;
const calls = { exec: [], edits: [], info: [], status: [], quickpick: [], triggers: 0 };
let listener; const registered = {};
class Position { constructor(l, c) { this.line = l; this.character = c; } }
const doc = (lines, uri = "file:///x/t.py") => ({ languageId: "python", lineCount: lines.length, uri: { toString: () => uri },
  lineAt: (n) => ({ text: lines[n] }), getText: () => lines.join("\n"), fileName: "/x/t.py" });
let activeEditor = null;
const vscode = {
  Position, Uri: { parse: (u) => ({ uri: u }) }, WorkspaceEdit: class { insert(u, p, t) { this.e = { u, p, t }; } },
  workspace: { getConfiguration: () => ({ get: () => "" }), workspaceFolders: [{ uri: { fsPath: __dirname } }],
    onDidChangeTextDocument: (fn) => { listener = fn; return { dispose() {} }; },
    applyEdit: async (we) => { calls.edits.push(we.e); return true; } },
  window: { get activeTextEditor() { return activeEditor; }, showWarningMessage() {}, showErrorMessage: (m) => calls.info.push("ERR " + m),
    showInformationMessage: (m) => calls.info.push(m), setStatusBarMessage: (m) => calls.status.push(m),
    showQuickPick: async (items, opts) => { calls.quickpick.push({ items, opts }); return items.filter((i) => ["employee_name", "date"].includes(i.label)); },
    createOutputChannel: () => ({ clear() {}, appendLine() {}, show() {} }) },
  commands: { registerCommand: (n, f) => { registered[n] = f; return { dispose() {} }; },
    executeCommand: async (cmd, ...args) => { calls.exec.push([cmd, ...args]);
      if (cmd === "editor.action.triggerSuggest") { calls.triggers++; return; }
      if (cmd === "frappe-lint.fieldCandidates") return [{ label: "employee_name", detail: "Read Only" }, { label: "date", detail: "Date" }, { label: "crew", detail: "Read Only" }];
      if (cmd === "frappe-lint.fieldEdit") return { start: [0, 40], end: [0, 40], new_text: ', "employee_name", "date"' };
      if (cmd === "frappe-lint.explain") return ["line one"]; } },
};
const orig = Module._load;
Module._load = function (req, ...r) { if (req === "vscode") return vscode;
  if (req === "vscode-languageclient/node") return { TransportKind: { stdio: 1 }, LanguageClient: class { start() { return { dispose() {} }; } stop() {} } };
  return orig.call(this, req, ...r); };
const ext = require(path.join(EXT, "extension.js"));
const ctx = { subscriptions: [] };
let fails = 0; const check = (name, ok, extra = "") => { console.log(`[${ok ? "ok" : "FAIL"}] ${name} ${extra}`); if (!ok) fails++; };

(async () => {
  // fake: findBenchRoot needs sites/apps.txt -> real bench exists above the workspace folder
  ext.activate(ctx);
  check("commands registered", !!registered["frappeLint.pickFields"] && !!registered["frappeLint.explainHere"] && !!listener);

  // picker, invoked from the code lens (args supplied)
  await registered["frappeLint.pickFields"]("file:///x/t.py", 0, 38, "fields");
  const qp = calls.quickpick[0];
  check("QuickPick is multi-select with the candidate fields", qp && qp.opts.canPickMany === true && qp.items.length === 3 && qp.items[0].description === "Read Only");
  const sentNames = calls.exec.find((c) => c[0] === "frappe-lint.fieldEdit");
  check("ticked fields are sent to the server for the edit", sentNames && JSON.stringify(sentNames[4]) === JSON.stringify(["employee_name", "date"]));
  check("the edit is applied as ONE insertion at the server's position", calls.edits.length === 1 && calls.edits[0].p.line === 0 && calls.edits[0].p.character === 40 && calls.edits[0].t === ', "employee_name", "date"');
  check("user gets confirmation", calls.status.some((s) => /added 2/.test(s)));

  // picker from the palette (no args): uses the cursor
  calls.exec.length = 0;
  activeEditor = { document: doc(["x"]), selection: { active: { line: 3, character: 7 } } };
  await registered["frappeLint.pickFields"]();
  const first = calls.exec.find((c) => c[0] === "frappe-lint.fieldCandidates");
  check("palette use takes uri/line/char from the cursor", first && first[2] === 3 && first[3] === 7, JSON.stringify(first));

  // typing trigger
  const fire = (lines, line, col, text = "e", over = {}) => {
    const d = doc(lines); activeEditor = { document: d, selection: { active: { line, character: col + 1 } } };
    const before = calls.triggers;
    listener({ document: d, contentChanges: [{ rangeLength: 0, text, range: { start: { line, character: col } }, ...over }] });
    return new Promise((r) => setTimeout(() => r(calls.triggers > before), 120));
  };
  const cfg = 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["e"]}}';
  check("first letter typed INSIDE a string in a config file opens suggestions", await fire([cfg], 0, cfg.indexOf('"e"') + 1));
  check("second letter of the same word does not re-trigger (list is already open)", !(await fire([cfg.replace('"e"', '"em"')], 0, cfg.indexOf('"e"') + 2, "m")));
  check("a letter outside any string does not trigger", !(await fire(['GET_CONFIGS = {}', "x = 1"], 1, 0, "y")));
  check("a file without a config does not trigger", !(await fire(['x = {"a": ["e"]}'], 0, 9)));
  check("paste / multi-char insert does not trigger", !(await fire([cfg], 0, cfg.indexOf('"e"') + 1, "emp")));
  check("a digit does not trigger", !(await fire([cfg], 0, cfg.indexOf('"e"') + 1, "7")));
  process.exit(fails ? 1 : 0);
})();
