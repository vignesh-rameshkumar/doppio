"""
A real LSP client, speaking real JSON-RPC-over-stdio framing, driving a
real `bench lint-lsp` subprocess. Not a mock, not a unit test against
internal functions -- this proves the server behaves correctly from the
outside, the same way an editor would actually talk to it: initialize,
open a file with a known bug, read back textDocument/publishDiagnostics,
edit it, wait out the debounce, read the updated diagnostics.

This exists because a GUI editor can't be driven from this environment --
this is the rigorous substitute for "open it in VS Code and look."

Run: python3 -m doppio.frappe_lint.lsp.smoke_test
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time

from doppio.frappe_lint.lsp.client import LspClient, uri_for as _uri

_HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    workdir = os.path.join(_HERE, "..", "..", "..", "..")  # bench root-ish, doesn't matter here
    bench_python = None
    for candidate in ("/home/vignesh/frappe14/env/bin/python3",):
        if os.path.exists(candidate):
            bench_python = candidate
    if not bench_python:
        print("SKIP: no bench python found to launch the server with")
        return 0

    server_cmd = [bench_python, "-m", "doppio.frappe_lint.lsp.server"]
    client = LspClient(server_cmd)
    failures = []
    tmpdir = tempfile.mkdtemp(prefix="frappe_lint_smoke_")

    try:
        init = client.request("initialize", {
            "processId": os.getpid(),
            "rootUri": None,
            "capabilities": {},
            "initializationOptions": {"clientVersion": "0.3.1"},   # what the real extension reports
        })
        assert "result" in init, f"initialize failed: {init}"
        client.notify("initialized", {})
        print("[ok] initialize handshake")
        completion_cap = (init["result"].get("capabilities") or {}).get("completionProvider") or {}
        if '"' in (completion_cap.get("triggerCharacters") or []):
            print(f"[ok] server advertises completion (trigger characters: {completion_cap['triggerCharacters']})")
        else:
            failures.append(f"initialize: completionProvider missing / no quote trigger: {completion_cap}")

        # --- 1. a file with a real, known bug: FRP-SCH001 (unknown DocType) ---
        bad_path = os.path.join(tmpdir, "_smoke_bad.py")
        bad_src = 'import frappe\n\ndef leak():\n    return frappe.get_all("Definitely_Not_Real")\n'
        with open(bad_path, "w") as f:
            f.write(bad_src)
        uri = _uri(bad_path)
        before = client.notification_count()
        client.notify("textDocument/didOpen", {
            "textDocument": {"uri": uri, "languageId": "python", "version": 1, "text": bad_src},
        })
        # first lint of the session also builds the DocType schema (~1.5s warm, ~11s on a cold disk)
        diags = client.wait_for_diagnostics(uri, after=before, timeout=30.0)
        sch001 = [d for d in diags if d.get("code") == "FRP-SCH001"]
        if sch001:
            print(f"[ok] didOpen -> FRP-SCH001 diagnostic received: {sch001[0]['message'][:70]}")
        else:
            failures.append(f"didOpen: expected FRP-SCH001, got {[d.get('code') for d in diags]}")

        # --- 2. edit it to remove the offending call, confirm the debounced
        # re-lint clears it. Deliberately NOT swapping in another get_all()
        # call: with no frappe_lint.toml anywhere above this tempdir, the
        # schema is an empty SchemaIndex, under which EVERY doctype name
        # looks unknown -- a real DocType would still (correctly, given an
        # empty schema) trigger SCH001, which would make this a broken test
        # of the harness, not a signal about the server.
        good_src = 'import frappe\n\ndef ok():\n    return 1 + 1\n'
        before = client.notification_count()
        client.notify("textDocument/didChange", {
            "textDocument": {"uri": uri, "version": 2},
            "contentChanges": [{"text": good_src}],
        })
        diags2 = client.wait_for_diagnostics(uri, after=before)
        sch001_after = [d for d in diags2 if d.get("code") == "FRP-SCH001"]
        if not sch001_after:
            print("[ok] didChange (debounced) -> FRP-SCH001 cleared after fixing the code")
        else:
            failures.append(f"didChange: FRP-SCH001 should have cleared, still present: {sch001_after}")

        # --- 3. transiently invalid syntax mid-edit -- must not crash the server,
        # and should keep serving the last-good (good_src, zero findings) diagnostics
        broken_src = good_src + "def unterminated(\n"
        before = client.notification_count()
        client.notify("textDocument/didChange", {
            "textDocument": {"uri": uri, "version": 3},
            "contentChanges": [{"text": broken_src}],
        })
        try:
            diags3 = client.wait_for_diagnostics(uri, after=before, timeout=2.0)
            still_clean = not diags3
        except TimeoutError:
            still_clean = None  # no new publish at all is also acceptable here
        if client.proc.poll() is None:
            label = "clean" if still_clean else ("no new publish" if still_clean is None else "unexpected findings")
            print(f"[ok] didChange with a SyntaxError did not crash the server ({label})")
        else:
            failures.append("server process died on invalid syntax")

        # --- 4. baseline respecting: freeze the SCH001 finding, confirm it's suppressed ---
        with open(bad_path, "w") as f:
            f.write(bad_src)
        toml_path = os.path.join(tmpdir, "frappe_lint.toml")
        baseline_path = os.path.join(tmpdir, ".frappe_lint_baseline.json")
        with open(toml_path, "w") as f:
            f.write("[rules]\n")
        # key format is "RULE:<path relative to the baseline's directory>:line"
        key = "FRP-SCH001:_smoke_bad.py:4"
        with open(baseline_path, "w") as f:
            json.dump({"keys": [key]}, f)

        before = client.notification_count()
        client.notify("textDocument/didOpen", {
            "textDocument": {"uri": uri, "languageId": "python", "version": 4, "text": bad_src},
        })
        diags4 = client.wait_for_diagnostics(uri, after=before)
        sch001_baselined = [d for d in diags4 if d.get("code") == "FRP-SCH001"]
        if not sch001_baselined:
            print("[ok] baseline respected -- pre-existing FRP-SCH001 finding suppressed")
        else:
            failures.append(f"baseline: FRP-SCH001 should be suppressed, still shown: {sch001_baselined}")

        # --- 5. completion over the real protocol, inside a half-typed config ---
        cfg_path = os.path.join(tmpdir, "_smoke_config.py")
        cfg_src = 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["empl"]}}\n'
        with open(cfg_path, "w") as f:
            f.write(cfg_src)
        cfg_uri = _uri(cfg_path)
        client.notify("textDocument/didOpen", {
            "textDocument": {"uri": cfg_uri, "languageId": "python", "version": 1, "text": cfg_src},
        })
        col = cfg_src.index('"empl"') + len('"empl')          # cursor right after `empl`, inside the quotes
        resp = client.request("textDocument/completion", {
            "textDocument": {"uri": cfg_uri}, "position": {"line": 0, "character": col},
        }, timeout=30.0)
        result = resp.get("result") or {}
        items = result.get("items", []) if isinstance(result, dict) else (result or [])
        by_label = {i["label"]: i for i in items}
        if "employee_name" in by_label and "logs" not in by_label:
            edit = by_label["employee_name"]["textEdit"]
            applied = cfg_src[:edit["range"]["start"]["character"]] + edit["newText"] + cfg_src[edit["range"]["end"]["character"]:]
            if applied == cfg_src.replace("empl", "employee_name"):
                print(f"[ok] completion -> {len(items)} field(s) of 'Efforts Log' (Table field excluded); "
                      f"applying 'employee_name' gives the right text")
            else:
                failures.append(f"completion: edit produced {applied!r}")
        else:
            failures.append(f"completion: expected employee_name (and no Table field 'logs'), got {sorted(by_label)[:8]}")

        resp = client.request("textDocument/completion", {
            "textDocument": {"uri": uri}, "position": {"line": 0, "character": 3},
        }, timeout=10.0)
        res2 = resp.get("result") or {}
        n2 = len(res2.get("items", [])) if isinstance(res2, dict) else len(res2 or [])
        if n2 == 0:
            print("[ok] completion in an ordinary (non-config) file -> empty list, no noise")
        else:
            failures.append(f"completion: expected nothing outside a config, got {n2} items")

        # --- 6. typing-aware diagnostics: completeness findings held back while typing ---
        part_path = os.path.join(tmpdir, "_smoke_partial.py")
        part_src = 'POST_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["date"]}}\n'   # no `roles`
        with open(part_path, "w") as f:
            f.write(part_src)
        part_uri = _uri(part_path)
        before = client.notification_count()
        client.notify("textDocument/didOpen", {
            "textDocument": {"uri": part_uri, "languageId": "python", "version": 1, "text": part_src},
        })
        on_open = [d.get("code") for d in client.wait_for_diagnostics(part_uri, after=before)]
        before = client.notification_count()
        client.notify("textDocument/didChange", {
            "textDocument": {"uri": part_uri, "version": 2},
            "contentChanges": [{"text": part_src + "# still typing\n"}],
        })
        while_typing = [d.get("code") for d in client.wait_for_diagnostics(part_uri, after=before)]
        before = client.notification_count()
        client.notify("textDocument/didSave", {"textDocument": {"uri": part_uri}})
        on_save = [d.get("code") for d in client.wait_for_diagnostics(part_uri, after=before)]
        if "FRP-CFG014" in on_open and "FRP-CFG014" not in while_typing and "FRP-CFG014" in on_save:
            print("[ok] missing-required-key (FRP-CFG014): shown on open, held back while typing, back on save")
        else:
            failures.append(f"typing-aware diagnostics: open={on_open} typing={while_typing} save={on_save}")

        # --- 7. code lens + the multi-select picker's commands + the explainer ---
        lens_src = ('GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["name"],\n'
                    '  "related_parents": [{"doctype": "AGK_Employee", "link_field": "employee_id", '
                    '"rel_field": "name", "fields": ["full_name"]}]}}\n')
        lens_path = os.path.join(tmpdir, "_smoke_lens.py")
        with open(lens_path, "w") as f:
            f.write(lens_src)
        lens_uri = _uri(lens_path)
        client.notify("textDocument/didOpen", {
            "textDocument": {"uri": lens_uri, "languageId": "python", "version": 1, "text": lens_src}})
        lenses = (client.request("textDocument/codeLens", {"textDocument": {"uri": lens_uri}}, timeout=30.0)
                  .get("result") or [])
        pick_lenses = [l for l in lenses if l["command"]["command"] == "frappeLint.pickFields"]
        titles = [l["command"]["title"] for l in pick_lenses]
        if len(pick_lenses) == 2 and any("Efforts Log" in t for t in titles) and any("AGK_Employee" in t for t in titles):
            print(f"[ok] code lens: {len(pick_lenses)} 'Pick fields' lenses (main + related), titled with their doctype")
        else:
            failures.append(f"code lens: expected 2 pickFields lenses (Efforts Log + AGK_Employee), got {titles}")

        def run_cmd(command, *arguments):
            return client.request("workspace/executeCommand", {"command": command, "arguments": list(arguments)},
                                  timeout=30.0)

        if pick_lenses:
            a = pick_lenses[0]["command"]["arguments"]           # [uri, line, character, label] of the main `fields` list
            cands = (run_cmd("frappe-lint.fieldCandidates", a[0], a[1], a[2]).get("result")) or []
            labels = [c["label"] for c in cands]
            if "employee_name" in labels and "name" not in labels and "logs" not in labels:
                print(f"[ok] picker candidates: {len(labels)} fields not yet in the list (already-listed and Table fields excluded)")
            else:
                failures.append(f"picker candidates: got {labels[:8]}")
            edit = run_cmd("frappe-lint.fieldEdit", a[0], a[1], a[2], ["employee_name", "date"]).get("result")
            if edit:
                line_text = lens_src.split("\n")[edit["start"][0]]
                applied = line_text[:edit["start"][1]] + edit["new_text"] + line_text[edit["end"][1]:]
                if '"fields": ["name", "employee_name", "date"]' in applied:
                    print("[ok] picker edit: selecting 2 fields yields one insertion that produces the right list")
                else:
                    failures.append(f"picker edit produced {applied!r}")
            else:
                failures.append(f"picker edit: no edit returned ({edit})")

            # side panel: the same list, asked by cursor position, then ticked / unticked
            panel = run_cmd("frappe-lint.fieldPanel", a[0], a[1], a[2] + 3).get("result") or {}
            rows = {f["name"]: f for f in panel.get("fields", [])}
            if (panel.get("label") == "fields" and panel.get("doctype") == "Efforts Log"
                    and rows.get("name", {}).get("listed") is True and rows.get("employee_name", {}).get("listed") is False
                    and "logs" not in rows and (panel["line"], panel["character"]) == (a[1], a[2])):
                print(f"[ok] side panel: {len(rows)} fields of Efforts Log, 'name' ticked, the rest not (found from a cursor inside the list)")
            else:
                failures.append(f"side panel: got {panel.get('label')}/{panel.get('doctype')} {sorted(rows)[:6]}")
            tog = run_cmd("frappe-lint.fieldToggle", a[0], panel["line"], panel["character"],
                          ["date", "employee_name"], ["name"]).get("result") if panel else None
            if tog:
                line_text = lens_src.split("\n")[tog["start"][0]]
                applied = line_text[:tog["start"][1]] + tog["new_text"] + line_text[tog["end"][1]:]
                if '"fields": ["date", "employee_name"]' in applied:
                    print("[ok] side panel toggle: tick 2 + untick 1 -> one small edit with the right list")
                else:
                    failures.append(f"side panel toggle produced {applied!r}")
            else:
                failures.append(f"side panel toggle: no edit returned ({tog})")
            outside = run_cmd("frappe-lint.fieldPanel", a[0], 0, 0).get("result")
            plain = run_cmd("frappe-lint.fieldPanel", uri, 0, 0).get("result")
            if outside is None and plain is None:
                print("[ok] side panel: nothing outside a field list, nothing in a non-config file")
            else:
                failures.append(f"side panel outside a list: {outside} / {plain}")

        why = run_cmd("frappe-lint.explain", lens_uri, 0, lens_src.index('"name"') + 2).get("result") or []
        why_not = run_cmd("frappe-lint.explain", uri, 0, 0).get("result") or []
        if any("suggestion(s) available" in w for w in why) and any("no GET_CONFIGS" in w for w in why_not):
            print("[ok] explain: says what is available inside a config, and why nothing outside one")
        else:
            failures.append(f"explain: inside={why} outside={why_not}")

        # --- 8. a spot where completion cannot help says so, instead of staying silent ---
        hint_src = 'GET_CONFIGS = {"x": {"fields": [""]}}\n'
        hint_path = os.path.join(tmpdir, "_smoke_hint.py")
        with open(hint_path, "w") as f:
            f.write(hint_src)
        hint_uri = _uri(hint_path)
        client.notify("textDocument/didOpen", {
            "textDocument": {"uri": hint_uri, "languageId": "python", "version": 1, "text": hint_src}})
        res = client.request("textDocument/completion", {
            "textDocument": {"uri": hint_uri}, "position": {"line": 0, "character": hint_src.index('""') + 1},
        }, timeout=10.0).get("result") or {}
        hint_items = res.get("items", []) if isinstance(res, dict) else res
        if len(hint_items) == 1 and '"doctype" first' in hint_items[0]["label"]:
            print("[ok] no doctype yet -> one visible hint explaining why, not silence")
        else:
            failures.append(f"hint: expected one 'doctype first' hint, got {[i['label'] for i in hint_items][:3]}")

        # --- 9. quick fixes: a typo -> diagnostic -> lightbulb action -> applying it gives valid code ---
        def apply_workspace_edit(src, edit_uri, workspace_edit):
            lines_ = src.split("\n")
            offs = [0]
            for ln in lines_:
                offs.append(offs[-1] + len(ln) + 1)
            edits = sorted(workspace_edit["changes"][edit_uri],
                           key=lambda e: (e["range"]["start"]["line"], e["range"]["start"]["character"]), reverse=True)
            out = src
            for e in edits:
                a = offs[e["range"]["start"]["line"]] + e["range"]["start"]["character"]
                b = offs[e["range"]["end"]["line"]] + e["range"]["end"]["character"]
                out = out[:a] + e["newText"] + out[b:]
            return out

        fix_path = os.path.join(tmpdir, "_smoke_fix.py")
        fix_src = ('GET_CONFIGS = {"x": {"doctype": "Efforts Log", "roles": ["R"], "fields": ["name", "employee_nme"],\n'
                   '                  "serch_fields": ["name"]}}\n')
        with open(fix_path, "w") as f:
            f.write(fix_src)
        fix_uri = _uri(fix_path)
        before = client.notification_count()
        client.notify("textDocument/didOpen", {
            "textDocument": {"uri": fix_uri, "languageId": "python", "version": 1, "text": fix_src}})
        fix_diags = client.wait_for_diagnostics(fix_uri, after=before, timeout=30.0)

        def actions_at(src, diag):
            return client.request("textDocument/codeAction", {
                "textDocument": {"uri": fix_uri}, "range": diag["range"],
                "context": {"diagnostics": fix_diags, "only": ["quickfix"]}}, timeout=15.0).get("result") or []

        typo = next((d for d in fix_diags if d.get("code") == "FRP-CFG010"), None)
        acts = actions_at(fix_src, typo) if typo else []
        act = next((a for a in acts if a["title"] == "Change 'serch_fields' to 'search_fields'"), None)
        if act and act.get("isPreferred") and act["kind"] == "quickfix":
            fixed = apply_workspace_edit(fix_src, fix_uri, act["edit"])
            try:
                import ast as _ast
                _ast.parse(fixed)
                ok_fix = '"search_fields": ["name"]' in fixed and "serch_fields" not in fixed
            except SyntaxError:
                ok_fix = False
            (print("[ok] quick fix: typo'd key -> 'Change ... to ...' (preferred), applying it gives valid code")
             if ok_fix else failures.append(f"quick fix produced {fixed!r}"))
        else:
            failures.append(f"quick fix: expected the did-you-mean action, got {[a['title'] for a in acts]}")

        old_rule = next((d for d in fix_diags if d.get("code") == "FRP-CFG002"), None)
        acts2 = actions_at(fix_src, old_rule) if old_rule else []
        if any(a["title"] == "Change 'employee_nme' to 'employee_name'" for a in acts2) and \
                any(a["title"].startswith("Remove 'employee_nme'") for a in acts2):
            print("[ok] quick fix: unknown field (older CFG002) -> change to the suggestion, or remove it")
        else:
            failures.append(f"quick fix (CFG002): got {[a['title'] for a in acts2]} (diag data: {old_rule and old_rule.get('data')})")

        # --- 10. scaffold: pick a DocType, get an entry, insert it ---
        scaf_path = os.path.join(tmpdir, "_smoke_scaffold.py")
        scaf_src = "import frappe\n\nGET_CONFIGS = {}\n"
        with open(scaf_path, "w") as f:
            f.write(scaf_src)
        scaf_uri = _uri(scaf_path)
        client.notify("textDocument/didOpen", {
            "textDocument": {"uri": scaf_uri, "languageId": "python", "version": 1, "text": scaf_src}})
        lenses2 = client.request("textDocument/codeLens", {"textDocument": {"uri": scaf_uri}}, timeout=30.0).get("result") or []
        add = [l for l in lenses2 if l["command"]["command"] == "frappeLint.scaffoldConfig"]
        if len(add) == 1 and "New GET config" in add[0]["command"]["title"] and add[0]["command"]["arguments"][1] == "get":
            print("[ok] code lens on GET_CONFIGS: 'New GET config from DocType...'")
        else:
            failures.append(f"scaffold lens: {[l['command']['title'] for l in lenses2]}")
        dts = run_cmd("frappe-lint.listDoctypes", scaf_uri).get("result") or []
        info = run_cmd("frappe-lint.scaffoldInfo", scaf_uri, "get", "Efforts Log").get("result") or {}
        if dts and any(d["name"] == "Efforts Log" for d in dts) and info.get("suggested_key") == "efforts_log_list" \
                and any(f["picked"] for f in info.get("fields", [])):
            print(f"[ok] scaffold info: {len(dts)} DocTypes listed; suggested key '{info['suggested_key']}', "
                  f"{sum(f['picked'] for f in info['fields'])} fields pre-ticked")
        else:
            failures.append(f"scaffoldInfo: {info if not dts else {k: info.get(k) for k in ('suggested_key', 'error')}}")
        picked = [f["name"] for f in info.get("fields", []) if f["picked"]]
        edit = run_cmd("frappe-lint.scaffoldEdit", scaf_uri, "get", "Efforts Log", info.get("suggested_key", "k"), picked).get("result") or {}
        if edit.get("new_text"):
            lines_ = scaf_src.split("\n")
            offs = [0]
            for ln in lines_:
                offs.append(offs[-1] + len(ln) + 1)
            a = offs[edit["start"][0]] + edit["start"][1]
            b = offs[edit["end"][0]] + edit["end"][1]
            result = scaf_src[:a] + edit["new_text"] + scaf_src[b:]
            try:
                import ast as _ast
                _ast.parse(result)
                good = '"efforts_log_list": {' in result and '"roles": ["System Manager"]' in result
            except SyntaxError:
                good = False
            (print("[ok] scaffold edit: inserts a valid, complete GET config into the empty GET_CONFIGS")
             if good else failures.append(f"scaffold edit produced {result!r}"))
        else:
            failures.append(f"scaffoldEdit: {edit}")

        # --- 11. a STALE extension must not be offered lenses it can't run ---
        for label, opts in (("no version (0.1.0 extension)", None), ("old version 0.2.0", {"clientVersion": "0.2.0"}),
                            ("0.3.0, which had the commands but did not report a version", {"clientVersion": "0.3.0"})):
            stale = LspClient(server_cmd)
            try:
                stale.request("initialize", {"processId": os.getpid(), "rootUri": None, "capabilities": {},
                                             **({"initializationOptions": opts} if opts else {})})
                stale.notify("initialized", {})
                stale.notify("textDocument/didOpen", {
                    "textDocument": {"uri": lens_uri, "languageId": "python", "version": 1, "text": lens_src}})
                got = stale.request("textDocument/codeLens", {"textDocument": {"uri": lens_uri}}, timeout=30.0).get("result") or []
                cmds = [l["command"]["command"] for l in got]
                if cmds == ["workbench.action.reloadWindow"] and "out of date" in got[0]["command"]["title"] \
                        and "bench lint-vscode-install" in got[0]["command"]["title"]:
                    print(f"[ok] stale client ({label}): ONE 'extension out of date' lens, no broken pick/scaffold buttons")
                else:
                    failures.append(f"stale client ({label}): expected only the update lens, got {cmds}")
            finally:
                stale.shutdown()

        # --- 12. quick fixes for the CODE rules, over the real protocol -------------------------------
        code_src = ('import frappe\n\n\n'
                    '@frappe.whitelist()\n'
                    'def names():\n'
                    '    note = "caf\u00e9 \U0001f6ab"; rows = frappe.get_all("ToDo", fields=["name"])\n'
                    '    return note, rows\n')
        code_path = os.path.join(tmpdir, "_smoke_codefix.py")
        with open(code_path, "w", encoding="utf-8") as f:
            f.write(code_src)
        code_uri = _uri(code_path)
        new_client = LspClient(server_cmd)          # a current extension: reports 0.6.0, so it can run prompts
        try:
            new_client.request("initialize", {"processId": os.getpid(), "rootUri": None, "capabilities": {},
                                              "initializationOptions": {"clientVersion": "0.6.0"}})
            new_client.notify("initialized", {})
            n0 = new_client.notification_count()
            new_client.notify("textDocument/didOpen", {
                "textDocument": {"uri": code_uri, "languageId": "python", "version": 1, "text": code_src}})
            cdiags = new_client.wait_for_diagnostics(code_uri, after=n0, timeout=30.0)
            codes = sorted(d.get("code") for d in cdiags)
            if "FRP-API001" in codes and "FRP-PERF02" in codes:
                print(f"[ok] code rules publish diagnostics on a file with no config: {codes}")
            else:
                failures.append(f"code fixes: expected API001 + PERF02, got {codes}")

            perf02 = next((d for d in cdiags if d.get("code") == "FRP-PERF02"), None)
            line1 = code_src.split("\n")[5]
            # the squiggle must start at the call -- UTF-16 column, with an emoji (2 units) in front of it
            want_col = len(line1[:line1.index("frappe.get_all")].encode("utf-16-le")) // 2
            if perf02 and perf02["range"]["start"]["character"] == want_col:
                print(f"[ok] squiggle column is in UTF-16 units after non-ASCII text (col {want_col}, not the byte offset)")
            else:
                failures.append(f"UTF-16 column: got {perf02 and perf02['range']['start']}, want character {want_col}")

            def code_actions(diag_list, rng):
                return new_client.request("textDocument/codeAction", {
                    "textDocument": {"uri": code_uri}, "range": rng,
                    "context": {"diagnostics": diag_list, "only": ["quickfix"]}}, timeout=15.0).get("result") or []

            api001 = next((d for d in cdiags if d.get("code") == "FRP-API001"), None)
            acts = code_actions([api001], api001["range"]) if api001 else []
            titles = [a["title"] for a in acts]
            post = next((a for a in acts if a["title"].startswith('Add methods=["POST"]')), None)
            get = next((a for a in acts if a["title"].startswith('Add methods=["GET"]')), None)
            if post and get and post.get("isPreferred") is None and get.get("isPreferred") and "edit" in get:
                fixed = apply_workspace_edit(code_src, code_uri, get["edit"])
                try:
                    import ast as _ast
                    _ast.parse(fixed)
                    okf = '@frappe.whitelist(methods=["GET"])' in fixed
                except SyntaxError:
                    okf = False
                (print("[ok] quick fix API001: GET (preferred: this function only reads) and POST offered; applying GET gives valid code")
                 if okf else failures.append(f"API001 fix produced {fixed!r}"))
            else:
                failures.append(f"API001 quick fix: {titles}")
            if any(t.startswith("Suppress FRP-API001") for t in titles):
                print("[ok] every finding also offers 'Suppress ... with a reason'")
            else:
                failures.append(f"suppress action missing: {titles}")

            acts = code_actions([perf02], perf02["range"]) if perf02 else []
            limit = next((a for a in acts if a["title"].startswith("Add limit_page_length")), None)
            if limit and "command" in limit and limit["command"]["command"] == "frappeLint.applyFix" and "edit" not in limit:
                uri_a, ref, fix_id = limit["command"]["arguments"]
                prompt = new_client.request("workspace/executeCommand", {"command": "frappe-lint.fixPrompt",
                                            "arguments": [uri_a, ref, fix_id]}, timeout=30.0).get("result")
                bad = new_client.request("workspace/executeCommand", {"command": "frappe-lint.fixEdit",
                                         "arguments": [uri_a, ref, fix_id, "lots"]}, timeout=30.0).get("result") or {}
                good = new_client.request("workspace/executeCommand", {"command": "frappe-lint.fixEdit",
                                          "arguments": [uri_a, ref, fix_id, "40"]}, timeout=30.0).get("result") or {}
                if prompt and prompt.get("kind") == "int" and prompt.get("value") == "100" and "whole number" in bad.get("error", ""):
                    print("[ok] prompt fix: the server says what to ask (a number, default 100) and refuses 'lots' with a reason")
                else:
                    failures.append(f"prompt fix: prompt={prompt} bad={bad}")
                if good.get("edits"):
                    e = good["edits"][0]
                    text = code_src.split("\n")[e["start"][0]]
                    u16 = text.encode("utf-16-le")
                    applied = (u16[:e["start"][1] * 2] + e["new_text"].encode("utf-16-le") + u16[e["end"][1] * 2:]).decode("utf-16-le")
                    if applied.endswith('fields=["name"], limit_page_length=40)') and "caf\u00e9 \U0001f6ab" in applied:
                        print("[ok] prompt fix: answer 40 -> one insertion at the right UTF-16 position, text before it untouched")
                    else:
                        failures.append(f"prompt fix edit produced {applied!r}")
                else:
                    failures.append(f"prompt fix: no edits for a valid answer: {good}")
            else:
                failures.append(f"PERF02 action should carry a frappeLint.applyFix command and no edit: {acts}")
        finally:
            new_client.shutdown()

        old_client = LspClient(server_cmd)          # 0.3.1: no applyFix command -> only fixes that need no answer
        try:
            old_client.request("initialize", {"processId": os.getpid(), "rootUri": None, "capabilities": {},
                                              "initializationOptions": {"clientVersion": "0.3.1"}})
            old_client.notify("initialized", {})
            n0 = old_client.notification_count()
            old_client.notify("textDocument/didOpen", {
                "textDocument": {"uri": code_uri, "languageId": "python", "version": 1, "text": code_src}})
            odiags = old_client.wait_for_diagnostics(code_uri, after=n0, timeout=30.0)
            allacts = []
            for d in odiags:
                allacts += old_client.request("textDocument/codeAction", {
                    "textDocument": {"uri": code_uri}, "range": d["range"],
                    "context": {"diagnostics": [d], "only": ["quickfix"]}}, timeout=15.0).get("result") or []
            if allacts and all("command" not in a for a in allacts) and any("Add methods=" in a["title"] for a in allacts):
                print(f"[ok] older extension: {len(allacts)} fixes offered, none of them needs a prompt it couldn't show")
            else:
                failures.append(f"old client got {[(a['title'], 'command' in a) for a in allacts]}")
        finally:
            old_client.shutdown()

    finally:
        client.shutdown()
        shutil.rmtree(tmpdir, ignore_errors=True)
        if client._stderr_lines:
            print("\n--- server stderr (last 20 lines) ---")
            for line in client._stderr_lines[-20:]:
                print(" ", line)

    print()
    if failures:
        print(f"{len(failures)} failure(s):")
        for f in failures:
            print("  -", f)
        return 1
    print("all LSP smoke checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
