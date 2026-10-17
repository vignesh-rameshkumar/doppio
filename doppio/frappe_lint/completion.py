"""
Live completion for API Engine configs -- the editor half of config_model.py.

    complete(source, line, character, schema, ...) -> [CompletionItemData]

A pure function over text + cursor, so it is testable without an editor
(selftest_completion.py) and the LSP handler is a thin wrapper.

How it copes with half-typed code (the buffer almost never parses mid-edit):

  1. Try ast.parse on the buffer as-is. VS Code auto-closes quotes and
     brackets, so this usually just works.
  2. Otherwise REPAIR the text up to the cursor: close the open string, put
     `None` where a value is missing, close the open brackets, then parse.
     Only what is left of the cursor is needed to know *where we are*.
  3. A `"doctype"` typed AFTER the cursor (in the same dict) is lost by
     step 2, so it is recovered by scanning the enclosing dict in the full
     text. That is what makes "suggest fields from the doctype I typed" work
     whichever key comes first.

Everything is skipped (empty result, no noise) unless the cursor sits inside
a recognised GET_CONFIGS / POST_CONFIGS entry (config_model.find_entries).
"""
from __future__ import annotations

import ast
import re
from collections import Counter
from dataclasses import dataclass, field

from doppio.frappe_lint import config_model as M
from doppio.frappe_lint import contract as C
from doppio.frappe_lint.schema import NO_COLUMN_FIELDTYPES, TABLE_FIELDTYPES, SchemaIndex

# Roles that exist in a stock Frappe/ERPNext install. Roles are database rows
# (never on disk), so this plus "roles other configs already use" is the best
# static signal; both are suggestions, never errors.
BUILTIN_ROLES = [
    "System Manager", "Administrator", "All", "Guest", "Desk User", "Employee", "HR Manager", "HR User",
    "Accounts Manager", "Accounts User", "Sales Manager", "Sales User", "Purchase Manager", "Purchase User",
    "Stock Manager", "Stock User", "Projects Manager", "Projects User", "Report Manager", "Website Manager",
]

_TEXT_SEARCHABLE = {"Data", "Link", "Select", "Small Text", "Text", "Long Text", "Read Only", "Int", "Phone",
                    "Dynamic Link", "Text Editor", "Code", "Autocomplete", "Barcode"}
_NOT_SORTABLE = {"Text Editor", "Code", "Long Text", "HTML Editor", "Markdown Editor", "Attach", "Attach Image"}
_DATE_TYPES = {"Date", "Datetime"}


@dataclass
class Item:
    label: str
    kind: str                    # key | field | doctype | function | enum | role | value | table
    detail: str = ""
    documentation: str = ""
    sort: str = "5"
    # replace [start, end) (line, char) with new_text; snippet=True -> LSP snippet syntax
    start: tuple = (0, 0)
    end: tuple = (0, 0)
    new_text: str = ""
    snippet: bool = False
    filter_text: str = ""


# ------------------------------------------------------------------ text scanning
@dataclass
class _Frame:
    ch: str
    has_colon: bool = False
    item_started: bool = False
    last_colon: bool = False


@dataclass
class _Scan:
    frames: list = field(default_factory=list)
    string_quote: str | None = None      # the quote char if the cursor is inside a string
    string_triple: bool = False
    string_start: int | None = None      # offset of the opening quote
    word_start: int | None = None        # start of a bare identifier being typed (not in a string)


def _scan(text: str) -> _Scan:
    """Tiny tolerant lexer over `text` (everything left of the cursor)."""
    sc = _Scan()
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if sc.string_quote is not None:
            q = sc.string_quote
            if c == "\\":
                i += 2
                continue
            if sc.string_triple and text.startswith(q * 3, i):
                sc.string_quote, sc.string_triple, sc.string_start = None, False, None
                i += 3
                continue
            if not sc.string_triple and c == q:
                sc.string_quote, sc.string_start = None, None
            i += 1
            continue
        if c == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c in "\"'":
            if sc.frames:
                sc.frames[-1].item_started, sc.frames[-1].last_colon = True, False
            sc.string_start = i
            sc.string_quote = c
            sc.string_triple = text.startswith(c * 3, i)
            i += 3 if sc.string_triple else 1
            continue
        if c in "{[(":
            if sc.frames:
                sc.frames[-1].item_started, sc.frames[-1].last_colon = True, False
            sc.frames.append(_Frame(c))
        elif c in "}])":
            if sc.frames:
                sc.frames.pop()
            if sc.frames:
                sc.frames[-1].item_started, sc.frames[-1].last_colon = True, False
        elif c == ",":
            if sc.frames:
                f = sc.frames[-1]
                f.has_colon = f.item_started = f.last_colon = False
        elif c == ":":
            if sc.frames:
                sc.frames[-1].has_colon, sc.frames[-1].last_colon = True, True
        elif not c.isspace():
            if sc.frames:
                sc.frames[-1].item_started, sc.frames[-1].last_colon = True, False
        i += 1
    if sc.string_quote is None:
        m = re.search(r"[A-Za-z_][A-Za-z_0-9]*$", text)
        if m and not text[:m.start()].endswith(("\"", "'")):
            sc.word_start = m.start()
    return sc


_CLOSERS = {"{": "}", "[": "]", "(": ")"}


def _repair(prefix: str) -> str:
    """Make the text left of the cursor parseable: drop a bare word being typed,
    close an open string, supply missing dict values, close open brackets."""
    sc = _scan(prefix)
    text = prefix
    if sc.word_start is not None:
        text = prefix[:sc.word_start]
        sc = _scan(text)
    if sc.string_quote is not None:
        text += sc.string_quote * (3 if sc.string_triple else 1)
        frames_state = _scan(text)   # the string now counts as a completed item
        sc_frames = frames_state.frames
    else:
        sc_frames = sc.frames
    out = []
    for f in reversed(sc_frames):
        if f.ch == "{":
            if f.last_colon:
                out.append("None")
            elif f.item_started and not f.has_colon:
                out.append(": None")
        out.append(_CLOSERS[f.ch])
    return text + "".join(out)


# ------------------------------------------------------------------ position helpers
def _line_starts(text: str) -> list[int]:
    starts = [0]
    for m in re.finditer("\n", text):
        starts.append(m.end())
    return starts


def _to_offset(starts, text, line, char) -> int:
    line = min(line, len(starts) - 1)
    return min(starts[line] + char, len(text))


def _to_pos(starts, offset) -> tuple[int, int]:
    import bisect
    ln = bisect.bisect_right(starts, offset) - 1
    return ln, offset - starts[ln]


def _node_span(node, lines):
    """(start_offset-like tuple, end tuple) in (line0, char) using char columns,
    converting ast's UTF-8 byte offsets."""
    def conv(lineno, col):
        text = lines[lineno - 1] if 0 < lineno <= len(lines) else ""
        return (lineno - 1, len(text.encode("utf-8")[:col].decode("utf-8", errors="ignore")))
    return conv(node.lineno, node.col_offset), conv(node.end_lineno, node.end_col_offset)


def _within(pos, span) -> bool:
    return span[0] <= pos <= span[1]


# ------------------------------------------------------------------ cursor context
@dataclass
class Ctx:
    entry: "M.ConfigEntry"
    kind: str
    path: list                    # keys / "[]" markers from the entry dict down to the cursor
    nodes: list                   # nodes[i] = the AST value node at path[i]
    role: str                     # "key" | "value" | "item"
    leaf: ast.AST | None          # the constant under the cursor, if any
    container: ast.AST            # innermost dict or list holding the cursor
    entry_value_present: bool = False   # role=="key": this key already has `: value`


def _is_placeholder(v) -> bool:
    return isinstance(v, ast.Constant) and v.value is None


def _locate(tree, entry, pos, lines) -> Ctx | None:
    path: list = []
    nodes: list = []

    def make(role, leaf, container, present=False):
        return Ctx(entry, entry.kind, list(path), list(nodes), role, leaf, container, present)

    def descend(node):
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if k is None:
                    continue
                ks, ke = _node_span(k, lines)
                vs, ve = _node_span(v, lines)
                name = M._const_str(k)
                if isinstance(k, ast.Constant) and _within(pos, (ks, ke)):
                    return make("key", k, node, present=not _is_placeholder(v))
                if _within(pos, (vs, ve)) or (ke < pos <= ve):
                    if name is not None:
                        path.append(name)
                        nodes.append(v)
                    if isinstance(v, (ast.Dict, ast.List, ast.Tuple)):
                        inner = descend(v)
                        if inner:
                            return inner
                    leaf = v if isinstance(v, (ast.Constant, ast.Name)) else None
                    return make("value", leaf, node)
            return make("key", None, node)
        if isinstance(node, (ast.List, ast.Tuple)):
            for e in node.elts:
                es, ee = _node_span(e, lines)
                if _within(pos, (es, ee)):
                    path.append("[]")
                    nodes.append(e)
                    if isinstance(e, (ast.Dict, ast.List, ast.Tuple)):
                        inner = descend(e)
                        if inner:
                            return inner
                    return make("item", e if isinstance(e, ast.Constant) else None, node)
            path.append("[]")
            nodes.append(node)
            return make("item", None, node)
        return None

    return descend(entry.node)


# ------------------------------------------------------------------ schema along the path
def _step(node: dict, kind: str, step) -> dict | None:
    node = C.resolve(node, kind)
    t = node.get("type")
    if step == "[]":
        return node.get("item")
    if t == "object":
        return (node.get("keys") or {}).get(step)
    if t == "map":
        return node.get("value")
    return None


def _schema_node(contract, kind, path) -> dict | None:
    node = contract["root"]
    for step in path:
        node = _step(node, kind, step)
        if node is None:
            return None
    return C.resolve(node, kind)


def _doctype_in(d: ast.Dict, consts: dict, source: str, lines, starts) -> str | None:
    """The dict's own `doctype`: from the tree when present, else recovered by
    scanning the dict's text in the FULL buffer (the key may sit after the cursor)."""
    _, v = M._dict_get(d, "doctype")
    s = M._const_str(v) if v is not None else None
    if s:
        return s
    if isinstance(v, ast.Name):
        return consts.get(v.id)
    text = lines[d.lineno - 1] if d.lineno - 1 < len(lines) else ""
    char = len(text.encode("utf-8")[:d.col_offset].decode("utf-8", errors="ignore"))
    return _harvest_key(source, _to_offset(starts, source, d.lineno - 1, char), "doctype", consts)


def _harvest_key(source: str, start: int, key: str, consts: dict) -> str | None:
    """Value of `"<key>": "<str>"` found at depth 1 of the dict opening at source[start]."""
    if start >= len(source) or source[start] != "{":
        i = source.find("{", start)
        if i < 0:
            return None
        start = i
    depth, i, n = 0, start, len(source)
    while i < n:
        c = source[i]
        if c in "\"'":
            j = i + 1
            while j < n and source[j] != c:
                j += 2 if source[j] == "\\" else 1
            if depth == 1 and source[i + 1:j] == key:
                m = re.match(r"\s*:\s*(?:([\"'])(.*?)\1|([A-Za-z_]\w*))", source[j + 1:j + 200], re.S)
                if m:
                    return m.group(2) if m.group(2) is not None else consts.get(m.group(3))
            i = j + 1
            continue
        if c in "{[(":
            depth += 1
        elif c in "}])":
            depth -= 1
            if depth == 0:
                return None
        elif c == "#":
            while i < n and source[i] != "\n":
                i += 1
        i += 1
    return None


def _scopes(ctx: Ctx, contract, schema, consts, source, lines, starts) -> list:
    """Doctype in scope at each context level: [root, then one per nested context
    object on the path (related_parents item, child_tables entry)]. Resolved from the
    AST node at each path step, so it doesn't matter how many plain objects
    (filters, the child_tables map itself) sit in between."""
    def dt_of(d, fallback=None):
        return _doctype_in(d, consts, source, lines, starts) or fallback

    scopes = [dt_of(ctx.entry.node)]
    node = contract["root"]
    for i, step in enumerate(ctx.path):
        nxt = _step(node, ctx.kind, step)
        if nxt is None:
            break
        if nxt.get("context_doctype") and isinstance(ctx.nodes[i], ast.Dict):
            fb = None
            if step != "[]" and scopes[0]:      # child_tables["logs"]: the Table field's own child doctype
                meta = schema.field_meta(scopes[0], step)
                fb = meta.options if meta and meta.options else None
            scopes.append(dt_of(ctx.nodes[i], fb))
        node = nxt
    return scopes


# ------------------------------------------------------------------ edit ranges
def _find_string_end(source: str, offset: int, quote: str) -> int | None:
    """Offset of the closing quote on the cursor's own line, or None (not auto-closed)."""
    i = offset
    while i < len(source) and source[i] != "\n":
        if source[i] == "\\":
            i += 2
            continue
        if source[i] == quote:
            return i
        i += 1
    return None


def _edit_range(ctx, sc: _Scan, source, starts, cursor_off, offset):
    """(start, end, in_string). Inside a string only the text between the quotes is
    replaced; otherwise whatever bare word is left of the cursor is."""
    if sc.string_quote is not None and not sc.string_triple and sc.string_start is not None:
        inner_start = sc.string_start + 1
        close = _find_string_end(source, offset, sc.string_quote)
        inner_end = close if close is not None else offset
        return _to_pos(starts, inner_start), _to_pos(starts, inner_end), True
    return _to_pos(starts, cursor_off), _to_pos(starts, offset), False


# ------------------------------------------------------------------ item builders
def _app_of(file_path: str) -> str | None:
    parts = (file_path or "").replace("\\", "/").split("/")
    if "apps" in parts:
        i = parts.index("apps")
        if i + 1 < len(parts):
            return parts[i + 1]
    return None


def _doctype_items(schema: SchemaIndex, file_path: str, prefer: str | None = None, demote_child=False) -> list[Item]:
    here = _app_of(file_path)
    out = []
    for name, info in schema.doctypes.items():
        rank = "0" if info.app == here else "1" if info.app in ("frappe", "erpnext", "hrms") else "2"
        if info.is_child_table and demote_child:
            rank = "3"
        if name == prefer:
            rank = "00"
        detail = f"{info.app}" + (" · child table" if info.is_child_table else "") + f" · {len(info.fields)} fields"
        out.append(Item(name, "doctype", detail, sort=rank + name.lower()))
    return out


def _field_items(schema: SchemaIndex, doctype: str, node: dict, exclude: set, rank_fn=None) -> list[Item]:
    info = schema.get(doctype)
    if info is None:
        return []
    ffilter = node.get("field_filter")
    names = set(info.fields) | {"name", "owner", "creation", "modified", "modified_by", "docstatus", "idx"}
    out = []
    for name in names:
        if name in exclude:
            continue
        meta = schema.field_meta(doctype, name)
        ftype = meta.fieldtype if meta else "Data"
        if ftype in NO_COLUMN_FIELDTYPES:     # layout fields and Table fields are never a column
            continue
        if ffilter == "date" and ftype not in _DATE_TYPES:
            continue
        if ffilter == "searchable" and ftype not in _TEXT_SEARCHABLE:
            continue
        if ffilter == "sortable" and ftype in _NOT_SORTABLE:
            continue
        detail = ftype
        if meta and meta.options and ftype in ("Link", "Dynamic Link"):
            detail += f" → {meta.options}"
        if meta and meta.reqd:
            detail += " · required"
        implicit = name not in info.fields
        rank = "8" if implicit else "5"
        if rank_fn:
            rank = rank_fn(name, meta, rank)
        out.append(Item(name, "field", detail, meta.label if meta else "", sort=rank + name, filter_text=name))
    return out


def _function_items(project) -> list[Item]:
    import os
    if callable(project):      # lazy: building a ProjectIndex costs ~0.6s, only pay it when needed
        project = project()
    if project is None:
        return []
    app = getattr(project, "_root_pkg", "")
    root = getattr(project, "_abs_root", "")
    out = []
    for fpath, funcs in project.module_funcs.items():
        rel = os.path.relpath(fpath, root)
        if rel.startswith(".."):
            continue
        mod = ".".join(p for p in rel[:-3].split(os.sep) if p != "__init__")
        for fname in funcs:
            if fname.startswith("__"):
                continue
            dotted = f"{app}.{mod}.{fname}" if mod else f"{app}.{fname}"
            out.append(Item(dotted, "function", os.path.basename(fpath), sort="5" + dotted))
    return out


def build_roles_index(apps_root: str | None) -> list[tuple[str, int]]:
    """Roles other configs in the bench already use, most-used first, then stock roles."""
    import glob
    import os
    counts: Counter = Counter()
    if apps_root:
        for path in glob.glob(os.path.join(apps_root, "*", "*", "config", "*.py")):
            try:
                tree = ast.parse(open(path, encoding="utf-8").read())
            except (SyntaxError, OSError, UnicodeDecodeError):
                continue
            for entry in M.find_entries(tree):
                _, r = M._dict_get(entry.node, "roles")
                for s in M._literal_str_list(r) or []:
                    counts[s] += 1
    ordered = counts.most_common()
    seen = {r for r, _ in ordered}
    return ordered + [(r, 0) for r in BUILTIN_ROLES if r not in seen]


_SKELETON = {"str": '"$1"', "bool": "${1|True,False|}", "int": "$1", "list": "[$0]", "object": "{$0}",
             "map": "{$0}", "str_or_list": '"$1"', "args": "[$0]", "any": "$1"}


def _key_item(name, kn, ctx: Ctx, container, start, end, in_string, lines) -> Item:
    t = kn.get("type", "any")
    required = any(r["key"] == name for r in container.get("required", []) or [])
    detail = t + (" · required" if required else "") + (" · legacy" if kn.get("legacy") else "")
    if "default" in kn:
        detail += " · default " + {True: "true", False: "false"}.get(kn["default"], repr(kn["default"]))
    doc = kn.get("description", "") + (f"\n\nDocs: {kn['doc']}" if kn.get("doc") else "")
    sort = ("0" if required else "9" if kn.get("legacy") else "5") + name
    if ctx.entry_value_present:
        new_text, snippet = f'"{name}"', False
    else:
        new_text, snippet = f'"{name}": {_SKELETON.get(t, "$1")}', True
    it = Item(name, "key", detail, doc, sort, start, end, new_text, snippet, filter_text=name)
    if in_string:   # cursor is inside `"na|"`: replace the whole token including both quotes
        it.start = (start[0], max(0, start[1] - 1))
        line = lines[end[0]] if end[0] < len(lines) else ""
        it.end = (end[0], end[1] + 1 if end[1] < len(line) and line[end[1]] in "\"'" else end[1])
    return it


# ------------------------------------------------------------------ analysis (shared by complete / explain / picker)
@dataclass
class Analysis:
    reason: str = ""                 # set when there is nothing to complete -- the answer to "why no suggestions?"
    ctx: "Ctx | None" = None
    kind: str = "get"
    scopes: list = field(default_factory=list)
    start: tuple = (0, 0)
    end: tuple = (0, 0)
    in_string: bool = False
    consts: dict = field(default_factory=dict)
    source: str = ""
    src_lines: list = field(default_factory=list)
    starts: list = field(default_factory=list)
    partial: str = ""                # the text already typed for the thing being completed


def _analyze(source: str, line: int, character: int, schema: SchemaIndex, contract: dict) -> Analysis:
    if "GET_CONFIGS" not in source and "POST_CONFIGS" not in source:
        return Analysis(reason="this file has no GET_CONFIGS / POST_CONFIGS, so there is no API Engine config here")
    starts = _line_starts(source)
    offset = _to_offset(starts, source, line, character)
    sc = _scan(source[:offset])

    tree, text = None, source
    cur = _to_pos(starts, offset)
    try:
        if sc.word_start is not None:
            raise SyntaxError   # a bare word under the cursor isn't a valid dict item: repair drops it
        tree = ast.parse(source)
        # `{"fil"}` (a key typed without its value yet) parses, but as a SET, not a dict
        src_lines0 = source.splitlines()
        for n in ast.walk(tree):
            if isinstance(n, ast.Set) and _within(cur, _node_span(n, src_lines0)):
                raise SyntaxError
    except SyntaxError:
        text = _repair(source[:offset])
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            return Analysis(reason=f"the file has a syntax error before the cursor that can't be repaired "
                                   f"(line {exc.lineno}: {exc.msg}); fix it and suggestions come back")

    cursor_off = sc.word_start if sc.word_start is not None else offset
    lines = text.splitlines()
    src_lines = source.splitlines()
    pos = _to_pos(starts, cursor_off)

    entry = None
    for e in M.find_entries(tree):
        s_, en = _node_span(e.node, lines)
        if _within(pos, (s_, en)):
            entry = e
    if entry is None:
        return Analysis(reason="the cursor isn't inside a config entry: put it between the braces of one entry, "
                               "e.g. {\"my_key\": { | }} (not at the top level of GET_CONFIGS itself)")
    ctx = _locate(tree, entry, pos, lines)
    if ctx is None:
        return Analysis(reason="the cursor is inside a config entry but not in a place that takes a key or a value")

    consts = M.module_constants(tree)
    start, end, in_string = _edit_range(ctx, sc, source, starts, cursor_off, offset)
    scopes = _scopes(ctx, contract, schema, consts, source, src_lines, starts)
    partial = source[_to_offset(starts, source, *start):offset] if start <= end else ""
    return Analysis("", ctx, ctx.kind, scopes, start, end, in_string, consts, source, src_lines, starts, partial)


def _hint(an: Analysis, text: str) -> list:
    """A visible, non-inserting item: silence is indistinguishable from 'broken'."""
    return [Item("⚠ " + text, "hint", "frappe-lint", sort="!", start=an.start, end=an.end,
                 new_text=an.partial, filter_text=an.partial or "x")]


def _items(an: Analysis, schema: SchemaIndex, contract: dict, file_path: str, project, roles, picker: bool) -> list:
    ctx, kind = an.ctx, an.kind
    start, end, in_string = an.start, an.end, an.in_string
    src_lines, source, starts, consts = an.src_lines, an.source, an.starts, an.consts
    scopes = an.scopes
    self_doctype = scopes[-1]
    parent_doctype = scopes[-2] if len(scopes) > 1 else None
    root_doctype = scopes[0]
    items: list[Item] = []

    def put(it: Item):
        it.start, it.end = start, end
        it.new_text = it.new_text or (it.label if in_string else f'"{it.label}"')
        items.append(it)

    def doctype_problem(dt, what="doctype"):
        if not dt:
            return _hint(an, f'type this entry\'s "{what}" first, then its fields are suggested here')
        if dt not in schema:
            near = C.nearest_known_key(dt, schema.doctypes.keys())
            return _hint(an, f"{what} '{dt}' isn't a known DocType" + (f" (did you mean '{near}'?)" if near else ""))
        return None

    # ---- a key position
    if ctx.role == "key":
        container = _schema_node(contract, kind, ctx.path)
        if container is None:
            return []
        existing = {M._const_str(k) for k in ctx.container.keys if k is not None and k is not ctx.leaf}
        t = container.get("type")
        if t == "object":
            for name, kn in (container.get("keys") or {}).items():
                if name in existing or not C.applies_to(kn, kind) or kn.get("internal"):
                    continue
                items.append(_key_item(name, kn, ctx, container, start, end, in_string, src_lines))
        elif t == "map":
            kk = container.get("key_kind")
            if kk == "field":
                problem = doctype_problem(self_doctype)
                if problem:
                    return problem
                allowed = None
                sib = container.get("restrict_to_sibling")
                if sib:                                     # alias: only fields the entry already lists
                    owner = ctx.nodes[-2] if len(ctx.nodes) >= 2 else ctx.entry.node
                    _, lst = M._dict_get(owner, sib) if isinstance(owner, ast.Dict) else (None, None)
                    if lst is None or (isinstance(lst, (ast.List, ast.Tuple)) and not lst.elts):
                        return _hint(an, f'list the fields in "{sib}" first -- an alias can only rename a field '
                                         f'that is in that list')
                    allowed = M._literal_str_list(lst)      # None = built dynamically: can't narrow
                    if allowed is not None and not [a for a in allowed if a not in existing]:
                        return _hint(an, f'every field in "{sib}" already has an alias')
                for it in _field_items(schema, self_doctype, container, existing):
                    if allowed is None or it.label in allowed:
                        put(it)
                if allowed is not None and not items:
                    return _hint(an, f'none of the fields in "{sib}" can take an alias here')
            elif kk == "table_field":
                problem = doctype_problem(root_doctype)
                if problem:
                    return problem
                for m in schema.table_fields(root_doctype):
                    if m.fieldname in existing:
                        continue
                    text_ = (f'"{m.fieldname}"' if ctx.entry_value_present else
                             f'"{m.fieldname}": {{"doctype": "{m.options}", "fields": [$0]}}')
                    it = Item(m.fieldname, "table", f"Table → {m.options}", sort="0" + m.fieldname,
                              start=start, end=end, new_text=text_, snippet=True, filter_text=m.fieldname)
                    if in_string:
                        it.start = (start[0], max(0, start[1] - 1))
                        line = src_lines[end[0]] if end[0] < len(src_lines) else ""
                        it.end = (end[0], end[1] + 1 if end[1] < len(line) and line[end[1]] in "\"'" else end[1])
                    items.append(it)
            elif kk == "doctype_in_config":
                names = [root_doctype] + _child_doctypes(ctx.entry.node, consts, source, src_lines, starts)
                for n in dict.fromkeys(d for d in names if d):
                    if n not in existing:
                        put(Item(n, "doctype", "this config's doctype", sort="0" + n))
        return items

    # ---- a value / list item
    target = _schema_node(contract, kind, ctx.path)
    if target is None:
        return []
    if target.get("type") in ("list", "str_or_list") and ctx.role == "value":
        target = target.get("item") or target
    ttype, kn_ = target.get("type"), target.get("kind")

    if ttype == "bool" and not in_string:
        for v in ("True", "False"):
            put(Item(v, "value", "boolean", sort="0" + v, new_text=v))
    elif kn_ == "enum":
        for v in target.get("enum", []):
            put(Item(v, "enum", f"default: {target['default']}" if "default" in target else "", sort="0" + v))
    elif kn_ == "doctype":
        prefer = None
        if "child_tables" in ctx.path and ctx.path[-1] == "doctype" and root_doctype:
            i = ctx.path.index("child_tables")
            if i + 1 < len(ctx.path):
                meta = schema.field_meta(root_doctype, ctx.path[i + 1])
                prefer = meta.options if meta and meta.options else None
        for it in _doctype_items(schema, file_path, prefer, demote_child=(ctx.path == ["doctype"])):
            put(it)
    elif kn_ in ("field", "link_field", "rel_field"):
        doctype = parent_doctype if kn_ == "link_field" else self_doctype
        if target.get("scope") == "key_doctype":
            doctype = ctx.path[-2] if len(ctx.path) >= 2 else None
        problem = doctype_problem(doctype, "doctype" if kn_ != "link_field" else "main doctype")
        if problem:
            return problem
        # the picker offers only what is NOT yet in the list; plain completion keeps the element under the cursor
        exclude = {M._const_str(e) for e in getattr(ctx.container, "elts", [])
                   if picker or e is not ctx.leaf} - {None}
        rank_fn = None
        if kn_ == "link_field":
            def rank_fn(name, meta, base):
                if meta and meta.fieldtype == "Link" and meta.options == self_doctype:
                    return "0"
                return "2" if meta and meta.fieldtype in ("Link", "Dynamic Link") else base
        elif kn_ == "rel_field":
            def rank_fn(name, meta, base):
                return "0" if name == "name" else base
        for it in _field_items(schema, doctype, target, exclude, rank_fn):
            meta = schema.field_meta(doctype, it.label)
            if kn_ == "link_field" and meta and meta.fieldtype == "Link" and meta.options == self_doctype:
                it.detail += f"  ✓ points at {self_doctype}"
            put(it)
        if not items and not picker:
            return _hint(an, f"every field of {doctype} that fits here is already listed")
    elif kn_ == "role":
        exclude = {M._const_str(e) for e in getattr(ctx.container, "elts", []) if e is not ctx.leaf} - {None}
        for i, (name, count) in enumerate(roles or [(r, 0) for r in BUILTIN_ROLES]):
            if name not in exclude:
                put(Item(name, "role", f"used by {count} config(s)" if count else "stock role", sort=f"{i:04d}"))
    elif kn_ == "dotted_function":
        for it in _function_items(project):
            put(it)
    return items


# ------------------------------------------------------------------ public API
def complete(source: str, line: int, character: int, schema: SchemaIndex | None, file_path: str = "",
             contract: dict | None = None, project=None, roles=None, picker: bool = False) -> list[Item]:
    """`line` is 0-based; `character` counts characters from the line start. `roles` and
    `project` may be callables (built lazily, only when a role / function list is wanted)."""
    contract = contract or C.load_contract()
    schema = schema or SchemaIndex()
    an = _analyze(source, line, character, schema, contract)
    if an.ctx is None:
        return []
    if callable(roles):
        needs_roles = False
        t = _schema_node(contract, an.kind, an.ctx.path)
        if t and (t.get("kind") == "role" or (t.get("item") or {}).get("kind") == "role"):
            needs_roles = True
        roles = roles() if needs_roles else None
    return _items(an, schema, contract, file_path, project, roles, picker)


def explain(source: str, line: int, character: int, schema: SchemaIndex | None,
            contract: dict | None = None) -> list[str]:
    """Plain-language answer to "why am I (not) getting suggestions here?"."""
    contract = contract or C.load_contract()
    schema = schema or SchemaIndex()
    an = _analyze(source, line, character, schema, contract)
    if an.ctx is None:
        return [f"No suggestions: {an.reason}."]
    ctx = an.ctx
    where = " > ".join(str(p) for p in ctx.path if p != "[]") or "the entry itself"
    out = [f"Inside a {ctx.kind.upper()} config entry"
           + (f" '{ctx.entry.key}'" if ctx.entry.key else "") + f", at: {where} ({ctx.role}).",
           f"Doctype in scope: {an.scopes[-1] or '(not set)'}"
           + ("" if not an.scopes[-1] else (" (known, %d fields)" % len(schema[an.scopes[-1]].fields)
                                             if an.scopes[-1] in schema else " (NOT a known DocType)"))]
    items = _items(an, schema, contract, "", None, None, False)
    real = [i for i in items if i.kind != "hint"]
    if real:
        out.append(f"{len(real)} suggestion(s) available here, e.g. " + ", ".join(i.label for i in real[:5]) + ".")
    elif items:
        out.append("No suggestions: " + items[0].label.lstrip("⚠ ").strip() + ".")
    else:
        out.append("Nothing in the contract takes a suggestion at this spot (it is free text or a number).")
    return out


# ------------------------------------------------------------------ the multi-select field picker
_PICKABLE = {  # path suffixes of lists of field names, and a human label
    ("fields",): "fields", ("search_fields",): "search_fields", ("sort_by",): "sort_by",
    ("filters", "optional"): "filters.optional", ("filters", "mandatory"): "filters.mandatory",
}


def field_lists(source: str, schema: SchemaIndex, contract: dict | None = None) -> list[dict]:
    """Every list of field names in a config of a valid file, for the "Pick fields..." code lens.
    Each: {line, character (of the `[`), label, doctype, count}. Lists whose doctype is unknown are skipped."""
    contract = contract or C.load_contract()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = source.splitlines()
    consts = M.module_constants(tree)
    starts = _line_starts(source)
    out = []

    def dt_of(d):
        return _doctype_in(d, consts, source, lines, starts)

    def add(lst, label, doctype):
        if isinstance(lst, ast.List) and doctype and doctype in schema:
            s, e = _node_span(lst, lines)
            out.append({"line": s[0], "character": s[1], "end_line": e[0], "end_character": e[1],
                        "label": label, "doctype": doctype, "count": len(lst.elts)})

    for e in M.find_entries(tree):
        d = e.node
        root = dt_of(d)
        for path, label in _PICKABLE.items():
            if e.kind == "post" and path[0] in ("search_fields", "sort_by"):
                continue
            node = d
            for step in path:
                node = M._dict_get(node, step)[1] if isinstance(node, ast.Dict) else None
            add(node, label, root)
        rp = M._dict_get(d, "related_parents")[1]
        if e.kind == "get" and isinstance(rp, ast.List):
            for i, item in enumerate(rp.elts):
                if isinstance(item, ast.Dict):
                    add(M._dict_get(item, "fields")[1], f"related_parents[{i}].fields", dt_of(item))
                    add(M._dict_get(item, "search_fields")[1], f"related_parents[{i}].search_fields", dt_of(item))
        ct = M._dict_get(d, "child_tables")[1]
        if e.kind == "post" and isinstance(ct, ast.Dict):
            for k, item in zip(ct.keys, ct.values):
                if isinstance(item, ast.Dict):
                    meta = schema.field_meta(root, M._const_str(k)) if root else None
                    add(M._dict_get(item, "fields")[1], f"child_tables.{M._const_str(k)}.fields",
                        dt_of(item) or (meta.options if meta and meta.options else None))
    return out


def _innermost_list(source: str, line: int, character: int):
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None, None, None
    lines = source.splitlines()
    pos = (line, character)
    best = None
    for n in ast.walk(tree):
        if isinstance(n, ast.List):
            s, e = _node_span(n, lines)
            if _within(pos, (s, e)) and (best is None or s >= best[1][0]):
                best = (n, (s, e))
    return (best[0], lines, tree) if best else (None, lines, tree)


def pick_candidates(source: str, line: int, character: int, schema: SchemaIndex,
                    contract: dict | None = None) -> list[Item]:
    """Fields the list at (line, character) doesn't have yet. The cursor is moved to
    the end of that list so completion's own context logic does the rest."""
    lst, lines, _ = _innermost_list(source, line, character)
    if lst is None:
        return []
    end_line, end_col = lst.end_lineno - 1, lst.end_col_offset - 1
    text = lines[end_line] if end_line < len(lines) else ""
    end_char = len(text.encode("utf-8")[:end_col].decode("utf-8", errors="ignore"))
    return [i for i in complete(source, end_line, end_char, schema, contract=contract, picker=True)
            if i.kind != "hint"]


def pick_edit(source: str, line: int, character: int, names: list[str]) -> dict | None:
    """The one edit that appends `names` to the list at (line, character), matching how the
    list is already written (single line vs one-per-line, trailing comma or not, a trailing
    `# comment` stays on its own line). Shares its routine with the quick fixes (fixes.py)."""
    lst, lines, _ = _innermost_list(source, line, character)
    if lst is None or not names:
        return None
    from doppio.frappe_lint import fixes as F
    t = F._Text(source)
    a, b, text = F.append_items(t, lst, [f'"{n}"' for n in names])[0]
    starts = _line_starts(source)
    (sl, sc_), (el, ec) = _to_pos(starts, a), _to_pos(starts, b)
    return {"start": [sl, sc_], "end": [el, ec], "new_text": text}


def panel_fields(source: str, line: int, character: int, schema: SchemaIndex,
                 contract: dict | None = None) -> dict | None:
    """Everything the side panel shows for the field list the cursor is in: ALL the fields that fit that
    list (same rules as completion -- date_field only dates, sort_by only sortable, ...), each marked
    listed / not listed. None when the cursor isn't inside a list of field names.

    The candidate set comes from asking completion about the same list with its elements removed,
    so the panel can never disagree with what typing would suggest."""
    contract = contract or C.load_contract()
    pos = (line, character)
    inside = [d for d in field_lists(source, schema, contract)
              if (d["line"], d["character"]) <= pos <= (d["end_line"], d["end_character"])]
    if not inside:
        return None
    hit = max(inside, key=lambda d: (d["line"], d["character"]))     # innermost
    lst, _, _ = _innermost_list(source, hit["line"], hit["character"])
    if lst is None:
        return None
    from doppio.frappe_lint import fixes as F
    t = F._Text(source)
    a, b = t.span(lst)
    listed = [n for n in (M._const_str(e) for e in lst.elts) if n is not None]
    emptied = source[:a] + "[]" + source[b:]
    items = [i for i in complete(emptied, hit["line"], hit["character"] + 1, schema, contract=contract, picker=True)
             if i.kind != "hint"]
    items.sort(key=lambda i: i.sort)
    known = {i.label for i in items}
    out = [{"name": n, "detail": f"not a field that fits here ({hit['doctype']})", "doc": "", "listed": True,
            "unknown": True} for n in dict.fromkeys(listed) if n not in known]
    seen = set(listed)
    out += [{"name": i.label, "detail": i.detail, "doc": i.documentation or "", "listed": i.label in seen,
             "unknown": False} for i in items]
    return {"label": hit["label"], "doctype": hit["doctype"], "line": hit["line"], "character": hit["character"],
            "fields": out}


def toggle_edit(source: str, line: int, character: int, add: list[str], remove: list[str]) -> dict | None:
    """The ONE edit that adds `add` to and removes `remove` from the field list whose `[` is at
    (line, character). Only the changed middle of the list is replaced, so the cursor, folding and
    undo stay sane; the list keeps the way it was written (one per line, trailing comma, comments).
    None when there is nothing to do or the list can't be found."""
    from doppio.frappe_lint import fixes as F
    lst, _, _ = _innermost_list(source, line, character)
    if lst is None:
        return None
    a0 = F._Text(source).span(lst)[0]
    src = source
    for name in dict.fromkeys(remove):
        while True:                                      # one element at a time: edits never overlap
            lst, _, _ = _innermost_list(src, line, character)
            if lst is None:
                return None
            elt = next((e for e in lst.elts if M._const_str(e) == name), None)
            if elt is None:
                break
            t = F._Text(src)
            for x, y, txt in F.delete_elt(t, elt):
                src = src[:x] + txt + src[y:]
    lst, _, _ = _innermost_list(src, line, character)
    if lst is None:
        return None
    have = {M._const_str(e) for e in lst.elts}
    new = [n for n in dict.fromkeys(add) if n not in have]
    if new:
        t = F._Text(src)
        for x, y, txt in F.append_items(t, lst, [f'"{n}"' for n in new]):
            src = src[:x] + txt + src[y:]
    lst, _, _ = _innermost_list(src, line, character)
    t = F._Text(src)
    x, y = t.span(lst)
    if not lst.elts and not src[x + 1:y - 1].strip():    # emptied: `[\n    ]` -> `[]`
        src = src[:x] + "[]" + src[y:]
        y = x + 2
    new_list = src[a0:y]
    old_list = source[a0:F._Text(source).span(_innermost_list(source, line, character)[0])[1]]
    if new_list == old_list:
        return None
    k = 0                                                # replace only the part that changed
    while k < min(len(new_list), len(old_list)) and new_list[k] == old_list[k]:
        k += 1
    m = 0
    while m < min(len(new_list), len(old_list)) - k and new_list[-1 - m] == old_list[-1 - m]:
        m += 1
    starts = _line_starts(source)
    s_pos = _to_pos(starts, a0 + k)
    e_pos = _to_pos(starts, a0 + len(old_list) - m)
    return {"start": list(s_pos), "end": list(e_pos), "new_text": new_list[k:len(new_list) - m]}


def _child_doctypes(entry_dict, consts, source, lines, starts) -> list[str]:
    out = []
    _, ct = M._dict_get(entry_dict, "child_tables")
    if isinstance(ct, ast.Dict):
        for v in ct.values:
            if isinstance(v, ast.Dict):
                dt = _doctype_in(v, consts, source, lines, starts)
                if dt:
                    out.append(dt)
    return out
