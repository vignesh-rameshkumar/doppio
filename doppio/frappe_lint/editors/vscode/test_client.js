// Unit test for extension.js against a FAKE vscode API (no VS Code needed): the multi-select field
// picker flow, the palette fallback, and the typing trigger. The server side of all of this is covered
// over the real LSP protocol by ../../lsp/smoke_test.py; this covers the client glue.
//
//   node editors/vscode/test_client.js        (run from frappe_lint/, inside a bench)
// Drives extension.js against a fake `vscode` API.
const Module = require("module"); const path = require("path");
const EXT = __dirname;
let lastClientOptions = null;
const calls = { exec: [], edits: [], info: [], status: [], quickpick: [], triggers: 0, inputbox: [], selection: null, shown: 0 };
let pickScript = null;
let listener; const registered = {};
class Position { constructor(l, c) { this.line = l; this.character = c; } }
const doc = (lines, uri = "file:///x/t.py") => ({ languageId: "python", lineCount: lines.length, uri: { toString: () => uri },
  lineAt: (n) => ({ text: lines[n] }), getText: () => lines.join("\n"), fileName: "/x/t.py" });
let activeEditor = null;
const vscode = {
  Position, Selection: class { constructor(a, b) { this.anchor = a; this.active = b; } },
  TextEditorRevealType: { InCenter: 2 },
  Uri: { parse: (u) => ({ uri: u }) }, Range: class { constructor(a, b) { this.start = a; this.end = b; } },
  WorkspaceEdit: class { replace(u, r, t) { this.e = { u, p: r.start, q: r.end, t }; } },
  workspace: { openTextDocument: async (u) => ({ uri: u }), getConfiguration: () => ({ get: () => "" }), workspaceFolders: [{ uri: { fsPath: __dirname } }],
    onDidChangeTextDocument: (fn) => { listener = fn; return { dispose() {} }; },
    applyEdit: async (we) => { calls.edits.push(we.e); return true; } },
  extensions: { getExtension: () => ({ packageJSON: { version: "0.3.1" } }) },
  window: { get activeTextEditor() { return activeEditor; }, showWarningMessage: (m) => calls.info.push("WARN " + m), showErrorMessage: (m) => calls.info.push("ERR " + m),
    showInformationMessage: (m) => calls.info.push(m), setStatusBarMessage: (m) => calls.status.push(m),
    showQuickPick: async (items, opts) => { calls.quickpick.push({ items, opts });
      if (pickScript) return pickScript(items, opts);
      return items.filter((i) => ["employee_name", "date"].includes(i.label)); },
    showInputBox: async (opts) => { calls.inputbox.push(opts); return "efforts_log_list"; },
    showTextDocument: async (d) => { calls.shown++; const ed = { document: d, selection: null, revealRange() {} };
      Object.defineProperty(ed, "selection", { set(v) { calls.selection = v; }, get() { return calls.selection; } }); return ed; },
    createOutputChannel: () => ({ clear() {}, appendLine() {}, show() {} }) },
  commands: { registerCommand: (n, f) => { registered[n] = f; return { dispose() {} }; },
    executeCommand: async (cmd, ...args) => { calls.exec.push([cmd, ...args]);
      if (cmd === "editor.action.triggerSuggest") { calls.triggers++; return; }
      if (cmd === "frappe-lint.fieldCandidates") return [{ label: "employee_name", detail: "Read Only" }, { label: "date", detail: "Date" }, { label: "crew", detail: "Read Only" }];
      if (cmd === "frappe-lint.fieldEdit") return { start: [0, 40], end: [0, 40], new_text: ', "employee_name", "date"' };
      if (cmd === "frappe-lint.explain") return ["line one"];
      if (cmd === "frappe-lint.listDoctypes") return [{ name: "Efforts Log", app: "core", child: false, fields: 8 }, { name: "Effort Entries", app: "core", child: true, fields: 7 }];
      if (cmd === "frappe-lint.scaffoldInfo") return { suggested_key: "efforts_log_list", taken_here: ["already_here"], taken_in_bench: ["elsewhere"],
        fields: [{ name: "name", detail: "ID", picked: true }, { name: "date", detail: "Date", picked: true }, { name: "crew", detail: "Data", picked: false }] };
      if (cmd === "frappe-lint.scaffoldEdit") return { start: [3, 0], end: [3, 0], new_text: "NEW ENTRY", focus: [7, 0] }; } },
};
const orig = Module._load;
Module._load = function (req, ...r) { if (req === "vscode") return vscode;
  if (req === "vscode-languageclient/node") return { TransportKind: { stdio: 1 }, LanguageClient: class { constructor(id, name, so, co) { lastClientOptions = co; } start() { return { dispose() {} }; } stop() {} } };
  return orig.call(this, req, ...r); };
const ext = require(path.join(EXT, "extension.js"));
const ctx = { subscriptions: [] };
let fails = 0; const check = (name, ok, extra = "") => { console.log(`[${ok ? "ok" : "FAIL"}] ${name} ${extra}`); if (!ok) fails++; };

(async () => {
  // fake: findBenchRoot needs sites/apps.txt -> real bench exists above the workspace folder
  ext.activate(ctx);
  check("commands registered", !!registered["frappeLint.pickFields"] && !!registered["frappeLint.explainHere"] && !!listener);
  check("the client reports its own version to the server (so a stale one is detected)",
        lastClientOptions && lastClientOptions.initializationOptions && lastClientOptions.initializationOptions.clientVersion === "0.3.1",
        JSON.stringify(lastClientOptions && lastClientOptions.initializationOptions));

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

  // ---- scaffold flow
  calls.exec.length = 0; calls.edits.length = 0; calls.quickpick.length = 0; calls.info.length = 0;
  pickScript = async (items, opts) => {
    if (opts.canPickMany) return items.filter((i) => i.picked);          // accept the pre-ticked defaults
    if (opts.title.includes("which kind")) return items.find((i) => i.kind === "get");
    return items[0];                                                      // first DocType
  };
  activeEditor = { document: doc(["GET_CONFIGS = {}"]), selection: { active: { line: 0, character: 0 } } };
  await registered["frappeLint.scaffoldConfig"]();
  const titles = calls.quickpick.map((q) => q.opts.title);
  check("palette flow asks: kind -> DocType -> fields", titles.length === 3 && /which kind/.test(titles[0]) && /choose the DocType/.test(titles[1]) && /fields for Efforts Log/.test(titles[2]), JSON.stringify(titles));
  check("the fields list is a multi-select with the defaults pre-ticked", calls.quickpick[2].opts.canPickMany === true && calls.quickpick[2].items.filter((i) => i.picked).length === 2);
  const send = calls.exec.find((c) => c[0] === "frappe-lint.scaffoldEdit");
  check("the chosen kind, doctype, key and fields go to the server", send && send[2] === "get" && send[3] === "Efforts Log" && send[4] === "efforts_log_list" && JSON.stringify(send[5]) === JSON.stringify(["name", "date"]), JSON.stringify(send));
  check("the entry is inserted with the server's range", calls.edits.length === 1 && calls.edits[0].p.line === 3 && calls.edits[0].t === "NEW ENTRY");
  check("the cursor lands on the roles TODO", calls.selection && calls.selection.active.line === 7);
  const validate = calls.inputbox[0].validateInput;
  check("name validation: empty / bad characters / used here / used elsewhere / ok",
        validate("  ") === "Enter a name" && /letters, digits/.test(validate("a b")) && /already used in this file/.test(validate("already_here"))
        && /another app/.test(validate("elsewhere")) && validate("fine_name") === null);

  // from a code lens: kind and uri are given, so the kind question is skipped
  calls.quickpick.length = 0;
  await registered["frappeLint.scaffoldConfig"]("file:///x/t.py", "post");
  check("code lens use skips the kind question", calls.quickpick.length === 2 && !calls.quickpick.some((q) => /which kind/.test(q.opts.title)));

  // nothing ticked -> no edit
  calls.edits.length = 0;
  pickScript = async (items, opts) => (opts.canPickMany ? [] : items[0]);
  await registered["frappeLint.scaffoldConfig"]("file:///x/t.py", "get");
  check("ticking nothing inserts nothing", calls.edits.length === 0);

  // ---- no bench / server could not start: commands must still exist and explain, never "not found"
  delete require.cache[require.resolve(path.join(EXT, "extension.js"))];
  Object.keys(registered).forEach((k) => delete registered[k]);
  vscode.workspace.workspaceFolders = [{ uri: { fsPath: "/tmp" } }];
  activeEditor = null; calls.info.length = 0;
  require(path.join(EXT, "extension.js")).activate({ subscriptions: [] });
  check("with no bench found, the commands are STILL registered",
        ["frappeLint.pickFields", "frappeLint.explainHere", "frappeLint.scaffoldConfig"].every((c) => typeof registered[c] === "function"));
  await registered["frappeLint.pickFields"]("file:///x/t.py", 0, 0, "fields");
  check("...and say why instead of failing", calls.info.some((m) => /^WARN frappe-lint: the language server isn't running/.test(m)), JSON.stringify(calls.info.slice(-1)));
  process.exit(fails ? 1 : 0);
})();
