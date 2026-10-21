"""
Quick fixes for the CODE rules -- everything except FRP-CFG*, whose fixes live in fixes.py.

    fixes_for_finding(source, rule_id, line, col, ...)    -> [FixSpec]    what the lightbulb offers
    resolve_input_fix(source, rule_id, fix_id, ..., answer) -> [edit]     the edit, once the user answered
    suppression_edit(...)                                   (also exposed as the "Suppress with a reason" fix)

A finding is located the way the editor reports it: 1-based `line`, and `col` as the byte column the
`ast` module uses (that is what a Diagnostic carries). The node is found again in a fresh parse of the
source, so a fix never depends on state from when the diagnostic was published.

Three kinds of fix:

  * mechanical, no questions     add `methods=["GET"]`, remove `allow_guest=True`, `except:` ->
                                 `except Exception:`, delete a redundant `frappe.db.commit()`, ...
  * needs one answer             `limit_page_length=<n>`, `timeout=<s>`, the Error Log message for a
                                 swallowed exception, which fields to select instead of `*`, why a
                                 finding is being suppressed. The FixSpec carries a `prompt` (what to
                                 ask, the default, how to validate); the editor shows an input box and
                                 calls back with the answer.
  * suppress, for every rule     "Suppress FRP-X with a reason...": inserts the comment line above.

Design rules, same as fixes.py:

  * MINIMAL      touch only what has to change; keep quote style, trailing commas and layout.
  * SAFE         only offered when the right answer is mechanical, or when the user supplies it. A
                 fix that changes behaviour says so in its title ("callers must POST", "returns
                 None instead of raising").
  * VERIFIED     selftest_code_fixes.py applies every fix it can generate -- to the rule fixtures and to
                 the real code in the bench -- and checks the file still parses and the finding is gone
                 without a new one appearing.

Edits are (start_offset, end_offset, new_text) over `source` as Python str offsets, like fixes.py.
"""
from __future__ import annotations

import ast
import io
import json
import re
import tokenize
from dataclasses import dataclass, field
from typing import Callable

from doppio.frappe_lint.completion import _line_starts, _to_pos
from doppio.frappe_lint.fixes import _Text, delete_span
from doppio.frappe_lint.rules.perf_rules import _SELECT_ALL
from doppio.frappe_lint.rules.schema_rules import _filter_fieldnames
from doppio.frappe_lint.rules.security_rules import name_says_secret


class FixInputError(ValueError):
    """The user's answer to a fix prompt isn't usable; the message says why, in plain words."""


@dataclass
class FixSpec:
    fix_id: str                         # stable within a rule: "add_get", "suppress", ...
    title: str
    edits: list | None = None           # ready to apply, or...
    prompt: dict | None = None          # ...ask first: see _prompt()
    build: Callable[[object], list] | None = None     # answer -> edits (raises FixInputError)
    preferred: bool = False


# ------------------------------------------------------------------ positions
def utf16_col(line_text: str, byte_col: int) -> int:
    """ast's UTF-8 byte column -> LSP's UTF-16 code-unit column on this line."""
    prefix = line_text.encode("utf-8")[:byte_col].decode("utf-8", errors="ignore")
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in prefix)


def byte_col(line_text: str, utf16_units: int) -> int:
    """The inverse: an LSP column -> the byte column `ast` uses."""
    n, out = 0, []
    for ch in line_text:
        if n >= utf16_units:
            break
        n += 2 if ord(ch) > 0xFFFF else 1
        out.append(ch)
    return len("".join(out).encode("utf-8"))


def to_lsp_edits(source: str, edits) -> list[dict]:
    """[(a, b, text)] -> [{start:[line, utf16 char], end:[...], new_text}] for the client."""
    starts = _line_starts(source)
    lines = source.split("\n")

    def pos(offset):
        ln, ch = _to_pos(starts, offset)
        return [ln, sum(2 if ord(c) > 0xFFFF else 1 for c in lines[ln][:ch])]
    return [{"start": pos(a), "end": pos(b), "new_text": text} for a, b, text in edits]


def apply_edits(source: str, edits) -> str:
    out = source
    for a, b, text in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        out = out[:a] + text + out[b:]
    return out


# ------------------------------------------------------------------ the target of a fix
@dataclass
class Target:
    t: _Text
    tree: ast.Module
    node: ast.AST | None
    parents: dict
    rule_id: str
    line: int
    fix: str | None = None              # the diagnostic's own suggestion (did-you-mean)
    detail: dict | None = None
    schema: object = None

    def parent(self, node=None):
        return self.parents.get(id(node or self.node))

    def ancestors(self, node=None):
        p = self.parent(node)
        while p is not None:
            yield p
            p = self.parents.get(id(p))

    def enclosing_function(self, node=None):
        return next((a for a in self.ancestors(node) if isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef))), None)


_ANCHORS: dict[str, tuple] = {
    "FRP-API001": (ast.Call,), "FRP-SEC002": (ast.Call,), "FRP-PERF02": (ast.Call,),
    "FRP-NET001": (ast.Call,), "FRP-CACHE001": (ast.Call,), "FRP-OBS001": (ast.Call,),
    "FRP-TXN001": (ast.Call,), "FRP-TXN002": (ast.Call,), "FRP-PERF06": (ast.Call,),
    "FRP-SCH001": (ast.Call,), "FRP-SCH002": (ast.Call,), "FRP-SCH003": (ast.Constant,),
    "FRP-SEC004": (ast.Constant,), "FRP-PERF05": (ast.Constant,),
    "FRP-ERR001": (ast.ExceptHandler,), "FRP-ERR003": (ast.ExceptHandler,),
    "FRP-API002": (ast.arg,),
}


def _locate(tree: ast.AST, rule_id: str, line: int, col: int | None, end: tuple | None):
    types_ = _ANCHORS.get(rule_id)
    if not types_ or col is None:
        return None
    best = None
    for n in ast.walk(tree):
        if isinstance(n, types_) and n.lineno == line and n.col_offset == col:
            if end is not None and (n.end_lineno, n.end_col_offset) != tuple(end):
                if not isinstance(n, ast.ExceptHandler):     # a handler's reported span is its header only
                    continue
            best = best or n
    return best


# ------------------------------------------------------------------ edit builders
def seg(t: _Text, node) -> str:
    return t.seg(node)


def add_call_kwarg(t: _Text, call: ast.Call, text: str):
    """Append `text` (e.g. 'timeout=30') as the last argument of `call`, in the style the call is
    already written in (one line, or one argument per line, trailing comma kept)."""
    items = sorted([*call.args, *call.keywords], key=lambda n: (n.lineno, n.col_offset))
    a, b = t.span(call)
    if not items:
        return [(b - 1, b - 1, text)]                     # f() -> f(text)
    last = items[-1]
    last_end = t.span(last)[1]
    first_line = items[0].lineno
    multiline = items[-1].lineno != first_line or call.lineno != first_line
    if multiline:
        le = t.line_end(last_end)
        rest = t.source[last_end:le]
        m = re.fullmatch(r"([ \t]*)(,?)([ \t]*(?:#[^\n]*)?)", rest)
        if m:
            line_of_last = t.lines[last.lineno - 1]
            indent = line_of_last[:len(line_of_last) - len(line_of_last.lstrip())]
            trailing = bool(m.group(2))
            gap = "" if trailing else m.group(1)             # `x  # note`: keep the gap before the comment
            return [(last_end, le, "," + gap + m.group(3) + "\n" + indent + text + ("," if trailing else ""))]
    j = last_end
    while j < b and t.source[j] in " \t\r\n":
        j += 1
    if j < b and t.source[j] == ",":                      # f(a, b,) -> f(a, b, text,)
        return [(j + 1, j + 1, " " + text + ",")]
    return [(last_end, last_end, ", " + text)]


def delete_statement(t: _Text, tg: Target, stmt: ast.stmt):
    """Remove a whole statement line(s); leave `pass` when it was the only statement in its block."""
    a, b = t.span(stmt)
    ls = t.line_start(a)
    le = t.line_end(b)
    if t.source[ls:a].strip() or t.source[b:le].split("#")[0].strip():
        return None                                       # shares its line with other code: not ours to cut
    parent = tg.parent(stmt)
    siblings = next((getattr(parent, f) for f in ("body", "orelse", "finalbody", "handlers")
                     if isinstance(getattr(parent, f, None), list) and any(s is stmt for s in getattr(parent, f))), [])
    if len(siblings) == 1:
        return [(a, b, "pass")]
    return [(ls, min(le + 1, len(t.source)), "")]


def ensure_import(t: _Text, tree: ast.Module, module: str, what: str | None = None):
    """Edits that make `import <module>` (or `from <module> import <what>`) available at module
    level: nothing when it already is, otherwise one new line after the file's import block."""
    for node in tree.body:
        if what is None and isinstance(node, ast.Import):
            if any((a.asname or a.name.split(".")[0]) == module for a in node.names):
                return []
        if what is not None and isinstance(node, ast.ImportFrom) and node.module == module and node.level == 0:
            if any((a.asname or a.name) == what for a in node.names):
                return []
    line = f"import {module}\n" if what is None else f"from {module} import {what}\n"
    insert_after = None
    for i, node in enumerate(tree.body):
        is_doc = i == 0 and isinstance(node, ast.Expr) and isinstance(getattr(node, "value", None), ast.Constant) \
            and isinstance(node.value.value, str)
        if is_doc or isinstance(node, (ast.Import, ast.ImportFrom)):
            insert_after = node
        else:
            break
    if insert_after is None:
        return [(0, 0, line)]
    le = t.line_end(t.span(insert_after)[1])
    if le >= len(t.source):
        return [(le, le, "\n" + line.rstrip("\n"))]
    return [(le + 1, le + 1, line)]


def py_str(text: str) -> str:
    """A valid Python string literal for `text`."""
    return json.dumps(text, ensure_ascii=False)


# ------------------------------------------------------------------ prompts
def _prompt(kind: str, title: str, label: str, value: str = "", **extra) -> dict:
    return {"kind": kind, "title": title, "prompt": label, "value": value, **extra}


def _int_answer(answer, lo: int, hi: int, what: str) -> int:
    try:
        n = int(str(answer).strip())
    except (TypeError, ValueError):
        raise FixInputError(f"{what} must be a whole number") from None
    if not lo <= n <= hi:
        raise FixInputError(f"{what} must be between {lo} and {hi}")
    return n


def _one_line(answer, what: str, limit: int = 140) -> str:
    text = " ".join(str(answer or "").split())
    if not text:
        raise FixInputError(f"Enter {what}")
    if len(text) > limit:
        raise FixInputError(f"Keep {what} under {limit} characters (it is {len(text)})")
    return text


# ------------------------------------------------------------------ per-rule builders
_WRITE_ATTRS = {"insert", "save", "submit", "cancel", "delete", "db_set", "db_update", "insert_many",
                "add_comment", "append_roles", "rename", "set_value"}
_WRITE_CALLS = {"frappe.delete_doc", "frappe.db.set_value", "frappe.db.delete", "frappe.rename_doc",
                "frappe.new_doc", "frappe.sendmail", "frappe.enqueue", "frappe.db.bulk_update",
                "frappe.db.commit", "frappe.publish_realtime"}
_SQL_WRITE = re.compile(r"^\s*(insert|update|delete|replace|create|alter|drop|truncate)\b", re.I)


def _function_writes(func) -> bool:
    for n in ast.walk(func):
        if not isinstance(n, ast.Call):
            continue
        name = ast.unparse(n.func)
        if name in _WRITE_CALLS or (isinstance(n.func, ast.Attribute) and n.func.attr in _WRITE_ATTRS):
            return True
        if name == "frappe.get_doc" and n.args and isinstance(n.args[0], ast.Dict):
            return True
        if name == "frappe.db.sql" and n.args and isinstance(n.args[0], ast.Constant) \
                and isinstance(n.args[0].value, str) and _SQL_WRITE.match(n.args[0].value):
            return True
    return False


def _f_api001(tg: Target):
    call = tg.node
    func = next((a for a in tg.ancestors() if isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef))), None)
    writes = _function_writes(func) if func is not None else False
    options = [("POST", "this function writes data; callers must POST", writes),
               ("GET", "read-only; callers must GET", not writes)]
    options.sort(key=lambda o: not o[2])                 # the likelier verb first
    return [FixSpec(f"add_{verb.lower()}", f'Add methods=["{verb}"]  ({why})',
                    edits=add_call_kwarg(tg.t, call, f'methods=["{verb}"]'), preferred=preferred)
            for verb, why, preferred in options]


def _f_sec002(tg: Target):
    kw = next((k for k in tg.node.keywords if k.arg == "allow_guest"), None)
    if kw is None:
        return []
    return [FixSpec("remove_allow_guest", "Remove allow_guest=True  (the endpoint will require login)",
                    edits=delete_span(tg.t, *tg.t.span(kw)))]


def _swallows(handler: ast.ExceptHandler) -> bool:
    return len(handler.body) == 1 and isinstance(handler.body[0], ast.Pass)


def _log_error_fix(tg: Target, handler: ast.ExceptHandler, extra_edits, title: str, fix_id: str) -> FixSpec:
    func = tg.enclosing_function(handler)
    default = f"{func.name}: error ignored" if func else "Ignored error"
    pass_stmt = handler.body[0]

    def build(answer):
        msg = _one_line(answer, "a message", 140)
        a, b = tg.t.span(pass_stmt)
        return list(extra_edits) + [(a, b, f"frappe.log_error(title={py_str(msg)})")] + ensure_import(tg.t, tg.tree, "frappe")

    return FixSpec(fix_id, title,
                   prompt=_prompt("text", "Log the swallowed error",
                                  "Message for the Error Log (its title; the traceback is attached automatically)",
                                  default[:140], max_length=140),
                   build=build, preferred=True)


def _f_err001(tg: Target):
    handler: ast.ExceptHandler = tg.node
    a, _ = tg.t.span(handler)
    m = re.match(r"except\s*:", tg.t.source[a:])
    if not m:
        return []
    narrow = [(a, a + m.end(), "except Exception:")]
    if _swallows(handler):
        # `except Exception: pass` would just trade this finding for FRP-ERR003, so do both at once
        return [_log_error_fix(tg, handler, narrow, "Catch Exception and log it to the Error Log...", "except_and_log")]
    return [FixSpec("except_exception", "Catch Exception instead of everything  (except Exception:)",
                    edits=narrow, preferred=True)]


def _f_err003(tg: Target):
    handler: ast.ExceptHandler = tg.node
    if not _swallows(handler):
        return []
    return [_log_error_fix(tg, handler, [], "Log the error to the Error Log instead of swallowing it...", "log_error")]


def _f_obs001(tg: Target):
    call: ast.Call = tg.node
    if not (isinstance(call.func, ast.Name) and call.func.id == "print") or len(call.args) != 1 \
            or call.keywords or isinstance(call.args[0], ast.Starred):
        return []
    a, b = tg.t.span(call.func)
    return [FixSpec("use_logger", "Replace print() with frappe.logger().info()",
                    edits=[(a, b, "frappe.logger().info")] + ensure_import(tg.t, tg.tree, "frappe"), preferred=True)]


def _stmt_of(tg: Target, call: ast.Call):
    parent = tg.parent(call)
    return parent if isinstance(parent, ast.Expr) and parent.value is call else None


def _f_txn001(tg: Target):
    stmt = _stmt_of(tg, tg.node)
    edits = delete_statement(tg.t, tg, stmt) if stmt is not None else None
    if not edits:
        return []
    return [FixSpec("remove_commit", "Remove frappe.db.commit()  (Frappe commits when the request succeeds)",
                    edits=edits, preferred=True)]


def _f_txn002(tg: Target):
    stmt = _stmt_of(tg, tg.node)
    loop = tg.parent(stmt) if stmt is not None else None
    loops = (ast.For, ast.AsyncFor, ast.While)
    if not isinstance(loop, loops):
        return []                                         # inside an `if` in the loop: moving it changes meaning
    for anc in tg.ancestors(loop):
        if isinstance(anc, loops):
            return []                                     # an inner loop: after it is still inside the outer one
        if isinstance(anc, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            break
    cut = delete_statement(tg.t, tg, stmt)
    if not cut:
        return []
    t = tg.t
    text = t.seg(stmt.value)
    loop_start, loop_end = t.span(loop)
    indent = t.source[t.line_start(loop_start):loop_start]
    end_off = t.line_end(loop_end)                       # end of the loop's last line
    if end_off >= len(t.source):                         # file doesn't end with a newline
        insert = (end_off, end_off, "\n" + indent + text)
    else:
        insert = (end_off + 1, end_off + 1, indent + text + "\n")
    return [FixSpec("move_commit_after_loop", "Move frappe.db.commit() to after the loop",
                    edits=cut + [insert])]


def _kwarg_prompt_fix(tg: Target, fix_id: str, title: str, kwarg: str, label: str, default: str,
                      lo: int, hi: int, what: str, text_fmt: str = "{kwarg}={n}"):
    call: ast.Call = tg.node

    def build(answer):
        n = _int_answer(answer, lo, hi, what)
        return add_call_kwarg(tg.t, call, text_fmt.format(kwarg=kwarg, n=n))

    return FixSpec(fix_id, title, prompt=_prompt("int", title.rstrip("."), label, default, min=lo, max=hi),
                   build=build, preferred=True)


def _f_perf02(tg: Target):
    return [_kwarg_prompt_fix(tg, "add_limit", "Add limit_page_length...", "limit_page_length",
                              "Most rows this query may return (0 = no limit, on purpose)", "100", 0, 1_000_000,
                              "The row limit")]


def _f_net001(tg: Target):
    return [_kwarg_prompt_fix(tg, "add_timeout", "Add timeout=...", "timeout",
                              "Seconds to wait for the other server before giving up", "30", 1, 3600, "The timeout")]


def _f_cache001(tg: Target):
    call: ast.Call = tg.node
    attr = call.func.attr if isinstance(call.func, ast.Attribute) else ""
    kwarg = "expires_in_sec" if attr == "set_value" else "ex" if attr == "set" else None
    if kwarg is None:
        return []
    return [_kwarg_prompt_fix(tg, "add_ttl", f"Add {kwarg}=...", kwarg,
                              "Seconds the cached value may live (3600 = 1 hour)", "3600", 1, 31_536_000,
                              "The expiry")]


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _f_perf05(tg: Target):
    star: ast.Constant = tg.node
    holder = tg.parent()
    if isinstance(holder, (ast.List, ast.Tuple)):
        kw = tg.parent(holder)
    else:
        kw, holder = holder, None
    if not isinstance(kw, ast.keyword) or kw.arg != "fields":
        return []
    call = tg.parent(kw)
    doctype = None
    if isinstance(call, ast.Call) and call.args and isinstance(call.args[0], ast.Constant) \
            and isinstance(call.args[0].value, str):
        doctype = call.args[0].value
    schema = tg.schema
    known = schema is not None and doctype is not None and doctype in schema
    options = []
    if known:
        for name in sorted(schema.column_names(doctype), key=lambda n: (n.startswith("_"), n != "name", n)):
            meta = schema.field_meta(doctype, name)
            options.append({"label": name, "description": meta.fieldtype if meta else ""})

    def build(answer):
        names = answer if isinstance(answer, list) else re.split(r"[,\s]+", str(answer or ""))
        names = [n.strip() for n in names if n and n.strip()]
        if not names:
            raise FixInputError("Pick at least one field")
        seen, clean = set(), []
        for n in names:
            if not _IDENT.match(n.split(" as ")[0].strip()) and not re.match(r"^\w+\(.*\)(\s+as\s+\w+)?$", n):
                raise FixInputError(f"'{n}' isn't a field name")
            if known and _IDENT.match(n) and not schema.has_field(doctype, n):
                raise FixInputError(f"{doctype} has no field '{n}'")
            if n not in seen:
                seen.add(n)
                clean.append(n)
        a, b = tg.t.span(star)
        q = tg.t.source[a] if tg.t.source[a:a + 1] in ('"', "'") else '"'
        items = ", ".join(f"{q}{n}{q}" for n in clean)
        if holder is None:                                # fields="*"  ->  fields=["a", "b"]
            return [(a, b, f"[{items}]")]
        edits = [(a, b, items)]
        for other in holder.elts:                         # `["*", "p.*"]`: every select-all goes, or it is still reported
            if other is not star and isinstance(other, ast.Constant) and isinstance(other.value, str) \
                    and _SELECT_ALL.match(other.value):
                edits += delete_span(tg.t, *tg.t.span(other))
        return edits

    title = "Select only the fields you use..."
    return [FixSpec("pick_fields", title,
                    prompt=_prompt("pick" if known else "text", "Fields to select instead of '*'",
                                   "Fields to select" + ("" if known else " (comma-separated)"),
                                   "" if known else "name", options=options),
                    build=build, preferred=True)]


_ANNOTATION_FOR_DEFAULT = ((bool, "bool"), (int, "int"), (float, "float"), (str, "str"), (bytes, "bytes"))


def _annotation_from_default(default: ast.AST | None) -> str:
    if isinstance(default, ast.Constant):
        for typ, name in _ANNOTATION_FOR_DEFAULT:
            if isinstance(default.value, typ):
                return name
    if isinstance(default, ast.List):
        return "list"
    if isinstance(default, ast.Dict):
        return "dict"
    if isinstance(default, ast.Tuple):
        return "tuple"
    if isinstance(default, ast.Set):
        return "set"
    return "Any"


def _f_api002(tg: Target):
    func = tg.enclosing_function()
    if func is None:
        return []
    a = func.args
    positional = a.posonlyargs + a.args
    defaults = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
    params = list(zip(positional, defaults)) + list(zip(a.kwonlyargs, a.kw_defaults))
    if params and params[0][0].arg in ("self", "cls") and (positional and params[0][0] is positional[0]):
        params = params[1:]
    todo = [(arg, d) for arg, d in params if arg.annotation is None]
    if not todo:
        return []
    t = tg.t
    edits, uses_any = [], False
    for arg, default in todo:
        ann = _annotation_from_default(default)
        uses_any = uses_any or ann == "Any"
        name_end = t.span(arg)[1]
        if default is None:
            edits.append((name_end, name_end, f": {ann}"))
        else:
            d_start = t.span(default)[0]
            between = t.source[name_end:d_start]
            if re.fullmatch(r"\s*=\s*", between):
                edits.append((name_end, d_start, f": {ann} = "))
            else:
                edits.append((name_end, name_end, f": {ann}"))
    if uses_any:
        edits += ensure_import(t, tg.tree, "typing", "Any")
    n = len(todo)
    return [FixSpec("annotate", f"Annotate {n} parameter{'s' if n != 1 else ''}  (type from the default, otherwise Any)",
                    edits=edits)]


def _conf_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()).strip("_")


def _f_sec004(tg: Target):
    lit: ast.Constant = tg.node
    t = tg.t
    parent = tg.parent()
    name = None
    if isinstance(parent, ast.Assign) and len(parent.targets) == 1:
        tgt = parent.targets[0]
        name = tgt.id if isinstance(tgt, ast.Name) else tgt.attr if isinstance(tgt, ast.Attribute) else None
    elif isinstance(parent, ast.AnnAssign) and isinstance(parent.target, ast.Name):
        name = parent.target.id
    elif isinstance(parent, ast.keyword):
        name = parent.arg
    elif isinstance(parent, ast.Dict):
        i = next((n for n, v in enumerate(parent.values) if v is lit), None)
        key = parent.keys[i] if i is not None else None
        name = key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else None
    elif isinstance(parent, ast.arguments):
        pos = parent.posonlyargs + parent.args
        defaults = parent.defaults
        for arg, d in zip(pos[len(pos) - len(defaults):], defaults):
            if d is lit:
                name = arg.arg
        for arg, d in zip(parent.kwonlyargs, parent.kw_defaults):
            if d is lit:
                name = arg.arg
    elif isinstance(parent, ast.BoolOp) and isinstance(parent.op, ast.Or) and parent.values[-1] is lit \
            and len(parent.values) >= 2:
        a = t.span(parent)[0]
        b = t.span(parent.values[-2])[1]
        return [FixSpec("remove_fallback", "Remove the hardcoded fallback  (the value must come from site config)",
                        edits=[(t.span(parent)[0], t.span(parent)[1], t.source[a:b])], preferred=True)]
    elif isinstance(parent, ast.Call) and len(parent.args) == 2 and parent.args[1] is lit \
            and isinstance(parent.func, ast.Attribute) and parent.func.attr in ("get", "getenv"):
        return [FixSpec("remove_default", "Remove the hardcoded default  (the value must come from config / environment)",
                        edits=delete_span(t, *t.span(lit)), preferred=True)]
    if not name or not name_says_secret(name):
        return []
    key = _conf_key(name)
    a, b = t.span(lit)
    return [FixSpec("use_site_config", f'Read it from site_config.json: frappe.conf.get("{key}")  (add the value there first)',
                    edits=[(a, b, f'frappe.conf.get("{key}")')] + ensure_import(t, tg.tree, "frappe"))]


def _f_perf06(tg: Target):
    call: ast.Call = tg.node
    attr = tg.parent()
    if not (isinstance(attr, ast.Attribute) and attr.value is call and isinstance(attr.ctx, ast.Load)):
        return []                                         # the variable spelling: renaming every use is not mechanical
    up = tg.parent(attr)
    if isinstance(up, ast.Call) and up.func is attr:
        return []
    from doppio.frappe_lint.rules.perf_rules import get_doc_doctype_and_name
    pair = get_doc_doctype_and_name(call)
    if pair is None:
        return []
    t = tg.t
    a, b = t.span(attr)
    new = f'frappe.db.get_value({t.seg(pair[0])}, {t.seg(pair[1])}, "{attr.attr}")'
    return [FixSpec("use_get_value", "Use frappe.db.get_value(...)  (returns None, not an error, if the record is missing)",
                    edits=[(a, b, new)])]


def _replace_token_in_string(tg: Target, node: ast.Constant, unknown: str, suggestion: str):
    """The string literal with `unknown` (a whole word inside it) replaced by `suggestion`, quote style kept."""
    if not isinstance(node.value, str):
        return None
    new_value, n = re.subn(rf"(?<![\w.]){re.escape(unknown)}(?![\w])", suggestion, node.value, count=1)
    if not n:
        return None
    a, b = tg.t.span(node)
    q = tg.t.source[a] if tg.t.source[a:a + 1] in ('"', "'") else '"'
    return [(a, b, f"{q}{new_value}{q}")]


def _names_used_by(call: ast.Call) -> list[str]:
    """Field names the call mentions as literals: fields=[...], filters=..., order_by=..."""
    names: list[str] = []
    for kw in call.keywords:
        if kw.arg == "fields" and isinstance(kw.value, (ast.List, ast.Tuple)):
            names += [e.value.split(" as ")[0].strip() for e in kw.value.elts
                      if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        elif kw.arg == "filters":
            names += [n for n, _ in _filter_fieldnames(kw.value)]
        elif kw.arg == "order_by" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            names += [tok.strip().split(" ")[0] for tok in kw.value.value.split(",")
                      if tok.strip() and tok.strip().split(" ")[0].lower() not in ("asc", "desc")]
    return names


def _f_sch001(tg: Target):
    call: ast.Call = tg.node
    if not tg.fix or not call.args or not isinstance(call.args[0], ast.Constant):
        return []
    # difflib's "closest DocType" is a guess; only act on it when it also fits everything else the call says,
    # otherwise the fix would swap this error for a new SCH002/SCH003 on the wrong DocType
    if tg.schema is None or any(not tg.schema.has_field(tg.fix, n) for n in _names_used_by(call)):
        return []
    a, b = tg.t.span(call.args[0])
    q = tg.t.source[a] if tg.t.source[a:a + 1] in ('"', "'") else '"'
    return [FixSpec("did_you_mean", f"Change '{call.args[0].value}' to '{tg.fix}'",
                    edits=[(a, b, f"{q}{tg.fix}{q}")], preferred=True)]


def _f_sch002(tg: Target):
    call: ast.Call = tg.node
    unknown = (tg.detail or {}).get("unknown")
    if not tg.fix or not unknown:
        return []
    for kw in call.keywords:
        if kw.arg == "fields" and isinstance(kw.value, (ast.List, ast.Tuple)):
            for elt in kw.value.elts:
                if isinstance(elt, ast.Constant):
                    edits = _replace_token_in_string(tg, elt, unknown, tg.fix)
                    if edits:
                        return [FixSpec("did_you_mean", f"Change '{unknown}' to '{tg.fix}'", edits=edits, preferred=True)]
    return []


def _f_sch003(tg: Target):
    unknown = (tg.detail or {}).get("unknown")
    if not tg.fix or not unknown:
        return []
    edits = _replace_token_in_string(tg, tg.node, unknown, tg.fix)
    if not edits:
        return []
    return [FixSpec("did_you_mean", f"Change '{unknown}' to '{tg.fix}'", edits=edits, preferred=True)]


_BUILDERS: dict[str, Callable[[Target], list]] = {
    "FRP-API001": _f_api001, "FRP-SEC002": _f_sec002, "FRP-ERR001": _f_err001, "FRP-ERR003": _f_err003,
    "FRP-OBS001": _f_obs001, "FRP-TXN001": _f_txn001, "FRP-TXN002": _f_txn002, "FRP-PERF02": _f_perf02,
    "FRP-NET001": _f_net001, "FRP-CACHE001": _f_cache001, "FRP-PERF05": _f_perf05, "FRP-API002": _f_api002,
    "FRP-SEC004": _f_sec004, "FRP-PERF06": _f_perf06, "FRP-SCH001": _f_sch001, "FRP-SCH002": _f_sch002,
    "FRP-SCH003": _f_sch003,
}


# ------------------------------------------------------------------ suppression
def _lines_inside_strings(source: str) -> set[int]:
    """1-based line numbers that start INSIDE a multi-line string (a comment can't be inserted there)."""
    inside: set[int] = set()
    fstart = getattr(tokenize, "FSTRING_START", None)       # 3.12+ tokenizes f-strings in pieces
    fend = getattr(tokenize, "FSTRING_END", None)
    stack: list[int] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.STRING and tok.end[0] > tok.start[0]:
                inside.update(range(tok.start[0] + 1, tok.end[0] + 1))
            elif fstart is not None and tok.type == fstart:
                stack.append(tok.start[0])
            elif fend is not None and tok.type == fend and stack:
                first = stack.pop()
                if tok.end[0] > first:
                    inside.update(range(first + 1, tok.end[0] + 1))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return inside


def suppression_spec(tg: Target) -> FixSpec | None:
    t = tg.t
    line = tg.line
    if not 0 < line <= len(t.lines):
        return None
    above = t.lines[line - 2] if line >= 2 else ""
    if line in _lines_inside_strings(t.source) or above.rstrip().endswith("\\"):
        return None
    text = t.lines[line - 1]
    indent = text[:len(text) - len(text.lstrip())]
    offset = t.starts[line - 1]
    rule_id = tg.rule_id

    def build(answer):
        reason = _one_line(answer, "a reason", 200)
        return [(offset, offset, f"{indent}# frappe-lint: ignore[{rule_id}] {reason}\n")]

    return FixSpec("suppress", f"Suppress {rule_id} with a reason...",
                   prompt=_prompt("text", f"Suppress {rule_id}",
                                  "Why is this fine? (a reason is required; it is written next to the code)", ""),
                   build=build)


def _f_meta001(tg: Target):
    t = tg.t
    line = tg.line
    if not 0 < line <= len(t.lines):
        return []
    m = re.search(r"#\s*frappe-lint:\s*ignore\[(FRP-[A-Z]+[0-9]+)\]\s*$", t.lines[line - 1])
    if not m:
        return []
    end = t.starts[line - 1] + len(t.lines[line - 1].rstrip())

    def build(answer):
        return [(end, end, " " + _one_line(answer, "a reason", 200))]

    return [FixSpec("add_reason", "Add the missing reason...",
                    prompt=_prompt("text", "Reason for the suppression",
                                   f"Why is ignoring {m.group(1)} fine here?", ""),
                    build=build, preferred=True)]


# every rule that gets the generic "Suppress with a reason" action (CFG rules have their own fixes)
_NO_SUPPRESS = {"FRP-META001"}


# ------------------------------------------------------------------ public API
def _context(source: str, rule_id: str, line: int, col: int | None, end, fix, detail, schema) -> Target | None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    parents = {id(c): p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    node = _locate(tree, rule_id, line, col, end)
    return Target(_Text(source), tree, node, parents, rule_id, line, fix, detail, schema)


def fixes_for_finding(source: str, rule_id: str, line: int, col: int | None = None, end: tuple | None = None,
                      *, fix: str | None = None, detail: dict | None = None, schema=None,
                      allow_input: bool = True) -> list[FixSpec]:
    """Every fix on offer for one finding. `allow_input=False` drops the ones that must ask the user
    first (for a client too old to show the prompt)."""
    if rule_id.startswith("FRP-CFG"):
        return []
    tg = _context(source, rule_id, line, col, end, fix, detail, schema)
    if tg is None:
        return []
    specs: list[FixSpec] = []
    if rule_id == "FRP-META001":
        specs += _f_meta001(tg)
    else:
        builder = _BUILDERS.get(rule_id)
        if builder is not None and tg.node is not None:
            specs += builder(tg)
        if rule_id not in _NO_SUPPRESS and (sup := suppression_spec(tg)) is not None:
            specs.append(sup)
    if not allow_input:
        specs = [s for s in specs if s.prompt is None]
    return specs


def resolve_input_fix(source: str, rule_id: str, fix_id: str, line: int, col: int | None, end: tuple | None,
                      answer, *, fix: str | None = None, detail: dict | None = None, schema=None) -> list:
    """The edits for a fix that asked a question. Raises FixInputError with a plain-words reason when the
    answer is unusable, LookupError when the finding or the fix no longer exists (the file changed)."""
    for spec in fixes_for_finding(source, rule_id, line, col, end, fix=fix, detail=detail, schema=schema):
        if spec.fix_id == fix_id and spec.build is not None:
            return spec.build(answer)
    raise LookupError("this finding has changed since the fix was offered -- save the file and try again")


def prompt_for(source: str, rule_id: str, fix_id: str, line: int, col: int | None, end: tuple | None,
               *, fix: str | None = None, detail: dict | None = None, schema=None) -> dict | None:
    for spec in fixes_for_finding(source, rule_id, line, col, end, fix=fix, detail=detail, schema=schema):
        if spec.fix_id == fix_id and spec.prompt is not None:
            return spec.prompt
    return None
