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
let pickScript = null; let inputScript = null; let fixPromptAnswer = null; let fixEditScript = null;
const docListeners = []; const selListeners = []; const registered = {};
const listener = (e) => docListeners.forEach((f) => f(e));
const providers = {}; const globalStore = {}; let panelAnswer = null;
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
    onDidChangeTextDocument: (fn) => { docListeners.push(fn); return { dispose() {} }; },
    applyEdit: async (we) => { calls.edits.push(we.e); return true; } },
    extensions: { getExtension: () => ({ packageJSON: { version: "0.6.0" } }) },
  window: { get activeTextEditor() { return activeEditor; },
    registerWebviewViewProvider: (id, provider, opts) => { providers[id] = { provider, opts }; return { dispose() {} }; },
    onDidChangeTextEditorSelection: (fn) => { selListeners.push(fn); return { dispose() {} }; }, onDidChangeActiveTextEditor: () => ({ dispose() {} }), showWarningMessage: (m) => calls.info.push("WARN " + m), showErrorMessage: (m) => calls.info.push("ERR " + m),
    showInformationMessage: (m, ...btns) => { calls.info.push(m); return Promise.resolve(undefined); }, setStatusBarMessage: (m) => calls.status.push(m),
    showQuickPick: async (items, opts) => { calls.quickpick.push({ items, opts });
      if (pickScript) return pickScript(items, opts);
      return items.filter((i) => ["employee_name", "date"].includes(i.label)); },
    showInputBox: async (opts) => { calls.inputbox.push(opts); return inputScript ? inputScript(opts) : "efforts_log_list"; },
    showTextDocument: async (d) => { calls.shown++; const ed = { document: d, selection: null, revealRange() {} };
      Object.defineProperty(ed, "selection", { set(v) { calls.selection = v; }, get() { return calls.selection; } }); return ed; },
    createOutputChannel: () => ({ clear() {}, appendLine() {}, show() {} }) },
  commands: { registerCommand: (n, f) => { registered[n] = f; return { dispose() {} }; },
    executeCommand: async (cmd, ...args) => { calls.exec.push([cmd, ...args]);
      if (cmd === "editor.action.triggerSuggest") { calls.triggers++; return; }
      if (cmd === "frappeLint.fields.focus" || cmd === "workbench.action.moveView") return;
      if (cmd === "frappe-lint.fieldPanel") return panelAnswer;
      if (cmd === "frappe-lint.fieldToggle") return { start: [0, 30], end: [0, 38], new_text: "" };
      if (cmd === "frappe-lint.fieldCandidates") return [{ label: "employee_name", detail: "Read Only" }, { label: "date", detail: "Date" }, { label: "crew", detail: "Read Only" }];
      if (cmd === "frappe-lint.fieldEdit") return { start: [0, 40], end: [0, 40], new_text: ', "employee_name", "date"' };
      if (cmd === "frappe-lint.explain") return ["line one"];
      if (cmd === "frappe-lint.fixPrompt") return fixPromptAnswer;
      if (cmd === "frappe-lint.fixEdit") return fixEditScript(...args);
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
const ctx = { subscriptions: [], extensionPath: EXT, globalState: { get: (k) => globalStore[k], update: (k, v) => { globalStore[k] = v; } } };
let fails = 0; const check = (name, ok, extra = "") => { console.log(`[${ok ? "ok" : "FAIL"}] ${name} ${extra}`); if (!ok) fails++; };

(async () => {
  // fake: findBenchRoot needs sites/apps.txt -> real bench exists above the workspace folder
  ext.activate(ctx);
  check("commands registered", !!registered["frappeLint.pickFields"] && !!registered["frappeLint.explainHere"] && !!listener);
  check("the client reports its own version to the server (so a stale one is detected)",
        lastClientOptions && lastClientOptions.initializationOptions && lastClientOptions.initializationOptions.clientVersion === "0.6.0",
        JSON.stringify(lastClientOptions && lastClientOptions.initializationOptions));

  // picker, invoked from the code lens (args supplied)
  await registered["frappeLint.quickPickFields"]("file:///x/t.py", 0, 38, "fields");
  const qp = calls.quickpick[0];
  check("QuickPick is multi-select with the candidate fields", qp && qp.opts.canPickMany === true && qp.items.length === 3 && qp.items[0].description === "Read Only");
  const sentNames = calls.exec.find((c) => c[0] === "frappe-lint.fieldEdit");
  check("ticked fields are sent to the server for the edit", sentNames && JSON.stringify(sentNames[4]) === JSON.stringify(["employee_name", "date"]));
  check("the edit is applied as ONE insertion at the server's position", calls.edits.length === 1 && calls.edits[0].p.line === 0 && calls.edits[0].p.character === 40 && calls.edits[0].t === ', "employee_name", "date"');
  check("user gets confirmation", calls.status.some((s) => /added 2/.test(s)));

  // picker from the palette (no args): uses the cursor
  calls.exec.length = 0;
  activeEditor = { document: doc(["x"]), selection: { active: { line: 3, character: 7 } } };
  await registered["frappeLint.quickPickFields"]();
  const first = calls.exec.find((c) => c[0] === "frappe-lint.fieldCandidates");
  check("palette use takes uri/line/char from the cursor", first && first[2] === 3 && first[3] === 7, JSON.stringify(first));


  // ---- the Fields side panel (a compact webview)
  check("a webview view provider is registered for the panel (retaining its page while hidden)",
        !!providers["frappeLint.fields"] && providers["frappeLint.fields"].opts.webviewOptions.retainContextWhenHidden === true);
  const pn = ext._panel();
  const posted = []; let onMsg = null, onVis = null;
  const fakeView = { visible: true, title: "", description: undefined, badge: undefined, webview: { options: null, html: "",
      onDidReceiveMessage: (fn) => { onMsg = fn; return { dispose() {} }; }, postMessage: async (m) => { posted.push(m); return true; } },
    onDidChangeVisibility: (fn) => { onVis = fn; return { dispose() {} }; }, onDidDispose: () => ({ dispose() {} }) };
  pn.resolveWebviewView(fakeView);
  check("the page runs scripts but can load nothing external (strict CSP, nonce'd inline only)",
        fakeView.webview.options.enableScripts === true && /default-src 'none'/.test(fakeView.webview.html)
        && /script-src 'nonce-[0-9a-f]{32}'/.test(fakeView.webview.html) && !/{{/.test(fakeView.webview.html));
  check("nothing is posted before the page says it is ready", posted.length === 0);
  await onMsg({ type: "ready" });
  check("once ready: the how-to state (no list yet)", posted.length === 1 && posted[0].state.fields === undefined);

  panelAnswer = { label: "fields", doctype: "Efforts Log", line: 0, character: 38, fields: [
    { name: "name", detail: "Data", doc: "", listed: true, unknown: false },
    { name: "date", detail: "Date · required", doc: "Date", listed: false, unknown: false },
    { name: "ghost", detail: "not a field that fits here (Efforts Log)", doc: "", listed: true, unknown: true }] };
  activeEditor = { document: doc(["x"]), selection: { active: { line: 0, character: 40 } } };
  posted.length = 0;
  await registered["frappeLint.pickFields"]();                                   // palette: follow the cursor
  const last = posted[posted.length - 1].state;
  check("panel receives every field the server returned, with ticks", last.fields.length === 3 && last.fields[0].listed && !last.fields[1].listed && last.fields[2].unknown
        && last.label === "fields" && last.doctype === "Efforts Log");
  check("header context + count badge reflect the list", fakeView.description === "fields · Efforts Log" && fakeView.badge.value === 2, JSON.stringify(fakeView.badge));
  check("the panel was asked about the cursor position, and was focused", calls.exec.some((c) => c[0] === "frappe-lint.fieldPanel" && c[2] === 0 && c[3] === 40)
        && calls.exec.some((c) => c[0] === "frappeLint.fields.focus"));

  // tick `date`, untick `name` in one click-burst
  calls.exec.length = 0; calls.edits.length = 0;
  onMsg({ type: "toggle", name: "date", listed: true });
  onMsg({ type: "toggle", name: "name", listed: false });
  await pn._queue;
  const tg = calls.exec.filter((c) => c[0] === "frappe-lint.fieldToggle");
  check("each tick/untick goes to the server with the list's `[` position and what to add/remove",
        tg.length === 2 && tg[0][2] === 0 && tg[0][3] === 38 && JSON.stringify(tg[0][4]) === '["date"]' && JSON.stringify(tg[0][5]) === "[]"
        && JSON.stringify(tg[1][4]) === "[]" && JSON.stringify(tg[1][5]) === '["name"]', JSON.stringify(tg));
  check("quick successive clicks are applied one after the other, one edit each", calls.edits.length === 2 && calls.edits[0].p.character === 30 && calls.edits[0].t === "");
  check("the panel re-reads the list after each edit", calls.exec.filter((c) => c[0] === "frappe-lint.fieldPanel").length >= 2);

  // lens click shows THAT list, not the cursor's; the move-right offer is not repeated
  calls.exec.length = 0; calls.info.length = 0;
  await registered["frappeLint.pickFields"]("file:///x/other.py", 5, 12, "fields");
  const asked = calls.exec.find((c) => c[0] === "frappe-lint.fieldPanel");
  check("a code lens click shows the lens's own list", asked && asked[1] === "file:///x/other.py" && asked[2] === 5 && asked[3] === 12, JSON.stringify(asked));

  // cursor leaves every list: the last list stays on show
  panelAnswer = null; calls.exec.length = 0;
  activeEditor = { document: doc(["y"]), selection: { active: { line: 9, character: 0 } } };
  await pn.refresh();
  const pa = calls.exec.filter((c) => c[0] === "frappe-lint.fieldPanel");
  check("outside any list, the panel falls back to the list already on show", pa.length === 2 && pa[1][1] === "file:///x/other.py");
  // selection moves are debounced into ONE server call
  calls.exec.length = 0;
  for (let i = 0; i < 6; i++) selListeners.forEach((f) => f({}));
  await new Promise((r) => setTimeout(r, 400));
  check("cursor moves are debounced (6 moves -> one refresh)", calls.exec.filter((c) => c[0] === "frappe-lint.fieldPanel").length <= 2, String(calls.exec.length));
  // hidden panel does no work, and refreshes when shown again
  calls.exec.length = 0; fakeView.visible = false;
  await pn.refresh();
  check("a hidden panel doesn't query the server", calls.exec.length === 0);
  fakeView.visible = true; onVis();
  await new Promise((r) => setTimeout(r, 20));
  check("showing it again refreshes", calls.exec.some((c) => c[0] === "frappe-lint.fieldPanel"));
  // where the panel lives: the right-hand (secondary) side bar, declared in the manifest
  const pkg = require(path.join(EXT, "package.json"));
  const vc = pkg.contributes.viewsContainers;
  check("the panel's container is contributed to the SECONDARY side bar (right), not the activity bar",
        vc.secondarySidebar && vc.secondarySidebar.length === 1 && !vc.activitybar && vc.secondarySidebar[0].id === "frappeLint");
  check("the Fields view is a webview inside that container, and its icon file ships",
        pkg.contributes.views.frappeLint[0].id === "frappeLint.fields" && pkg.contributes.views.frappeLint[0].type === "webview"
        && require("fs").existsSync(path.join(EXT, vc.secondarySidebar[0].icon)));
  check("the manifest requires a VS Code that understands secondarySidebar", /^\^1\.(1[4-9]\d|[2-9]\d\d)/.test(pkg.engines.vscode), pkg.engines.vscode);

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

  // ---- quick fixes that ask a question (frappeLint.applyFix)
  const REF = { rule: "FRP-PERF02", start: [4, 11], end: [4, 41], fix: null, detail: null };
  const reset = () => { calls.exec.length = 0; calls.edits.length = 0; calls.inputbox.length = 0; calls.quickpick.length = 0; calls.info.length = 0; calls.status.length = 0; };
  check("applyFix is a registered command", typeof registered["frappeLint.applyFix"] === "function");

  reset();
  fixPromptAnswer = { kind: "int", title: "Add limit_page_length", prompt: "Most rows?", value: "100", min: 0, max: 1000000 };
  inputScript = async () => "25";
  fixEditScript = () => ({ edits: [{ start: [4, 40], end: [4, 40], new_text: ", limit_page_length=25" }] });
  await registered["frappeLint.applyFix"]("file:///x/t.py", REF, "add_limit");
  const askedFix = calls.exec.find((c) => c[0] === "frappe-lint.fixPrompt");
  const sentFix = calls.exec.find((c) => c[0] === "frappe-lint.fixEdit");
  check("the server is asked what to ask, with the finding it was offered for", askedFix && askedFix[1] === "file:///x/t.py" && askedFix[2].rule === "FRP-PERF02" && askedFix[3] === "add_limit");
  check("the input box shows the server's prompt and default", calls.inputbox.length === 1 && calls.inputbox[0].value === "100" && /Most rows/.test(calls.inputbox[0].prompt) && calls.inputbox[0].title === "Add limit_page_length");
  const v = calls.inputbox[0].validateInput;
  check("whole-number answers are checked as you type", v("abc") === "Enter a whole number" && /at least 0/.test(v("-3")) && /at most/.test(v("99999999")) && v("25") === null);
  check("the answer goes back to the server with the same finding", sentFix && sentFix[4] === "25" && sentFix[3] === "add_limit" && sentFix[2].start[0] === 4);
  check("the server's edit is applied once", calls.edits.length === 1 && calls.edits[0].p.line === 4 && calls.edits[0].p.character === 40 && calls.edits[0].t === ", limit_page_length=25");

  reset();                                                                      // the server refuses an answer: ask again, show why
  let attempts = 0; const seenPrompts = [];
  fixPromptAnswer = { kind: "text", title: "Log the swallowed error", prompt: "Message?", value: "f: error ignored", max_length: 140 };
  inputScript = async (o) => { seenPrompts.push(o.prompt); return attempts++ === 0 ? "bad" : "good message"; };
  fixEditScript = (u, r, f, answer) => (answer === "bad" ? { error: "Keep it under 140 characters" } : { edits: [{ start: [6, 8], end: [6, 12], new_text: "frappe.log_error()" }] });
  await registered["frappeLint.applyFix"]("file:///x/t.py", REF, "log_error");
  check("a refused answer re-opens the box with the reason, then applies the corrected one",
        seenPrompts.length === 2 && /Keep it under 140/.test(seenPrompts[1]) && calls.edits.length === 1 && calls.edits[0].t === "frappe.log_error()", JSON.stringify(seenPrompts));
  check("text answers can't be empty or too long", (() => { const t = calls.inputbox[0].validateInput; return t("  ") === "This can't be empty" && /under 140/.test(t("x".repeat(141))) && t("ok") === null; })());

  reset();                                                                      // cancel = nothing happens
  fixPromptAnswer = { kind: "int", title: "t", prompt: "p", value: "1", min: 1, max: 5 };
  inputScript = async () => undefined;
  await registered["frappeLint.applyFix"]("file:///x/t.py", REF, "add_timeout");
  check("pressing Escape sends nothing and edits nothing", !calls.exec.some((c) => c[0] === "frappe-lint.fixEdit") && calls.edits.length === 0);

  reset();                                                                      // finding gone (file changed)
  fixPromptAnswer = null;
  await registered["frappeLint.applyFix"]("file:///x/t.py", REF, "add_timeout");
  check("a fix that is no longer valid says so instead of asking", calls.inputbox.length === 0 && calls.info.some((m) => /no longer available/.test(m)));

  reset();                                                                      // pick fields
  fixPromptAnswer = { kind: "pick", title: "Fields to select instead of '*'", prompt: "Fields", value: "", options: [{ label: "name", description: "Data" }, { label: "status", description: "Select" }] };
  pickScript = async (items, opts) => items.filter((i) => i.label === "status");
  fixEditScript = (u, r, f, answer) => ({ edits: [{ start: [4, 30], end: [4, 33], new_text: JSON.stringify(answer) }] });
  await registered["frappeLint.applyFix"]("file:///x/t.py", { ...REF, rule: "FRP-PERF05" }, "pick_fields");
  check("'which fields' is a multi-select of the DocType's columns", calls.quickpick.length === 1 && calls.quickpick[0].opts.canPickMany === true && calls.quickpick[0].items.length === 2 && calls.inputbox.length === 0);
  check("the ticked field names go to the server as a list", calls.edits.length === 1 && calls.edits[0].t === '["status"]');
  inputScript = null; pickScript = null;

  // ---- no bench / server could not start: commands must still exist and explain, never "not found"
  delete require.cache[require.resolve(path.join(EXT, "extension.js"))];
  Object.keys(registered).forEach((k) => delete registered[k]);
  vscode.workspace.workspaceFolders = [{ uri: { fsPath: "/tmp" } }];
  activeEditor = null; calls.info.length = 0;
  require(path.join(EXT, "extension.js")).activate({ subscriptions: [] });
  check("with no bench found, the commands are STILL registered",
        ["frappeLint.pickFields", "frappeLint.quickPickFields", "frappeLint.explainHere", "frappeLint.scaffoldConfig", "frappeLint.applyFix"].every((c) => typeof registered[c] === "function"));
  await registered["frappeLint.pickFields"]("file:///x/t.py", 0, 0, "fields");
  check("...and say why instead of failing", calls.info.some((m) => /^WARN frappe-lint: the language server isn't running/.test(m)), JSON.stringify(calls.info.slice(-1)));
  process.exit(fails ? 1 : 0);
})();
