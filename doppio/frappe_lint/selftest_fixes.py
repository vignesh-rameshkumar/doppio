"""
Quick-fix regression tests.

  1. Hand-written before/after cases, one per kind of fix, comparing the exact resulting text
     (quote style kept, commas and whole lines removed cleanly, trailing comments preserved).
  2. A property test over EVERY fix the linter can generate -- on the rule fixtures and on all the
     real configs in the bench. Applying a single fix must (a) leave valid Python, (b) remove the
     finding it was offered for, (c) introduce no new finding (except "add a missing key", which
     knowingly leaves an empty value for you to fill in).

Needs the real DocType schema (a bench), like the rule fixtures.
Run via `bench lint-selftest`, or: python3 -m doppio.frappe_lint.selftest_fixes
"""
from __future__ import annotations

import ast
import glob
import os
import sys
from collections import Counter

from doppio.frappe_lint import config_model as M
from doppio.frappe_lint.fixes import all_fixes, apply_fix, fixes_for_diagnostic, fixes_in_range
from doppio.frappe_lint.schema import SchemaIndex

ENTRY = 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "roles": ["R"], "fields": ["name"], %s}}'
POST = 'POST_CONFIGS = {"x": {"doctype": "Efforts Log", "roles": ["R"], "fields": ["date"], %s}}'


def _sig(source, schema):
    return Counter((i.rule_id, i.message) for i in M.analyze_tree(ast.parse(source), schema))


def run(schema: SchemaIndex, apps_root: str) -> list[str]:
    fails: list[str] = []

    def fix_titled(source, title_part, schema=schema):
        found = [(i, f) for i, f in all_fixes(source, schema) if title_part in f.title]
        return found

    def case(name, source, title_part, expected):
        found = fix_titled(source, title_part)
        if not found:
            fails.append(f"{name}: no fix titled like {title_part!r}; offered: "
                         f"{[f.title for _, f in all_fixes(source, schema)]}")
            return
        out = apply_fix(source, found[0][1])
        if out != expected:
            fails.append(f"{name}:\n      got      {out!r}\n      expected {expected!r}")

    # ---- replace / rename
    case("typo'd key -> did-you-mean", ENTRY % '"serch_fields": ["name"]', "Change 'serch_fields'",
         ENTRY % '"search_fields": ["name"]')
    case("quote style is kept", ENTRY % "'serch_fields': ['name']", "Change 'serch_fields'",
         ENTRY % "'search_fields': ['name']")
    case("Factory keyword with a 1:1 rename", POST % '"rate_per_minute": 30', "Rename 'rate_per_minute'",
         POST % '"rate_limit": 30')
    case("unknown field in search_fields -> closest field", ENTRY % '"search_fields": ["employee_nme"]',
         "Change 'employee_nme'", ENTRY % '"search_fields": ["employee_name"]')
    case("custom_messages key the engine rejects",
         ENTRY % '"custom_messages": {"sucess": "ok"}', "Change 'sucess'",
         ENTRY % '"custom_messages": {"success": "ok"}')

    # ---- Factory messages -> custom_messages
    case("success_message (GET)", ENTRY % '"success_message": "Loaded"', "Convert 'success_message'",
         ENTRY % '"custom_messages": {"success": "Loaded"}')
    case("success_message (POST) fills created AND updated", POST % '"success_message": "Saved"',
         "Convert 'success_message'", POST % '"custom_messages": {"created": "Saved", "updated": "Saved"}')
    case("error_message (GET)", ENTRY % '"error_message": "Oops"', "Convert 'error_message'",
         ENTRY % '"custom_messages": {"error": "Oops"}')
    case("merges into an existing custom_messages",
         ENTRY % '"custom_messages": {"empty": "None"}, "success_message": "Loaded"', "Convert 'success_message'",
         'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "roles": ["R"], "fields": ["name"], '
         '"custom_messages": {"empty": "None", "success": "Loaded"}}}')

    # ---- removals keep the file tidy
    multi = ('GET_CONFIGS = {\n    "x": {\n        "doctype": "Efforts Log",\n        "roles": ["R"],\n'
             '        "fields": ["name"],\n        "fast_mode": True,\n        "etag": False,\n    },\n}\n')
    case("remove a Factory key that had a line to itself", multi, "Remove 'fast_mode'",
         multi.replace('        "fast_mode": True,\n', ""))
    case("remove a GET-only key from a POST config", POST % '"search_fields": ["x"], "bulk_mode": True',
         "Remove 'search_fields'", POST % '"bulk_mode": True')
    dup = ENTRY % '"search_fields": ["name", "date", "name"]'
    case("remove a duplicate list entry", dup, "Remove the duplicate", ENTRY % '"search_fields": ["name", "date"]')
    case("remove a Table field from `fields`",
         'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "roles": ["R"], "fields": ["name", "logs", "date"]}}',
         "Remove 'logs'", 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "roles": ["R"], "fields": ["name", "date"]}}')

    # ---- literals
    case("1 -> True", ENTRY % '"flat_payload": 1', "Change to True", ENTRY % '"flat_payload": True')
    case('"false" -> False', ENTRY % '"etag": "false"', "Change to False", ENTRY % '"etag": False')
    case('"10" -> 10', ENTRY % '"limit": "10"', "Change to 10", ENTRY % '"limit": 10')
    case("lone string -> list", ENTRY % '"search_fields": "employee_name"', "Wrap in a list",
         ENTRY % '"search_fields": ["employee_name"]')

    # ---- insert / append / move
    case("add missing roles (single-line dict)",
         'POST_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["date"]}}', 'Add "roles"',
         'POST_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["date"], "roles": []}}')
    one_per_line = ('POST_CONFIGS = {\n    "x": {\n        "doctype": "Efforts Log",\n'
                    '        "fields": ["date"],  # what callers may write\n    },\n}\n')
    case("add missing roles (one pair per line, trailing comma + comment kept)", one_per_line, 'Add "roles"',
         one_per_line.replace('"fields": ["date"],  # what callers may write\n',
                              '"fields": ["date"],  # what callers may write\n        "roles": [],\n'))
    no_comma = 'POST_CONFIGS = {\n    "x": {\n        "doctype": "Efforts Log",\n        "fields": ["date"]\n    },\n}\n'
    case("add missing roles (last pair has no trailing comma)", no_comma, 'Add "roles"',
         'POST_CONFIGS = {\n    "x": {\n        "doctype": "Efforts Log",\n        "fields": ["date"],\n        "roles": []\n    },\n}\n')
    case("link_field not selected -> add it to fields",
         'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "roles": ["R"], "fields": ["name"], "related_parents": '
         '[{"doctype": "AGK_Employee", "link_field": "employee_id", "rel_field": "name", "fields": ["full_name"]}]}}',
         "Add 'employee_id' to fields",
         'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "roles": ["R"], "fields": ["name", "employee_id"], "related_parents": '
         '[{"doctype": "AGK_Employee", "link_field": "employee_id", "rel_field": "name", "fields": ["full_name"]}]}}')
    nested = ('GET_CONFIGS = {\n    "x": {\n        "doctype": "Efforts Log",\n        "roles": ["R"],\n'
              '        "fields": ["name"],\n        "filters": {\n            "optional": ["date"],\n'
              '            "limit": 1,\n        },\n    },\n}\n')
    case("a top-level key nested inside `filters` moves up", nested, "Move 'limit'",
         'GET_CONFIGS = {\n    "x": {\n        "doctype": "Efforts Log",\n        "roles": ["R"],\n'
         '        "fields": ["name"],\n        "filters": {\n            "optional": ["date"],\n'
         '        },\n        "limit": 1,\n    },\n}\n')
    case("static filter on a POST config -> update-only", POST % '"filters": {"static": {"crew": "A"}}',
         'Add "allow_create"', POST % '"filters": {"static": {"crew": "A"}}, "allow_create": False')
    case("child_tables doctype must match the Table field's options",
         'POST_CONFIGS = {"x": {"doctype": "Efforts Log", "roles": ["R"], "fields": ["date"], '
         '"child_tables": {"logs": {"doctype": "Effort Entry", "fields": ["ticket_id"]}}}}',
         "Change doctype to 'Effort Entries'",
         'POST_CONFIGS = {"x": {"doctype": "Efforts Log", "roles": ["R"], "fields": ["date"], '
         '"child_tables": {"logs": {"doctype": "Effort Entries", "fields": ["ticket_id"]}}}}')

    # ---- the older CFG001-003 rules (diagnostic range + suggestion supplied by the editor)
    src = 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["name", "employee_nme", "date"]}}'
    col = src.index('"employee_nme"')
    got = fixes_for_diagnostic(src, (0, col), (0, col + len('"employee_nme"')), "FRP-CFG002", "employee_name")
    outs = [apply_fix(src, f) for f in got]
    if outs != [src.replace("employee_nme", "employee_name"), src.replace('"employee_nme", ', "")]:
        fails.append(f"CFG002 replace/remove: got {outs}")

    # ---- property test: every fix, on fixtures and on the real configs
    files = sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "FRP-CFG0*", "bad.py")))
    files += sorted(glob.glob(os.path.join(apps_root, "*", "*", "config", "*.py")))
    checked = 0
    for path in files:
        try:
            src = open(path, encoding="utf-8").read()
            ast.parse(src)
        except (SyntaxError, OSError):
            continue
        before = _sig(src, schema)
        for issue, fix in all_fixes(src, schema):
            checked += 1
            out = apply_fix(src, fix)
            where = f"{os.path.relpath(path, apps_root)}: {fix.title!r}"
            try:
                ast.parse(out)
            except SyntaxError as exc:
                fails.append(f"{where}: result does not parse ({exc.msg}, line {exc.lineno})")
                continue
            after = _sig(out, schema)
            target = (issue.rule_id, issue.message)
            if after[target] >= before[target]:
                fails.append(f"{where}: the finding is still there afterwards ({issue.message[:70]})")
            if (issue.meta or {}).get("fix_kind") != "insert_key":
                new = [s for s in after if after[s] > before[s]]
                if new:
                    fails.append(f"{where}: introduced new finding(s): {[m[:60] for _, m in new][:2]}")
    print(f"      property test: applied {checked} generated fixes one at a time across {len(files)} files")
    return fails


def main(apps_root: str | None = None) -> int:
    from doppio.frappe_lint.cli import get_bench_apps_root
    apps_root = apps_root or get_bench_apps_root()
    if not apps_root:
        print("[skip] quick fixes: needs a real bench for the DocType schema")
        return 0
    fails = run(SchemaIndex.build(apps_root), apps_root)
    if fails:
        print(f"[FAIL] quick fixes: {len(fails)} failure(s)")
        for f in fails[:25]:
            print(f"   - {f}")
        return 1
    print("[ok] quick fixes: all cases pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
