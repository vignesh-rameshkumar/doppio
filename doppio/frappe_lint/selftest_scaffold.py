"""
Scaffold regression tests ("New config from DocType...").

The strong check: generate the default scaffold for EVERY DocType in the bench, as GET and as POST,
insert it into a file, and require that

  * the file still parses,
  * the linter finds nothing wrong with the new entry (no FRP-CFG0xx finding at all),
  * and, on a sample where a bench + site exist, the API Engine's own load-time validator accepts it.

Plus exact-text snapshots (so a formatting regression is visible), and insertion into the three
real-world file shapes: an empty container, a container with entries, and no container at all.

Run via `bench lint-selftest`, or: python3 -m doppio.frappe_lint.selftest_scaffold
"""
from __future__ import annotations

import ast
import os
import sys

from doppio.frappe_lint import config_model as M
from doppio.frappe_lint.scaffold import (apply_scaffold, build_entry, default_fields, list_doctypes, scaffold_edit,
                                         scaffold_info, suggest_key)
from doppio.frappe_lint.schema import SchemaIndex


def _picked(schema, dt, kind):
    return [f["name"] for f in default_fields(schema, dt, kind) if f["picked"]]


def run(schema: SchemaIndex, apps_root: str) -> list[str]:
    fails: list[str] = []

    # ---- exact snapshots on a known DocType
    got = build_entry(schema, "Efforts Log", "get", "efforts_log_list", _picked(schema, "Efforts Log", "get"))
    want = '''"efforts_log_list": {
    "doctype": "Efforts Log",
    "roles": ["System Manager"],  # TODO: the roles allowed to call this endpoint
    "fields": ["name", "employee_id", "date"],
    "filters": {"optional": ["employee_id", "date"]},
    "search_fields": ["name", "employee_name", "employee_email"],
    "sort_by": ["modified"],
    "sort_order": "DESC",
},'''
    if got != want:
        fails.append(f"GET snapshot changed:\n{got}")
    got = build_entry(schema, "Efforts Log", "post", "save_efforts_log", _picked(schema, "Efforts Log", "post"))
    want = '''"save_efforts_log": {
    "doctype": "Efforts Log",
    "roles": ["System Manager"],  # TODO: the roles allowed to call this endpoint
    "fields": ["employee_id", "date"],
    "filters": {"optional": ["name"]},
    "child_tables": {
        "logs": {
            "doctype": "Effort Entries",
            "fields": ["ticket_id", "platform", "start_dt"],
            "filters": {"optional": ["ticket_id"]},
        },
    },
    "return": {"Efforts Log": ["name"]},
},'''
    if got != want:
        fails.append(f"POST snapshot changed:\n{got}")

    # ---- insertion into the three real-world shapes
    def insert(source, kind="get", dt="Efforts Log", key="efforts_log_list"):
        edit = scaffold_edit(source, schema, kind, dt, key, _picked(schema, dt, kind))
        return apply_scaffold(source, edit)

    out = insert("GET_CONFIGS = {}\n")
    if not out.startswith('GET_CONFIGS = {\n    "efforts_log_list": {') or not out.rstrip().endswith("}"):
        fails.append(f"empty container: {out!r}")
    existing = ('import frappe\n\nGET_CONFIGS = {\n    # first\n    "a": {\n        "doctype": "Efforts Log",\n'
                '        "roles": ["R"],\n        "fields": ["name"],\n    },\n}\n')
    out = insert(existing)
    if '    },\n\n    "efforts_log_list": {' not in out or "# first" not in out or out.count('"a": {') != 1:
        fails.append(f"container with entries (blank line between, existing entry intact): {out!r}")
    out = insert("import frappe\n")
    if "\n\nGET_CONFIGS = {\n" not in out:
        fails.append(f"no container yet: {out!r}")
    out = insert('GET_CONFIGS = {"a": {"doctype": "Efforts Log", "roles": ["R"], "fields": ["name"]}}\n')
    try:
        ast.parse(out)
    except SyntaxError as exc:
        fails.append(f"tight one-line container produced invalid Python: {exc}")
    try:
        scaffold_edit("def broken(:\n", schema, "get", "Efforts Log", "k", ["name"])
        fails.append("a file with a syntax error should refuse with a clear message")
    except ValueError:
        pass
    edit = scaffold_edit("GET_CONFIGS = {}\n", schema, "get", "Efforts Log", "k", ["name"])
    line = apply_scaffold("GET_CONFIGS = {}\n", edit).split("\n")[edit["focus"][0]]
    if '"roles"' not in line:
        fails.append(f"focus should land on the roles line, got {line!r}")

    # ---- keys
    if suggest_key("get", "Efforts Log", set()) != "efforts_log_list" or \
            suggest_key("post", "Efforts Log", set()) != "save_efforts_log" or \
            suggest_key("get", "Efforts Log", {"efforts_log_list", "efforts_log_list_2"}) != "efforts_log_list_3":
        fails.append("suggest_key: unexpected names / uniqueness")
    info = scaffold_info("GET_CONFIGS = {}\n", schema, "get", "Efforts Log", apps_root)
    if not info["fields"] or not any(f["picked"] for f in info["fields"]):
        fails.append("scaffold_info: no default-ticked fields")
    names = [d["name"] for d in list_doctypes(schema, "/x/apps/core/core/config/t.py")]
    if names[0] not in schema.doctypes or schema[names[0]].app != "core":
        fails.append(f"doctype picker should list the current app's DocTypes first, got {names[:3]}")

    # ---- every DocType, both kinds
    n = 0
    bad: list[str] = []
    for dt in schema.doctypes:
        for kind in ("get", "post"):
            fields = _picked(schema, dt, kind)
            if not fields:                         # a DocType with no writable column: nothing sensible to scaffold
                continue
            n += 1
            src = insert("%s = {}\n" % ("GET_CONFIGS" if kind == "get" else "POST_CONFIGS"), kind, dt, "k")
            try:
                tree = ast.parse(src)
            except SyntaxError as exc:
                bad.append(f"{kind} {dt}: invalid Python ({exc.msg})")
                continue
            issues = M.analyze_tree(tree, schema)
            if issues:
                bad.append(f"{kind} {dt}: {issues[0].rule_id} {issues[0].message[:90]}")
    print(f"      scaffolded {n} (DocType x kind) combinations across {len(schema.doctypes)} DocTypes")
    fails.extend(bad[:15])
    if len(bad) > 15:
        fails.append(f"... and {len(bad) - 15} more")
    return fails


def _engine_accepts(schema, apps_root, sample_every=12) -> list[str]:
    """On a bench with a site: the engine's own validator must accept a sample of scaffolds."""
    try:
        import frappe
        from core.api_engine.validators import validate_config_structure, validate_post_config_structure
    except Exception:
        print("      (engine validator check skipped: no bench / core app importable)")
        return []
    from doppio.frappe_lint.selftest_config_parity import _site
    bench = os.path.dirname(apps_root)
    site = _site(bench)
    if not site:
        print("      (engine validator check skipped: no site)")
        return []
    frappe.init(site=site, sites_path=os.path.join(bench, "sites"))
    frappe.connect()
    fails, checked = [], 0
    try:
        for i, dt in enumerate(sorted(schema.doctypes)):
            if i % sample_every:
                continue
            if not frappe.db.exists("DocType", dt):     # JSON on disk, but not installed on this site
                continue
            for kind, validator in (("get", validate_config_structure), ("post", validate_post_config_structure)):
                fields = _picked(schema, dt, kind)
                if not fields:
                    continue
                text = build_entry(schema, dt, kind, "k", fields).rstrip(",")
                cfg = ast.literal_eval("{" + text + "}")["k"]
                try:
                    res = validator("k", cfg)
                except Exception as exc:
                    res = {"valid": False, "errors": [repr(exc)]}
                finally:
                    frappe.local.message_log = []
                checked += 1
                if not res["valid"]:
                    fails.append(f"engine rejects the {kind} scaffold for {dt}: {res['errors'][:2]}")
    finally:
        frappe.destroy()
    print(f"      engine validator accepted {checked - len(fails)} of {checked} sampled scaffolds")
    return fails


def main(apps_root: str | None = None) -> int:
    from doppio.frappe_lint.cli import get_bench_apps_root
    apps_root = apps_root or get_bench_apps_root()
    if not apps_root:
        print("[skip] scaffold: needs a real bench for the DocType schema")
        return 0
    schema = SchemaIndex.build(apps_root)
    fails = run(schema, apps_root) + _engine_accepts(schema, apps_root)
    if fails:
        print(f"[FAIL] scaffold: {len(fails)} failure(s)")
        for f in fails[:20]:
            print(f"   - {f}")
        return 1
    print("[ok] scaffold: every DocType scaffolds cleanly (GET + POST), insertion keeps files intact")
    return 0


if __name__ == "__main__":
    sys.exit(main())
