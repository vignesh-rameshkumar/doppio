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
    DB_QUERY_CALLS, FrappeRule, RuleContext, per_iteration_nodes, rule, safe_unparse,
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

_LOOPS = (ast.For, ast.AsyncFor, ast.While)


@rule(id="FRP-PERF01", severity="error")
class DbCallInsideLoop(FrappeRule):
    """A DB read/write call written directly in a for/while loop body --
    runs once per iteration (N+1) instead of once, bulk-fetched before the
    loop. Doesn't flag doc.save()/doc.insert() on already-fetched records
    (see engine.DB_QUERY_CALLS), and doesn't flag a query in the loop's
    iterable or else clause, which run once. A query hidden inside a
    helper the loop calls is FRP-PERF04's job."""

    def run(self):
        seen_ids: set[int] = set()
        for loop in ast.walk(self.ctx.tree):
            if not isinstance(loop, _LOOPS):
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
                msg = (f"'{fn_name}(...)' runs a DB query on every loop iteration (N+1) -- "
                       f"fetch this in bulk before the loop instead")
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
      - Comprehensions and generator expressions are loops too, but
        neither this rule nor PERF01 looks inside them yet."""

    def run(self):
        project = self.ctx.project
        if project is None:
            return []
        seen_ids: set[int] = set()
        for loop in ast.walk(self.ctx.tree):
            if not isinstance(loop, _LOOPS):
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
                msg = (f"'{node.func.id}()' {how}, and is called on every loop iteration (N+1) -- "
                       f"consider fetching what it needs in bulk before the loop")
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
