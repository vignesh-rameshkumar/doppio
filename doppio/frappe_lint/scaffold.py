"""
Scaffold: "New config from DocType...".

Pick a DocType, tick the fields, get a working GET_CONFIGS / POST_CONFIGS entry inserted in the
file in the file's own style. Defaults come from what the DocType itself declares:

  GET   fields          -> title field + the list-view fields (`in_list_view`)
        filters.optional-> standard-filter fields, then Link / Select fields
        search_fields   -> the DocType's own `search_fields`, else its title field, else `name` + text fields
        sort_by/order   -> the DocType's own `sort_field` / `sort_order`
  POST  fields          -> required fields + list-view fields, minus read-only / hidden ones
        child_tables    -> one entry per Table field, matched on its first required key field
        return          -> the document name

Guarantees (selftest_scaffold.py checks them on EVERY DocType in the bench, GET and POST):
  * the result parses and the linter finds nothing wrong with it,
  * the engine's own validator accepts it (on a sample, where a bench + site exist),
  * `roles` is a deliberately narrow placeholder (System Manager) with a TODO -- never a guess at
    who should have access.

Pure functions over text + the schema; the LSP layer and the VS Code client only provide the UI.
"""
from __future__ import annotations

import ast
import glob
import json
import os
import re

from doppio.frappe_lint import config_model as M
from doppio.frappe_lint.completion import _app_of
from doppio.frappe_lint.fixes import _Text, append_items
from doppio.frappe_lint.schema import IMPLICIT_FIELDS, LAYOUT_FIELDTYPES, TABLE_FIELDTYPES, SchemaIndex

_CONTAINER = {"get": "GET_CONFIGS", "post": "POST_CONFIGS"}
_NEVER_WRITABLE = {"amended_from"}
_FILTERABLE = {"Link", "Select", "Date", "Datetime", "Check", "Data", "Dynamic Link", "Int"}
_TEXTY = {"Data", "Small Text", "Text", "Read Only", "Select", "Link"}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "config"


def _q(s: str) -> str:
    return json.dumps(s)


# ------------------------------------------------------------------ what the bench already uses
def bench_keys(apps_root: str | None, kind: str) -> set[str]:
    """Config keys of this kind already used anywhere in the bench. The engine keeps the first
    one it loads and silently ignores a later duplicate, so a clash means the new config never runs."""
    keys: set[str] = set()
    if not apps_root:
        return keys
    for path in glob.glob(os.path.join(apps_root, "*", "*", "config", "*.py")):
        try:
            tree = ast.parse(open(path, encoding="utf-8").read())
        except (SyntaxError, OSError, UnicodeDecodeError):
            continue
        keys.update(e.key for e in M.find_entries(tree) if e.kind == kind and e.key)
    return keys


def keys_in_source(source: str, kind: str) -> set[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    return {e.key for e in M.find_entries(tree) if e.kind == kind and e.key}


def suggest_key(kind: str, doctype: str, taken: set[str]) -> str:
    base = f"{slug(doctype)}_list" if kind == "get" else f"save_{slug(doctype)}"
    if base not in taken:
        return base
    n = 2
    while f"{base}_{n}" in taken:
        n += 1
    return f"{base}_{n}"


# ------------------------------------------------------------------ DocType picker
def list_doctypes(schema: SchemaIndex, file_path: str = "") -> list[dict]:
    here = _app_of(file_path)
    rows = [{"name": n, "app": i.app, "child": i.is_child_table, "fields": len(i.fields)}
            for n, i in schema.doctypes.items()]
    rows.sort(key=lambda r: (0 if r["app"] == here else 1 if r["app"] in ("frappe", "erpnext", "hrms") else 2,
                             r["child"], r["name"].lower()))
    return rows


# ------------------------------------------------------------------ field choices
def _column_fields(schema: SchemaIndex, doctype: str) -> list:
    """Declared fields that are real columns, in the DocType's own order."""
    info = schema[doctype]
    return [m for m in info.meta.values() if m.has_column]


def default_fields(schema: SchemaIndex, doctype: str, kind: str) -> list[dict]:
    """[{name, detail, picked}] -- the candidates for the multi-select, with the defaults ticked."""
    info = schema[doctype]
    cols = _column_fields(schema, doctype)
    out, picked, seen = [], [], set()

    def add(name, detail, tick):
        if name in seen:
            return
        seen.add(name)
        out.append({"name": name, "detail": detail, "picked": tick})

    if kind == "get":
        if info.is_child_table:
            add("parent", "Data · the parent document (needed to join back to it)", True)
        add("name", "Data · ID", True)
        if info.title_field and info.title_field in info.meta:
            add(info.title_field, f"{info.meta[info.title_field].fieldtype} · title field", True)
        listed = [m for m in cols if m.in_list_view]
        for m in listed[:10]:
            add(m.fieldname, f"{m.fieldtype} · list view", True)
        if not listed and not info.title_field:                # the DocType declares no list view at all: first few fields
            for m in cols[:8]:
                add(m.fieldname, m.fieldtype, True)
        for m in cols:
            add(m.fieldname, m.fieldtype + (" · " + m.label if m.label else ""), False)
        for implicit in ("creation", "modified", "owner"):
            add(implicit, "system field", False)
    else:
        writable = [m for m in cols if not m.read_only and not m.hidden and m.fieldname not in _NEVER_WRITABLE
                    and m.fieldname not in IMPLICIT_FIELDS]
        for m in writable:
            if m.reqd:
                add(m.fieldname, f"{m.fieldtype} · required", True)
        for m in writable:
            if m.in_list_view:
                add(m.fieldname, f"{m.fieldtype} · list view", len([o for o in out if o["picked"]]) < 12)
        if not any(o["picked"] for o in out):
            for m in writable[:6]:
                add(m.fieldname, m.fieldtype, True)
        for m in writable:
            add(m.fieldname, m.fieldtype + (" · " + m.label if m.label else ""), False)
    return out


# ------------------------------------------------------------------ rendering
def _list(items: list[str], indent: str, width: int = 100) -> str:
    one = "[" + ", ".join(_q(i) for i in items) + "]"
    if len(indent) + len(one) + 20 <= width or len(items) <= 2:
        return one
    inner = indent + "    "
    return "[\n" + "".join(f"{inner}{_q(i)},\n" for i in items) + indent + "]"


def _filters_optional(schema: SchemaIndex, doctype: str, chosen: list[str]) -> list[str]:
    info = schema[doctype]
    cols = _column_fields(schema, doctype)
    ordered = [m.fieldname for m in cols if m.in_standard_filter and m.fieldtype in _FILTERABLE]
    ordered += [m.fieldname for m in cols if m.fieldtype in ("Link", "Select") and m.fieldname in chosen]
    ordered += [m.fieldname for m in cols if m.fieldtype in ("Link", "Select", "Date")]
    out = []
    for n in ordered:
        if n not in out and n not in ("amended_from",):
            out.append(n)
    return out[:6]


def _search_fields(schema: SchemaIndex, doctype: str, chosen: list[str]) -> list[str]:
    info = schema[doctype]
    columns = schema.column_names(doctype)
    own = [f for f in info.search_fields if f in columns]
    out = ["name"] + own if own else ["name"] + ([info.title_field] if info.title_field in columns else [])
    if len(out) < 2:
        # the DocType declares no search fields: use its text columns, name-like ones first
        # (employee_name, title, subject...), chosen fields before the rest.
        text_cols = [m.fieldname for m in _column_fields(schema, doctype)
                     if m.fieldtype in ("Data", "Small Text", "Read Only") and m.fieldname != "name"]
        text_cols.sort(key=lambda n: (0 if re.search(r"name|title|subject", n) else 1, 0 if n in chosen else 1))
        out += text_cols[:2]
    seen = []
    for n in out:
        if n not in seen:
            seen.append(n)
    return seen[:4]


def _child_entry(schema: SchemaIndex, parent_field, child_dt: str, ind: str) -> str | None:
    if child_dt not in schema:
        return None
    info = schema[child_dt]
    writable = [m for m in _column_fields(schema, child_dt)
                if not m.read_only and not m.hidden and m.fieldname not in IMPLICIT_FIELDS]
    pick = [m.fieldname for m in writable if m.reqd or m.in_list_view][:8] or [m.fieldname for m in writable[:5]]
    if not pick:
        return None
    key = next((m.fieldname for m in writable if m.reqd and m.fieldtype in ("Data", "Link", "Select")), None)
    if key and key not in pick:      # the row must be able to supply its own match key
        pick.append(key)
    i1, i2 = ind + "    ", ind + "        "
    lines = [f"{ind}{_q(parent_field)}: {{",
             f"{i1}\"doctype\": {_q(child_dt)},",
             f"{i1}\"fields\": {_list(pick, i1)},"]
    lines.append(f"{i1}\"filters\": {{\"optional\": {_list([key or 'name'], i2)}}},")
    lines.append(f"{ind}}},")
    return "\n".join(lines)


def build_entry(schema: SchemaIndex, doctype: str, kind: str, key: str, fields: list[str]) -> str:
    """The text of one entry, `"key": {...},`, with its own lines indented relative to column 0."""
    i1, i2 = "    ", "        "
    L = [f"{_q(key)}: {{", f"{i1}\"doctype\": {_q(doctype)},",
         f"{i1}\"roles\": [\"System Manager\"],  # TODO: the roles allowed to call this endpoint",
         f"{i1}\"fields\": {_list(fields, i1)},"]
    if kind == "get":
        opt = _filters_optional(schema, doctype, fields)
        if opt:
            L.append(f"{i1}\"filters\": {{\"optional\": {_list(opt, i2)}}},")
        L.append(f"{i1}\"search_fields\": {_list(_search_fields(schema, doctype, fields), i1)},")
        info = schema[doctype]
        cols = schema.column_names(doctype)
        sort = info.sort_field if info.sort_field in cols else "modified"
        L.append(f"{i1}\"sort_by\": [{_q(sort)}],")
        L.append(f"{i1}\"sort_order\": {_q(info.sort_order if info.sort_order in ('ASC', 'DESC') else 'DESC')},")
    else:
        L.append(f"{i1}\"filters\": {{\"optional\": [\"name\"]}},")
        children = []
        for t in schema.table_fields(doctype):
            if t.options:
                c = _child_entry(schema, t.fieldname, t.options, i2)
                if c:
                    children.append(c)
        if children:
            L.append(f"{i1}\"child_tables\": {{")
            L.extend(children)
            L.append(f"{i1}}},")
        L.append(f"{i1}\"return\": {{{_q(doctype)}: [\"name\"]}},")
    L.append("},")
    return "\n".join(L)


# ------------------------------------------------------------------ inserting into a file
def scaffold_edit(source: str, schema: SchemaIndex, kind: str, doctype: str, key: str, fields: list[str]) -> dict:
    """The single edit that adds the entry. Returns {start, end, new_text} (LSP positions), plus
    `focus`: the (line, character) of the new entry's `"roles"` so the editor can put the cursor there."""
    entry = build_entry(schema, doctype, kind, key, fields)
    name = _CONTAINER[kind]
    t = _Text(source)
    container = None
    try:
        tree = ast.parse(source)
        for stmt in tree.body:
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target] if isinstance(stmt, ast.AnnAssign) else []
            if any(isinstance(x, ast.Name) and x.id == name for x in targets) and isinstance(
                    getattr(stmt, "value", None), ast.Dict):
                container = stmt.value
    except SyntaxError:
        raise ValueError("this file has a syntax error; fix it first so the entry can be inserted in the right place")

    def at(off):
        from doppio.frappe_lint.completion import _to_pos
        return list(_to_pos(t.starts, off))

    if container is None:                      # no container yet: add one at the end of the file
        prefix = "" if not source.strip() else ("\n" if source.endswith("\n") else "\n\n") + "\n"
        text = f"{prefix}{name} = {{\n" + "\n".join("    " + ln if ln else ln for ln in entry.split("\n")) + "\n}\n"
        a = len(source)
        return {"start": at(a), "end": at(a), "new_text": text, "focus": _focus(source, text, a)}

    a, b = t.span(container)
    if not container.keys:                     # `{}` (or only comments inside): fill it in
        body = "\n".join("    " + ln if ln else ln for ln in entry.split("\n"))
        return {"start": at(a + 1), "end": at(b - 1), "new_text": "\n" + body + "\n",
                "focus": _focus(source, "\n" + body + "\n", a + 1)}
    last_key = container.keys[-1]
    line = t.lines[last_key.lineno - 1]
    indent = line[:len(line) - len(line.lstrip())]
    text = entry.replace("\n", "\n" + indent)
    sa, sb, new = append_items(t, container, [text])[0]
    if "\n" in new:                            # a blank line between entries, like hand-written files
        new = new.replace("\n" + indent, "\n\n" + indent, 1)
    return {"start": at(sa), "end": at(sb), "new_text": new, "focus": _focus(source, new, sa)}


def _focus(source: str, inserted: str, at_off: int) -> list[int]:
    """(line, character) of the inserted entry's `"roles"` value, 0-based."""
    i = inserted.find('"roles"')
    if i < 0:
        return [0, 0]
    return [source.count("\n", 0, at_off) + inserted.count("\n", 0, i), 0]


def apply_scaffold(source: str, edit: dict) -> str:
    """Apply the edit returned by scaffold_edit (for tests)."""
    from doppio.frappe_lint.completion import _line_starts, _to_offset
    starts = _line_starts(source)
    a = _to_offset(starts, source, *edit["start"])
    b = _to_offset(starts, source, *edit["end"])
    return source[:a] + edit["new_text"] + source[b:]


# ------------------------------------------------------------------ info for the client
def scaffold_info(source: str, schema: SchemaIndex, kind: str, doctype: str, apps_root: str | None) -> dict:
    if doctype not in schema:
        raise ValueError(f"'{doctype}' is not a known DocType")
    local = keys_in_source(source, kind)
    bench = bench_keys(apps_root, kind)
    key = suggest_key(kind, doctype, local | bench)
    has_container = f"{_CONTAINER[kind]}" in source
    return {"suggested_key": key, "taken_here": sorted(local), "taken_in_bench": sorted(bench - local),
            "fields": default_fields(schema, doctype, kind), "has_container": has_container,
            "is_child_table": schema[doctype].is_child_table}


def container_lenses(source: str) -> list[dict]:
    """Where to hang the "New config from DocType..." lens: every module-level
    `GET_CONFIGS = {...}` / `POST_CONFIGS = {...}`. [{line, kind}]"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    out = []
    for stmt in tree.body:
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target] if isinstance(stmt, ast.AnnAssign) else []
        for t in targets:
            if isinstance(t, ast.Name) and t.id in M.CONTAINERS and isinstance(getattr(stmt, "value", None), ast.Dict):
                out.append({"line": stmt.lineno - 1, "kind": M.CONTAINERS[t.id]})
    return out
