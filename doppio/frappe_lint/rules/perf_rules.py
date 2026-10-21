"""
Tier 4: performance patterns that need only the AST of one file, no
schema or cross-file index -- but still need real structural understanding
(is this call inside a loop? does it already bound its result set?), not
a text pattern. FRP-PERF04 is the exception: it uses the project call
graph, because the query isn't in the loop -- it's one function call away.
"""
from __future__ import annotations

import ast
import re

from doppio.frappe_lint.engine import (
    DB_QUERY_CALLS, LOOPS, FrappeRule, RuleContext, loop_word, per_iteration_nodes, rule, safe_unparse,
    walk_own_scope,
)

_UNBOUNDED_CALL_NAMES = {
    "frappe.get_all", "frappe.get_list", "frappe.db.get_all", "frappe.db.get_list",
}
_LIMIT_KWARGS = {"limit_page_length", "limit", "page_length"}

# A field-list element that IS "select everything": `*`, or a table-qualified
# `tabX.*` / `` `tabX`.* `` / `alias.*`. Deliberately anchored on both ends --
# a field like "count(*) as count" or "sum(a*b)" contains a `*` but is an
# aggregate, not select-all (a real shape in the reference bench), and must
# never match.
_SELECT_ALL = re.compile(r"^\s*(?:(?:`[^`]+`|[A-Za-z_]\w*)\.)?\*\s*$")


def _select_all_node(call: ast.Call):
    """The literal in this call's `fields=` that selects every column, or None.

    Only the `fields=` keyword. Frappe also accepts fields as the first
    positional argument after the doctype, but that's ambiguous with a
    positional filter triple (["status", "=", "*"]) and no code surveyed
    spells it that way, so it is not checked. `fields` given as a variable
    can't be resolved statically and is skipped."""
    for kw in call.keywords:
        if kw.arg != "fields":
            continue
        value = kw.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return value if _SELECT_ALL.match(value.value) else None
        if isinstance(value, (ast.List, ast.Tuple)):
            for elt in value.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str) \
                        and _SELECT_ALL.match(elt.value):
                    return elt
    return None

@rule(id="FRP-PERF01", severity="error")
class DbCallInsideLoop(FrappeRule):
    """A DB read/write call written directly in a for/while loop body, or in
    the element / `if` of a comprehension or generator expression --
    runs once per iteration (N+1) instead of once, bulk-fetched before the
    loop. Doesn't flag doc.save()/doc.insert() on already-fetched records
    (see engine.DB_QUERY_CALLS), and doesn't flag a query in the loop's
    iterable or else clause (or a comprehension's first `for ... in`),
    which run once. A query hidden inside a helper the loop calls is
    FRP-PERF04's job."""

    def run(self):
        seen_ids: set[int] = set()
        for loop in ast.walk(self.ctx.tree):
            if not isinstance(loop, LOOPS):
                continue
            for node in per_iteration_nodes(loop):
                if not isinstance(node, ast.Call):
                    continue
                fn_name = safe_unparse(node.func)
                if fn_name not in DB_QUERY_CALLS:
                    continue
                if id(node) in seen_ids:
                    continue  # already reported via an outer loop's walk (nested loops)
                seen_ids.add(id(node))
                msg = (f"'{fn_name}(...)' runs a DB query on every {loop_word(loop)} iteration (N+1) -- "
                       f"fetch this in bulk before the {loop_word(loop)} instead")
                self.findings.append(self.ctx.diag(node, msg, self.rule_id, self.default_severity))
        return self.findings


@rule(id="FRP-PERF04", severity="error", needs=["project"])
class LoopCallsQueryingHelper(FrappeRule):
    """A loop that calls a project function which itself runs a DB query
    (directly, or through other project functions) -- the same N+1 as
    FRP-PERF01, one call removed, so PERF01's "is there a query in the
    loop body" check can't see it.

    Severity is error, like PERF01: an N+1 is an N+1 whether the query is
    in the loop body or one call down. The cost of that policy is that this
    rule says "may query", not "always queries" -- a helper with an early
    return is flagged on its worst path, and a loop over a handful of items
    is flagged like a loop over thousands. When that's a false alarm for a
    specific call, suppress it with a reason, on or just above the call
    (`# frappe-lint: ignore[FRP-PERF04] <why this loop is small/bounded>`);
    if it's noisy for a whole app, downgrade it in frappe_lint.toml. Both
    leave a visible trace; silently ignoring an error does not.

    Known limits, all in the direction of missing a finding rather than
    accusing a call that isn't ours:
      - Only plain-name calls resolve (`helper(x)`). `self.method()` and
        `obj.method()` don't -- the receiver's type is unknown.
      - Only module-level functions, and only ones the call can be traced
        to: defined in the same file, or imported from inside this app.
        Names from other apps, star-imports and builtins are skipped.
      - A function that uses a cache (a `*cache*` decorator, any `*cache*`
        call, or a `*cache*`-named parameter -- a memo dict the caller
        passes in) is treated as not querying.
      - Comprehensions and generator expressions count as loops, same as
        for/while: `[helper(x) for x in xs]` is flagged like the for-loop
        spelling of it."""

    def run(self):
        project = self.ctx.project
        if project is None:
            return []
        seen_ids: set[int] = set()
        for loop in ast.walk(self.ctx.tree):
            if not isinstance(loop, LOOPS):
                continue
            for node in per_iteration_nodes(loop):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                    continue
                if id(node) in seen_ids:
                    continue
                chain = project.querying_chain(project.resolve_call(self.ctx.path, node.func.id))
                if not chain:
                    continue
                seen_ids.add(id(node))
                if len(chain) == 1:
                    how = "runs a DB query"
                else:
                    how = "reaches a DB query via " + " -> ".join(f"{n}()" for n in chain)
                msg = (f"'{node.func.id}()' {how}, and is called on every {loop_word(loop)} iteration (N+1) -- "
                       f"consider fetching what it needs in bulk before the {loop_word(loop)}")
                self.findings.append(self.ctx.diag(node, msg, self.rule_id, self.default_severity))
        return self.findings


@rule(id="FRP-PERF02", severity="info")
class UnboundedGetAll(FrappeRule):
    """get_all/get_list/db.get_all/db.get_list with no limit -- fine on a
    small table today, loads the whole table into memory as it grows.
    Deliberately doesn't touch frappe.db.count() or similar, which are
    legitimately unbounded by design."""

    def visit_Call(self, node: ast.Call, ctx: RuleContext):
        fn_name = safe_unparse(node.func)
        if fn_name not in _UNBOUNDED_CALL_NAMES:
            return None
        kwargs = {kw.arg for kw in node.keywords}
        if kwargs & _LIMIT_KWARGS:
            return None
        msg = (f"'{fn_name}(...)' has no limit -- an unbounded result set can load the "
               f"entire table into memory as the underlying data grows; add "
               f"limit_page_length=<n> (or paginate)")
        return ctx.diag(node, msg, self.rule_id, self.default_severity)


@rule(id="FRP-PERF05", severity="warn")
class SelectAllColumns(FrappeRule):
    """get_all/get_list/db.get_all/db.get_list with `fields=["*"]` (or the
    string `fields="*"`, or a table-qualified `tabX.*`) -- selects every
    column of the DocType.

    Why it costs something: the query returns, and Python then materializes,
    every column of every row, including long-text, JSON and attachment
    columns nothing here reads -- and it can't be served from an index alone.
    It also quietly gets heavier every time someone adds a column to the
    DocType. Listing the fields the code uses makes the data contract
    explicit and the query as narrow as it needs to be.

    A finding is one per call, anchored on the `*` literal itself. Some `*`
    are deliberate -- a backup or export command that must copy every column
    -- and the message says how to record that rather than pretending the
    rule knows better.

    Not checked: `fields` passed as a variable or positionally,
    `frappe.db.get_value(doctype, name, "*")`, and `fields` lists inside
    config-registry dicts. `count(*)`-style aggregates are not select-all
    and never fire."""

    def visit_Call(self, node: ast.Call, ctx: RuleContext):
        fn_name = safe_unparse(node.func)
        if fn_name not in _UNBOUNDED_CALL_NAMES:
            return None
        star = _select_all_node(node)
        if star is None:
            return None
        msg = (f"'{fn_name}(...)' selects every column ({safe_unparse(star)}) -- list only the "
               f"fields you use, e.g. fields=[\"name\", \"status\"]; if every column really is "
               f"needed (a backup, say), add `# frappe-lint: ignore[FRP-PERF05] <reason>` on or just "
               f"above this line")
        return ctx.diag(star, msg, self.rule_id, self.default_severity)


# ------------------------------------------------------------------ FRP-PERF06
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
_STANDARD_NOT_WORTH_IT = {"name", "doctype"}    # `.name` of a doc you just fetched BY name; `.doctype` is a constant


_TABLE_FIELDNAMES_CACHE: dict[int, set] = {}


def _all_table_fieldnames(schema) -> set:
    cached = _TABLE_FIELDNAMES_CACHE.get(id(schema))
    if cached is None:
        cached = {m.fieldname for info in schema.doctypes.values() for m in info.meta.values()
                  if m.fieldtype in ("Table", "Table MultiSelect")}
        _TABLE_FIELDNAMES_CACHE.clear()          # one schema at a time; the LSP rebuilds it on reload
        _TABLE_FIELDNAMES_CACHE[id(schema)] = cached
    return cached


def get_doc_doctype_and_name(call: ast.Call):
    """(doctype node, name node) of `frappe.get_doc("DocType", name)` /
    `frappe.get_doc(doctype=..., name=...)`; None for anything that builds a NEW doc
    (`get_doc({...})`, `get_doc(**kw)`), a single document (`get_doc("Settings")`), or a
    spelling too odd to rewrite."""
    if safe_unparse(call.func) != "frappe.get_doc" or any(kw.arg is None for kw in call.keywords):
        return None
    kw = {k.arg: k.value for k in call.keywords}
    args = list(call.args)
    if len(args) == 2 and not kw:
        doctype, name = args
    elif not args and set(kw) == {"doctype", "name"}:
        doctype, name = kw["doctype"], kw["name"]
    else:
        return None
    if isinstance(doctype, ast.Dict) or isinstance(name, ast.Starred):
        return None
    return doctype, name


@rule(id="FRP-PERF06", severity="warn")
class GetDocForOneField(FrappeRule):
    """`frappe.get_doc(doctype, name)` used only to read ONE field.

    `get_doc` loads the whole row, then a second query per child table, and builds a controller
    object; `frappe.db.get_value(doctype, name, "field")` is one narrow query. On a DocType with
    child tables the difference is several queries and most of the data thrown away.

    Two shapes are flagged, on the `get_doc` call:
      - read straight off it:  `frappe.get_doc("Project", p).status`
      - kept in a variable that the rest of the function only uses as `doc.status` -- one
        attribute, read; never passed on, called (`doc.save()`), assigned to, indexed, returned.

    Precision rules (each from a real way this goes wrong):
      - the attribute must be a real column of the DocType when the DocType is a literal that the
        schema knows -- a child table (`doc.items`) or a controller property needs the full
        document, so it is never flagged; when the DocType is only known at runtime, a name that is
        a child table in ANY DocType is not flagged either;
      - `get_cached_doc`, `get_doc({...})` (creates a document), `get_doc("Single Doctype")`
        and a `get_doc` inside a `try` that catches DoesNotExistError (the code uses the exception
        as control flow, which `get_value` would silently turn into None) are not flagged;
      - reading `.name` / `.doctype` is not flagged -- they aren't "a field you fetched".
    """

    def run(self):
        ctx = self.ctx
        reported: set[int] = set()
        for scope in [ctx.tree] + [n for n in ast.walk(ctx.tree) if isinstance(n, _FUNCS)]:
            self._direct(scope, reported)
            if not isinstance(scope, ast.Module):
                self._via_variable(scope, reported)
        return self.findings

    # -- shared -------------------------------------------------------
    def _field_ok(self, call: ast.Call, field: str) -> bool:
        if field in _STANDARD_NOT_WORTH_IT or field.startswith("_"):
            return False
        pair = get_doc_doctype_and_name(call)
        if pair is None or self._catches_does_not_exist(call):
            return False
        doctype = pair[0]
        schema = self.ctx.schema
        if isinstance(doctype, ast.Constant) and isinstance(doctype.value, str) and schema is not None \
                and doctype.value in schema:
            return field in schema.column_names(doctype.value)
        # DocType only known at runtime. Without a schema there is nothing to judge by; with one, stay
        # quiet when ANY DocType has a child table of this name -- `get_doc(doc.doctype, doc.name).responses`
        # is exactly that, and 3 of the 28 first-run hits in the reference bench were.
        return schema is not None and field not in _all_table_fieldnames(schema)

    def _catches_does_not_exist(self, call: ast.Call) -> bool:
        for anc in self.ctx.ancestors(call):
            if isinstance(anc, _FUNCS + (ast.ClassDef,)):
                return False
            if isinstance(anc, ast.Try) and any(
                    h.type is not None and "DoesNotExistError" in safe_unparse(h.type) for h in anc.handlers):
                return True
        return False

    def _report(self, call: ast.Call, field: str, reported: set):
        if id(call) in reported:
            return
        reported.add(id(call))
        doctype, name = get_doc_doctype_and_name(call)
        self.findings.append(self.ctx.diag(
            call,
            f"'frappe.get_doc(...)' loads the whole document and every child table just to read '{field}' -- "
            f"use frappe.db.get_value({safe_unparse(doctype)}, {safe_unparse(name)}, \"{field}\")",
            self.rule_id, self.default_severity))

    # -- frappe.get_doc(...).field -----------------------------------
    def _direct(self, scope, reported):
        for node in walk_own_scope(scope):
            if not (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
                    and isinstance(node.value, ast.Call)):
                continue
            parent = self.ctx.parents.get(id(node))
            if isinstance(parent, ast.Call) and parent.func is node:
                continue                                   # frappe.get_doc(...).method() -- needs the controller
            if self._field_ok(node.value, node.attr):
                self._report(node.value, node.attr, reported)

    @staticmethod
    def _used_in_nested_scope(func, var: str) -> bool:
        """A closure / lambda that mentions the variable might do anything with it."""
        for node in walk_own_scope(func):
            if isinstance(node, _FUNCS + (ast.Lambda, ast.ClassDef)) and any(
                    isinstance(n, ast.Name) and n.id == var for n in ast.walk(node)):
                return True
        return False

    # -- doc = frappe.get_doc(...); ... doc.field ... ---------------
    def _via_variable(self, func, reported):
        assigns: dict[str, list[ast.Assign]] = {}
        stores: dict[str, int] = {}
        for node in walk_own_scope(func):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                stores[node.id] = stores.get(node.id, 0) + 1
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                    and isinstance(node.value, ast.Call) and get_doc_doctype_and_name(node.value):
                assigns.setdefault(node.targets[0].id, []).append(node)
        args = {a.arg for a in func.args.posonlyargs + func.args.args + func.args.kwonlyargs}
        for var, found in assigns.items():
            if len(found) != 1 or stores.get(var, 0) != 1 or var in args:
                continue                                   # reassigned / rebound: not worth reasoning about
            attrs: set[str] = set()
            clean = not self._used_in_nested_scope(func, var)
            for node in walk_own_scope(func):
                if not clean:
                    break
                if isinstance(node, ast.Name) and node.id == var and isinstance(node.ctx, ast.Load):
                    parent = self.ctx.parents.get(id(node))
                    grand = self.ctx.parents.get(id(parent)) if parent is not None else None
                    if not (isinstance(parent, ast.Attribute) and parent.value is node
                            and isinstance(parent.ctx, ast.Load)
                            and not (isinstance(grand, ast.Call) and grand.func is parent)):
                        clean = False
                        break
                    attrs.add(parent.attr)
            if clean and len(attrs) == 1:
                field = next(iter(attrs))
                if self._field_ok(found[0].value, field):
                    self._report(found[0].value, field, reported)


# ------------------------------------------------------------------ FRP-PERF07
_GET_VALUE_CALLS = {"frappe.db.get_value", "frappe.get_value", "frappe.db.get_values"}
# Anything that can change what the second read would return, or end the unit of work.
_WRITES_BETWEEN = {"frappe.db.set_value", "frappe.db.sql", "frappe.db.delete", "frappe.delete_doc",
                   "frappe.db.commit", "frappe.db.rollback", "frappe.db.truncate", "frappe.db.bulk_update"}
_WRITE_METHODS = {"save", "insert", "submit", "cancel", "delete", "db_set", "db_update", "reload", "update_child_table"}


def _positional_key(call: ast.Call):
    """(doctype text, name/filters text) of a get_value call, or None when there aren't two
    positional arguments or one of them calls a function (its value can change between reads)."""
    if len(call.args) < 2 or any(isinstance(a, ast.Starred) for a in call.args[:2]):
        return None
    key_nodes = call.args[:2]
    if any(isinstance(n, ast.Call) for k in key_nodes for n in ast.walk(k)):
        return None
    return tuple(safe_unparse(k) for k in key_nodes), key_nodes


def _branch_path(ctx: RuleContext, node: ast.AST, stop: ast.AST) -> list:
    """[(if/try/match node id, branch label), ...] from `stop` down to `node` -- two reads whose
    paths take different branches of the same `if` can never both run."""
    path, child = [], node
    for anc in ctx.ancestors(node):
        if isinstance(anc, ast.If):
            if any(child is c for c in anc.body):
                path.append((id(anc), "body"))
            elif any(child is c for c in anc.orelse):
                path.append((id(anc), "orelse"))
        elif isinstance(anc, ast.Try):
            for label, block in (("body", anc.body), ("orelse", anc.orelse), ("final", anc.finalbody)):
                if any(child is c for c in block):
                    path.append((id(anc), label))
            for i, h in enumerate(anc.handlers):
                if any(child is c for c in h.body) or child is h:
                    path.append((id(anc), f"handler{i}"))
        if anc is stop:
            break
        child = anc
    return path


def _returns_before_reaching(ctx: RuleContext, first: ast.AST, later: ast.AST, stop: ast.AST) -> bool:
    """`first` sits in a branch that always ends in return/raise and `later` is outside it: after
    `first` the function leaves, so `later` never runs in the same call."""
    later_ancestors = {id(a) for a in ctx.ancestors(later)}
    child = first
    for anc in ctx.ancestors(first):
        blocks = []
        if isinstance(anc, ast.If):
            blocks = [anc.body, anc.orelse]
        elif isinstance(anc, ast.Try):
            blocks = [anc.body] + [h.body for h in anc.handlers] + [anc.orelse]
        for block in blocks:
            if block and any(child is st for st in block) and isinstance(block[-1], (ast.Return, ast.Raise)) \
                    and not any(id(st) in later_ancestors or st is later for st in block):
                return True
        if anc is stop:
            break
        child = anc
    return False


def _exclusive(a: list, b: list) -> bool:
    da = dict(a)
    return any(k in da and da[k] != label for k, label in b)


@rule(id="FRP-PERF07", severity="warn")
class RepeatedGetValue(FrappeRule):
    """The same record read with `frappe.db.get_value` more than once in one function.

        status = frappe.db.get_value("Project", p, "status")
        owner  = frappe.db.get_value("Project", p, "owner")      # <-- second query, same row

    Each call is a round trip; one call for all the fields gets the same answer:
    `frappe.db.get_value("Project", p, ["status", "owner"], as_dict=True)`.

    Flagged on the 2nd and later reads. "The same record" is judged by the TEXT of the first two
    arguments, so `get_value("Project", p, ...)` twice matches, and a different variable doesn't.
    The rule stays out of the way when the second read could legitimately differ or never run:
      - a name used in the key is reassigned between the reads;
      - something that writes (`db.set_value`, `db.sql`, `doc.save()`, `commit`, ...) sits between them;
      - the reads are in different branches of one `if` / `try` (only one ever runs);
      - an argument is a function call (`get_value("Project", get_name(), ...)`);
      - the key isn't two positional arguments (keyword-only spellings aren't compared).
    Reads in a loop are PERF01's job; this rule is about one pass through a function."""

    def run(self):
        ctx = self.ctx
        for scope in [n for n in ast.walk(ctx.tree) if isinstance(n, _FUNCS)]:
            self._check(scope)
        return self.findings

    def _check(self, func):
        groups: dict[tuple, list[tuple[ast.Call, list]]] = {}
        stores: list[tuple[int, str]] = []      # (line, name) of every (re)binding in this function
        writes: list[int] = []
        for node in walk_own_scope(func):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                stores.append((node.lineno, node.id))
            elif isinstance(node, ast.Call):
                name = safe_unparse(node.func)
                if name in _WRITES_BETWEEN or (isinstance(node.func, ast.Attribute) and node.func.attr in _WRITE_METHODS):
                    writes.append(node.lineno)
                elif name in _GET_VALUE_CALLS:
                    key = _positional_key(node)
                    if key is not None:
                        groups.setdefault(key[0], []).append((node, key[1]))
        for key, calls in groups.items():
            if len(calls) < 2:
                continue
            calls.sort(key=lambda c: (c[0].lineno, c[0].col_offset))
            names = {n.id for k in calls[0][1] for n in ast.walk(k) if isinstance(n, ast.Name)}
            first = calls[0][0]
            first_path = _branch_path(self.ctx, first, func)
            for call, _ in calls[1:]:
                lo, hi = first.lineno, call.lineno
                if any(lo <= ln <= hi for ln in writes):
                    continue
                if any(lo < ln <= hi and nm in names for ln, nm in stores):
                    continue
                if _exclusive(first_path, _branch_path(self.ctx, call, func)) \
                        or _returns_before_reaching(self.ctx, first, call, func):
                    continue
                self.findings.append(self.ctx.diag(
                    call,
                    f"'{safe_unparse(call.func)}({key[0]}, {key[1]}, ...)' reads the same record already read on "
                    f"line {first.lineno} -- fetch all the fields in one call: "
                    f"frappe.db.get_value({key[0]}, {key[1]}, [\"field_a\", \"field_b\"], as_dict=True)",
                    self.rule_id, self.default_severity))
