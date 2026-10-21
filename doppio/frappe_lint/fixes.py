"""
Quick fixes: turn a lint finding into a text edit the editor can apply.

    fixes_in_range(source, start, end, schema)   -> [Fix]   (config structure rules, FRP-CFG010..023)
    fixes_for_diagnostic(source, rng, code, suggestion) -> [Fix]  (CFG001-003: unknown doctype / field names)
    apply_fix(source, fix)                       -> new source (used by the tests and by anything headless)

Design rules -- the same ones the rules themselves follow:

  * MINIMAL. A fix touches only the tokens it has to. It keeps the quote style of the string it
    replaces, deletes a pair together with its comma (and the whole line when the pair was alone on
    it), and appends to a list/dict in the style it is already written in (one line vs one per line,
    trailing comma or not, a trailing `# comment` stays on its own line).
  * SAFE. A fix is only offered when the right answer is mechanical. "Did you mean" replacements,
    boolean/number literals, wrapping a lone string in a list, removing a key the engine ignores,
    adding a missing key, moving a key up one level. Anything needing judgement (a resolver written as
    call syntax, a date_field that isn't a date) gets a message and no button.
  * VERIFIED. selftest_fixes.py applies every fix it can generate -- on the rule fixtures and on all
    the real configs in the bench -- and checks the file still parses and the finding is gone.

Offsets are character offsets into `source`; the LSP layer converts them to (line, character).
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from doppio.frappe_lint import config_model as M
from doppio.frappe_lint.completion import _line_starts, _node_span, _to_offset, _to_pos
from doppio.frappe_lint.schema import SchemaIndex


@dataclass
class Fix:
    title: str
    edits: list = field(default_factory=list)      # [(start_offset, end_offset, new_text)]
    rule_id: str = ""
    preferred: bool = False


class _Text:
    """Source text plus the conversions fixes need."""

    def __init__(self, source: str):
        self.source = source
        self.lines = source.splitlines()
        self.starts = _line_starts(source)

    def span(self, node) -> tuple[int, int]:
        s, e = _node_span(node, self.lines)
        return _to_offset(self.starts, self.source, *s), _to_offset(self.starts, self.source, *e)

    def seg(self, node) -> str:
        a, b = self.span(node)
        return self.source[a:b]

    def line_end(self, off: int) -> int:
        i = self.source.find("\n", off)
        return len(self.source) if i < 0 else i

    def line_start(self, off: int) -> int:
        return self.source.rfind("\n", 0, off) + 1


# ------------------------------------------------------------------ edit builders
def replace_string(t: _Text, node, new: str):
    a, b = t.span(node)
    q = t.source[a] if t.source[a:a + 1] in ("\"", "'") else '"'
    return [(a, b, f"{q}{new}{q}")]


def delete_span(t: _Text, a: int, b: int):
    """Delete [a, b) together with its separator, leaving tidy text:
         one item per line          -> the whole line goes (comma included)
         ["name", "logs", "date"]   -> "logs", goes             -> ["name", "date"]
         ["name", "date", "name"]   -> , "name" goes (last one) -> ["name", "date"]"""
    src = t.source
    ls = t.line_start(a)
    j = b
    while j < len(src) and src[j] in " \t":
        j += 1
    has_comma = j < len(src) and src[j] == ","
    end = j + 1 if has_comma else b
    if src[ls:a].strip() == "":                       # alone at the start of its line
        k = end
        while k < len(src) and src[k] in " \t":
            k += 1
        if k >= len(src) or src[k] == "\n":
            return [(ls, min(k + 1, len(src)), "")]
    if has_comma:                                      # same line, more items follow: eat the comma + following space
        k = end
        while k < len(src) and src[k] in " \t":
            k += 1
        return [(a, k, "")]
    # last item on its line with no trailing comma: eat the comma and space BEFORE it instead
    k = a
    while k > 0 and src[k - 1] in " \t":
        k -= 1
    if k > 0 and src[k - 1] == ",":
        k -= 1
        return [(k, b, "")]
    return [(a, b, "")]


def delete_pair(t: _Text, key, value):
    return delete_span(t, t.span(key)[0], t.span(value)[1])


def delete_elt(t: _Text, node):
    return delete_span(t, *t.span(node))


def append_items(t: _Text, container, texts: list[str]):
    """One edit that appends `texts` (already-rendered items, e.g. '"a"' or '"k": 1') to a list or
    dict literal, in the style the literal is already written in."""
    src = t.source
    a, b = t.span(container)
    is_dict = isinstance(container, ast.Dict)
    items = container.values if is_dict else container.elts
    starts_ = container.keys if is_dict else container.elts
    if not items:
        at = a + 1
        return [(at, at, ", ".join(texts))]
    last_end = t.span(items[-1])[1]
    first_line = starts_[0].lineno
    last_line = starts_[-1].lineno
    multiline = last_line != first_line or container.lineno != first_line
    line_of_last = t.lines[starts_[-1].lineno - 1]
    indent = line_of_last[:len(line_of_last) - len(line_of_last.lstrip())]
    if multiline:
        le = t.line_end(last_end)
        rest = src[last_end:le]
        m = re.fullmatch(r"([ \t]*)(,?)([ \t]*(?:#[^\n]*)?)", rest)
        if m:
            trailing = bool(m.group(2))
            body = (",\n" + indent).join(texts)
            gap = "" if trailing else m.group(1)                  # `x  # note`: keep the gap before the comment
            new = "," + gap + m.group(3) + "\n" + indent + body + ("," if trailing else "")
            return [(last_end, le, new)]
    # single line (or the closing bracket shares the last item's line): insert right after the item / comma
    j = last_end
    while j < b and src[j] in " \t\r\n":
        j += 1
    trailing = j < b and src[j] == ","
    at = j + 1 if trailing else last_end
    text = (" " + ", ".join(texts) + ",") if trailing else (", " + ", ".join(texts))
    return [(at, at, text)]


def _sort_apply(source: str, edits) -> str:
    out = source
    for a, b, text in sorted(edits, key=lambda e: e[0], reverse=True):
        out = out[:a] + text + out[b:]
    return out


def apply_fix(source: str, fix: Fix) -> str:
    return _sort_apply(source, fix.edits)


# ------------------------------------------------------------------ issue -> fix
_FACTORY_MESSAGES = {
    "success_message": {"get": ["success"], "post": ["created", "updated"]},
    "error_message": {"get": ["error"], "post": ["error"]},
}


def _fix_for_issue(t: _Text, issue: "M.Issue") -> Fix | None:
    meta = issue.meta or {}
    kind = meta.get("fix_kind")
    if not kind:
        return None
    title = meta.get("title") or issue.message
    edits = None
    preferred = False
    if kind == "replace_string":
        edits = replace_string(t, meta["target"], meta["new"])
        preferred = True
    elif kind == "delete_pair":
        edits = delete_pair(t, meta["key"], meta["value"])
    elif kind == "delete_elt":
        edits = delete_elt(t, meta["target"])
    elif kind == "literal":
        a, b = t.span(meta["target"])
        edits = [(a, b, meta["text"])]
        preferred = True
    elif kind == "wrap_list":
        a, b = t.span(meta["target"])
        edits = [(a, b, "[" + t.source[a:b] + "]")]
        preferred = True
    elif kind == "insert_key":
        edits = append_items(t, meta["dict"], [f'"{meta["key_name"]}": {meta["value_text"]}'])
    elif kind == "append_list":
        edits = append_items(t, meta["list_node"], [f'"{n}"' for n in meta["names"]])
        preferred = True
    elif kind == "move_key_up":
        text = t.source[t.span(meta["key"])[0]:t.span(meta["value"])[1]]
        edits = delete_pair(t, meta["key"], meta["value"]) + append_items(t, meta["root"], [text])
    elif kind == "factory_message":
        edits = _factory_message_edits(t, meta)
        preferred = True
    if not edits:
        return None
    return Fix(title, edits, issue.rule_id, preferred)


def _factory_message_edits(t: _Text, meta):
    """`"success_message": "X"` -> `"custom_messages": {"success": "X"}` (or merged into the
    custom_messages dict the config already has)."""
    names = _FACTORY_MESSAGES[meta["name"]][meta["config_kind"]]
    value_text = t.seg(meta["value"])
    d: ast.Dict = meta["dict"]
    _, existing = M._dict_get(d, "custom_messages")
    if isinstance(existing, ast.Dict):
        have = {M._const_str(k) for k in existing.keys}
        add = [f'"{n}": {value_text}' for n in names if n not in have]
        edits = delete_pair(t, meta["key"], meta["value"])
        if add:
            edits += append_items(t, existing, add)
        return edits
    pair = ", ".join(f'"{n}": {value_text}' for n in names)
    a = t.span(meta["key"])[0]
    b = t.span(meta["value"])[1]
    return [(a, b, f'"custom_messages": {{{pair}}}')]


# ------------------------------------------------------------------ public API
def _overlaps(t: _Text, node, start, end) -> bool:
    s, e = _node_span(node, t.lines)
    return not (e < start or end < s)


def fixes_in_range(source: str, start: tuple, end: tuple, schema: SchemaIndex | None,
                   contract: dict | None = None) -> list[Fix]:
    """Fixes for the config findings whose node touches [start, end] ((line, char) pairs)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    t = _Text(source)
    out, seen = [], set()
    for issue in M.analyze_tree(tree, schema, contract):
        if not _overlaps(t, issue.node, start, end):
            continue
        fx = _fix_for_issue(t, issue)
        if fx is None:
            continue
        key = (fx.title, tuple(fx.edits))
        if key not in seen:
            seen.add(key)
            out.append(fx)
    return out


def all_fixes(source: str, schema: SchemaIndex | None, contract: dict | None = None) -> list[tuple["M.Issue", Fix]]:
    """Every (issue, fix) pair in the file -- for tests and for a future 'fix all'."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    t = _Text(source)
    return [(i, f) for i in M.analyze_tree(tree, schema, contract) if (f := _fix_for_issue(t, i))]


def fixes_for_diagnostic(source: str, start: tuple, end: tuple, code: str, suggestion: str | None) -> list[Fix]:
    """The older schema rules (FRP-CFG001/002/003) anchor on a string literal; offer the
    did-you-mean replacement and, for field lists / filters, removing the entry."""
    if code not in ("FRP-CFG001", "FRP-CFG002", "FRP-CFG003"):
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    t = _Text(source)
    target = parent = None
    for p in ast.walk(tree):
        for child in ast.iter_child_nodes(p):
            if isinstance(child, ast.Constant) and isinstance(child.value, str) \
                    and _node_span(child, t.lines) == (start, end):
                target, parent = child, p
    if target is None:
        return []
    out = []
    if suggestion:
        out.append(Fix(f"Change '{target.value}' to '{suggestion}'",
                       replace_string(t, target, suggestion), code, True))
    if code != "FRP-CFG001":
        if isinstance(parent, ast.Dict):
            i = next((n for n, k in enumerate(parent.keys) if k is target), None)
            if i is not None:
                out.append(Fix(f"Remove '{target.value}'", delete_pair(t, target, parent.values[i]), code))
        elif isinstance(parent, (ast.List, ast.Tuple)):
            out.append(Fix(f"Remove '{target.value}' from the list", delete_elt(t, target), code))
    return out


def to_positions(source: str, fix: Fix) -> list[dict]:
    """Edits as LSP-style {start:[line,char], end:[line,char], new_text}."""
    starts = _line_starts(source)
    return [{"start": list(_to_pos(starts, a)), "end": list(_to_pos(starts, b)), "new_text": text}
            for a, b, text in fix.edits]
