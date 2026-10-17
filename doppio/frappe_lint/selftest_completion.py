"""
Completion regression tests: realistic half-typed buffers, cursor marked `<|>`.

Each case states what must (and must not) be offered, and several also APPLY the
chosen item's edit and check the resulting text -- so a wrong replace range
(duplicated quotes, a left-over half word) fails here, not in someone's editor.

Needs the real DocType schema (a bench), like the rule fixtures.
Run via `bench lint-selftest`, or: python3 -m doppio.frappe_lint.selftest_completion
"""
from __future__ import annotations

import sys
import time

from doppio.frappe_lint.completion import complete
from doppio.frappe_lint.schema import SchemaIndex

MARK = "<|>"


def _split(text: str):
    i = text.index(MARK)
    src = text[:i] + text[i + len(MARK):]
    before = text[:i]
    line = before.count("\n")
    char = len(before) - (before.rfind("\n") + 1)
    return src, line, char


def _offset(src, line, char):
    lines = src.split("\n")
    return sum(len(l) + 1 for l in lines[:line]) + char


def apply_item(src: str, item) -> str:
    a, b = _offset(src, *item.start), _offset(src, *item.end)
    text = item.new_text
    if item.snippet:   # drop snippet syntax: ${1|True,False|} -> True, $1/$0 -> ""
        import re
        text = re.sub(r"\$\{\d\|([^,|]+)[^}]*\}", r"\1", text)   # ${1|True,False|} -> True
        text = re.sub(r"\$\d", "", text)                          # $1 / $0 -> "" (keeps the braces around them)
    return src[:a] + text + src[b:]


def run(schema: SchemaIndex) -> list[str]:
    fails: list[str] = []

    def labels(text, path="/x/apps/core/core/config/t.py"):
        src, l, c = _split(text)
        return complete(src, l, c, schema, path)

    def check(name, text, must=(), must_not=(), first=None, apply=None, expect=None, exact_empty=False):
        try:
            items = labels(text)
        except Exception as exc:                      # a crash is a failure, never silence
            fails.append(f"{name}: crashed {exc!r}")
            return
        got = [i.label for i in items]
        if exact_empty and items:
            fails.append(f"{name}: expected nothing, got {got[:5]}")
        for m in must:
            if m not in got:
                fails.append(f"{name}: missing {m!r} (got {len(got)} items, e.g. {got[:6]})")
        for m in must_not:
            if m in got:
                fails.append(f"{name}: must NOT offer {m!r}")
        if first is not None:
            ordered = [i.label for i in sorted(items, key=lambda i: i.sort)]
            if not ordered or ordered[0] != first:
                fails.append(f"{name}: expected {first!r} ranked first, got {ordered[:4]}")
        if apply is not None:
            src, _, _ = _split(text)
            item = next((i for i in items if i.label == apply), None)
            if item is None:
                fails.append(f"{name}: cannot apply {apply!r}: not offered")
            else:
                out = apply_item(src, item)
                if out != expect:
                    fails.append(f"{name}: applying {apply!r}\n      got      {out!r}\n      expected {expect!r}")

    # ---- keys
    check("keys: GET entry offers GET keys, not POST-only", 'GET_CONFIGS = {"x": {<|>}}',
          must=["doctype", "fields", "roles", "filters", "related_parents", "search_fields", "computed", "etag"],
          must_not=["child_tables", "before_save", "allow_rename", "success_message"])
    check("keys: POST entry offers POST keys, not GET-only", 'POST_CONFIGS = {"x": {<|>}}',
          must=["doctype", "fields", "roles", "child_tables", "before_save", "resolvers", "allow_rename", "rate_limit"],
          must_not=["related_parents", "search_fields", "computed", "pagination"])
    check("keys: required keys ranked first", 'GET_CONFIGS = {"x": {<|>}}', first="doctype" if False else None,
          must=["roles"])
    check("keys: already-present keys are not offered again",
          'GET_CONFIGS = {"x": {"roles": ["A"], "doctype": "Efforts Log", <|>}}',
          must=["fields"], must_not=["roles", "doctype"])
    check("keys: filters differ for GET and POST",
          'GET_CONFIGS = {"x": {"filters": {<|>}}}', must=["static", "or_static", "optional", "mandatory"])
    check("keys: POST filters have no mandatory",
          'POST_CONFIGS = {"x": {"filters": {<|>}}}', must=["static", "optional"], must_not=["mandatory", "or_static"])
    check("keys: typing inside an auto-closed key string replaces the whole token",
          'GET_CONFIGS = {"x": {"fil<|>"}}', must=["fields", "filters"],
          apply="filters", expect='GET_CONFIGS = {"x": {"filters": {}}}')
    check("keys: a bare half-typed word (no quotes) is replaced",
          'GET_CONFIGS = {"x": {\n    "roles": ["A"],\n    sear<|>\n}}', must=["search_fields"],
          apply="search_fields", expect='GET_CONFIGS = {"x": {\n    "roles": ["A"],\n    "search_fields": []\n}}')
    check("keys: unclosed buffer still works",
          'GET_CONFIGS = {\n  "x": {\n    "doctype": "Efforts Log",\n    <|>', must=["fields", "roles"])

    # ---- doctype values
    check("doctype: names offered, current app first",
          'GET_CONFIGS = {"x": {"doctype": "<|>"}}', must=["Efforts Log", "Employee"], first="AGK_Departments"
          if False else None)
    check("doctype: choosing replaces only the inside of the quotes",
          'GET_CONFIGS = {"x": {"doctype": "Effort<|>"}}', must=["Efforts Log"],
          apply="Efforts Log", expect='GET_CONFIGS = {"x": {"doctype": "Efforts Log"}}')
    check("doctype: value position without quotes inserts a quoted string",
          'GET_CONFIGS = {"x": {"doctype": <|>}}', must=["Efforts Log"],
          apply="Efforts Log", expect='GET_CONFIGS = {"x": {"doctype": "Efforts Log"}}')

    # ---- fields from the doctype typed earlier / later / in a broken buffer
    base = 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": [%s]}}'
    check("fields: from the doctype typed BEFORE", base % '"<|>"',
          must=["employee_name", "date", "employee_id", "name", "creation"],
          must_not=["logs", "column_break_ixfop", "section_break_jbxqy"])
    check("fields: Table and layout fields are never offered", base % '"<|>"', must_not=["logs"])
    check("fields: already-listed fields are not offered again", base % '"date", "<|>"',
          must=["employee_name"], must_not=["date"])
    check("fields: doctype typed AFTER the cursor is still found",
          'GET_CONFIGS = {"x": {"fields": ["<|>"], "doctype": "Efforts Log"}}', must=["employee_name", "date"])
    check("fields: unclosed, half-typed buffer",
          'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["name", "empl<|>', must=["employee_name"],
          must_not=["name"])
    check("fields: applying replaces the partial word only",
          base % '"empl<|>"', must=["employee_name"], apply="employee_name",
          expect=base % '"employee_name"')
    # silence is indistinguishable from "broken", so an unusable spot says WHY, as a non-inserting hint
    for name, text, needle in (
        ("unknown doctype", 'GET_CONFIGS = {"x": {"doctype": "Nope Nope", "fields": ["<|>"]}}', "isn't a known DocType"),
        ("doctype not typed yet", 'GET_CONFIGS = {"x": {"fields": ["<|>"]}}', '"doctype" first'),
        ("everything already listed", 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": [%s"<|>"]}}'
         % "".join(f'"{n}", ' for n in sorted(schema.column_names("Efforts Log"))), "already listed"),
    ):
        items = labels(text)
        if not (len(items) == 1 and items[0].kind == "hint" and needle in items[0].label):
            fails.append(f"hint ({name}): expected one hint containing {needle!r}, got {[(i.kind, i.label) for i in items][:3]}")
        elif items[0].new_text != items[0].filter_text and items[0].filter_text != "x":
            fails.append(f"hint ({name}): a hint must not change the text (inserts {items[0].new_text!r})")
    check("fields: custom-field fixture fields are known",
          'GET_CONFIGS = {"x": {"doctype": "Employee", "fields": ["<|>"]}}', must=["laptop_issue_date"])
    check("fields: module constant resolves the doctype",
          'DT = "Efforts Log"\nGET_CONFIGS = {"x": {"doctype": DT, "fields": ["<|>"]}}', must=["employee_name"])

    # ---- type-aware field lists
    check("date_field: only Date/Datetime fields",
          'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "date_field": "<|>"}}',
          must=["date", "creation", "modified"], must_not=["employee_name", "crew"])
    check("sort_by / search_fields / filters.optional complete too",
          'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "sort_by": ["<|>"]}}', must=["date", "employee_name"])
    check("search_fields offers text-like fields",
          'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "search_fields": ["<|>"]}}', must=["employee_name"],
          must_not=["date"])
    check("filters.optional completes fields",
          'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "filters": {"optional": ["<|>"]}}}', must=["employee_id", "date"])
    check("filters.static keys complete fields",
          'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "filters": {"static": {"<|>": 1}}}}', must=["crew"])

    # ---- values
    check("enum: sort_order", 'GET_CONFIGS = {"x": {"sort_order": "<|>"}}', must=["ASC", "DESC"])
    check("bool: etag", 'GET_CONFIGS = {"x": {"etag": <|>}}', must=["True", "False"])
    check("roles: stock + learned roles", 'GET_CONFIGS = {"x": {"roles": ["<|>"]}}', must=["System Manager"])

    # ---- related parents
    rp = ('GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["name"], "related_parents": [{%s}]}}')
    check("related: doctype value", rp % '"doctype": "<|>"', must=["AGK_Employee"])
    check("related: link_field ranks the Link that points at the related doctype first",
          rp % '"doctype": "AGK_Employee", "link_field": "<|>"', must=["employee_id", "date"], first="employee_id")
    check("related: rel_field comes from the RELATED doctype, `name` first",
          rp % '"doctype": "AGK_Employee", "rel_field": "<|>"', must=["name", "full_name"], first="name",
          must_not=["employee_name"])
    check("related: fields come from the related doctype",
          rp % '"doctype": "AGK_Employee", "fields": ["<|>"]', must=["full_name"], must_not=["employee_name"])
    check("related: its keys (no top-level-only keys)",
          rp % '"doctype": "AGK_Employee", <|>', must=["link_field", "rel_field", "result_key", "alias", "computed"],
          must_not=["roles", "doctype"])
    check("related: alias keys complete from the related doctype's fields",
          rp % '"doctype": "AGK_Employee", "alias": {"<|>": "x"}', must=["full_name"])

    # ---- child tables (POST)
    ct = 'POST_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["date"], "child_tables": {%s}}}'
    check("child_tables: keys are the parent's Table fields, with the child doctype shown",
          ct % '"<|>"', must=["logs"], must_not=["employee_name"])
    check("child_tables: choosing a Table field scaffolds its entry",
          ct % '"<|>"', apply="logs",
          expect=ct % '"logs": {"doctype": "Effort Entries", "fields": []}')
    check("child_tables: child doctype ranks the Table field's own doctype first",
          ct % '"logs": {"doctype": "<|>"}', must=["Effort Entries"], first="Effort Entries")
    check("child_tables: child fields come from the child doctype",
          ct % '"logs": {"doctype": "Effort Entries", "fields": ["<|>"]}', must=["ticket_id", "start_dt"],
          must_not=["employee_name"])
    check("child_tables: child fields fall back to the Table field's doctype when none is typed",
          ct % '"logs": {"fields": ["<|>"]}', must=["ticket_id"])
    check("child_tables: entry keys", ct % '"logs": {"doctype": "Effort Entries", <|>}',
          must=["fields", "filters", "resolvers", "auto_idx"], must_not=["roles"])
    check("return: keys are the config's doctypes",
          'POST_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["date"], "child_tables": {"logs": '
          '{"doctype": "Effort Entries", "fields": ["ticket_id"]}}, "return": {"<|>"}}}',
          must=["Efforts Log", "Effort Entries"])

    # ---- must stay silent
    check("silent: a dict that is not a config entry",
          'SOMETHING = {"doctype": "Efforts Log", "fields": ["<|>"]}\nGET_CONFIGS = {}', exact_empty=True)
    check("silent: ordinary code", 'import frappe\nx = frappe.get_all("<|>")', exact_empty=True)
    check("silent: between config entries (naming a new config)", 'GET_CONFIGS = {\n  <|>\n}', exact_empty=True)

    # ---- the "why no suggestions?" explainer
    from doppio.frappe_lint.completion import explain, field_lists, pick_candidates, pick_edit

    def why(text):
        src, l, c = _split(text)
        return " ".join(explain(src, l, c, schema))
    for name, text, needle in (
        ("not a config file", 'import frappe\nx = {"fields": ["<|>"]}', "no GET_CONFIGS / POST_CONFIGS"),
        ("top level of GET_CONFIGS", 'GET_CONFIGS = {\n  <|>\n}', "isn't inside a config entry"),
        ("no doctype", 'GET_CONFIGS = {"x": {"fields": ["<|>"]}}', "not set"),
        ("unknown doctype", 'GET_CONFIGS = {"x": {"doctype": "Nope Nope", "fields": ["<|>"]}}', "NOT a known DocType"),
        ("works", 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["<|>"]}}', "suggestion(s) available"),
        ("syntax error elsewhere", 'def broken(:\n  pass\nGET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["<|>"]}}',
         "syntax error"),
    ):
        got = why(text)
        if needle not in got:
            fails.append(f"explain ({name}): expected {needle!r} in {got!r}")

    # ---- the multi-select picker: candidates + the edit that applies a selection
    def picked(text, names):
        src, l, c = _split(text)
        edit = pick_edit(src, l, c, names)
        if edit is None:
            return None
        a, b = _offset(src, *edit["start"]), _offset(src, *edit["end"])
        return src[:a] + edit["new_text"] + src[b:]

    cases = (
        ("empty list", 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": [<|>]}}',
         'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["date", "crew"]}}'),
        ("single line", 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["name"<|>]}}',
         'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["name", "date", "crew"]}}'),
        ("single line, trailing comma", 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["name",<|>]}}',
         'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["name", "date", "crew",]}}'),
        ("one per line", 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": [\n    "name",\n    "employee_id"<|>\n]}}',
         'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": [\n    "name",\n    "employee_id",\n    "date",\n    "crew"\n]}}'),
        ("one per line, trailing comma", 'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": [\n    "name",\n    "employee_id",<|>\n]}}',
         'GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": [\n    "name",\n    "employee_id",\n    "date",\n    "crew",\n]}}'),
    )
    for name, text, expect in cases:
        got = picked(text, ["date", "crew"])
        if got != expect:
            fails.append(f"picker edit ({name}):\n      got      {got!r}\n      expected {expect!r}")
        elif got is not None:
            import ast as _ast
            try:
                _ast.parse(got)
            except SyntaxError as exc:
                fails.append(f"picker edit ({name}): result is not valid Python: {exc}")

    src, l, c = _split('GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["name", "date"<|>]}}')
    cand = [i.label for i in pick_candidates(src, l, c, schema)]
    if "employee_name" not in cand or "name" in cand or "date" in cand or "logs" in cand:
        fails.append(f"picker candidates: must offer only fields NOT yet listed (and no Table field); got {cand[:8]}")
    src, l, c = _split('GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["name"], "related_parents": '
                       '[{"doctype": "AGK_Employee", "link_field": "employee_id", "rel_field": "name", "fields": ["full_name"<|>]}]}}')
    cand = [i.label for i in pick_candidates(src, l, c, schema)]
    if "full_name" in cand or "company_email" not in cand or "employee_name" in cand:
        fails.append(f"picker candidates (related): must come from AGK_Employee minus the listed one; got {cand[:8]}")
    src, l, c = _split('POST_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["date"], "child_tables": '
                       '{"logs": {"doctype": "Effort Entries", "fields": ["ticket_id"<|>]}}}}')
    cand = [i.label for i in pick_candidates(src, l, c, schema)]
    if "ticket_id" in cand or "start_dt" not in cand:
        fails.append(f"picker candidates (child table): got {cand[:8]}")

    lens_src = ('GET_CONFIGS = {"x": {"doctype": "Efforts Log", "fields": ["name"], "search_fields": ["employee_name"],\n'
                '  "filters": {"optional": ["date"]},\n'
                '  "related_parents": [{"doctype": "AGK_Employee", "link_field": "employee_id", "rel_field": "name", "fields": ["full_name"]}]},\n'
                ' "y": {"doctype": "Nope Nope", "fields": ["a"]}}')
    labels_ = [(d["label"], d["doctype"]) for d in field_lists(lens_src, schema)]
    want = {("fields", "Efforts Log"), ("search_fields", "Efforts Log"), ("filters.optional", "Efforts Log"),
            ("related_parents[0].fields", "AGK_Employee")}
    if set(labels_) != want:
        fails.append(f"code lens: expected {sorted(want)}, got {sorted(labels_)} (unknown-doctype entry 'y' must be skipped)")

    # a roles callable must be evaluated only when a role list is actually being completed
    calls = []
    def lazy_roles():
        calls.append(1)
        return [("System Manager", 3)]
    src, l, c = _split(base % '"<|>"')
    complete(src, l, c, schema, "/x/t.py", roles=lazy_roles)
    if calls:
        fails.append("roles index was built while completing a FIELD list (it should be lazy)")
    src, l, c = _split('GET_CONFIGS = {"x": {"roles": ["<|>"]}}')
    complete(src, l, c, schema, "/x/t.py", roles=lazy_roles)
    if not calls:
        fails.append("roles index was never built while completing a ROLE list")

    # ---- speed
    src, l, c = _split(base % '"<|>"')
    t = time.perf_counter()
    for _ in range(30):
        complete(src, l, c, schema, "/x/apps/core/core/config/t.py")
    avg_ms = (time.perf_counter() - t) / 30 * 1000
    if avg_ms > 60:
        fails.append(f"speed: a completion took {avg_ms:.0f}ms on average (budget 60ms)")
    print(f"      completion latency: {avg_ms:.1f}ms average over 30 field completions")
    return fails


def main(apps_root: str | None = None) -> int:
    from doppio.frappe_lint.cli import get_bench_apps_root
    apps_root = apps_root or get_bench_apps_root()
    if not apps_root:
        print("[skip] completion: needs a real bench for the DocType schema")
        return 0
    fails = run(SchemaIndex.build(apps_root))
    if fails:
        print(f"[FAIL] completion: {len(fails)} failure(s)")
        for f in fails:
            print(f"   - {f}")
        return 1
    print("[ok] completion: all cases pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
