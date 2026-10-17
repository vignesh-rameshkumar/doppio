"""
Tier 4: rules about the shape of a @frappe.whitelist()'d endpoint's
signature. Needs only the AST of one file.
"""
from __future__ import annotations

import ast

from doppio.frappe_lint.engine import FrappeRule, RuleContext, is_whitelisted, rule

_RECEIVER_NAMES = ("self", "cls")


@rule(id="FRP-API002", severity="info")
class WhitelistedParamsUnannotated(FrappeRule):
    """A @frappe.whitelist()'d function with parameters that have no type
    annotation. One finding per function, anchored on the first
    unannotated parameter, naming all of them.

    Why bother: a whitelisted function's signature IS the endpoint's public
    contract -- callers send these arguments over HTTP. Annotations make that
    contract readable (and checkable) without reading the body.

    Scope, deliberately:
      - Every named parameter counts: positional, keyword-or-positional, and
        keyword-only, with or without a default. A leading `self`/`cls` on a
        whitelisted method is skipped.
      - `*args` / `**kwargs` are NOT counted. They have no useful type beyond
        `Any`, and annotating them is ceremony. A function whose only
        parameters are those is not flagged.
      - A function that takes no parameters is not flagged.
      - Return annotations are not checked.
      - The check is "is there an annotation", not "is it a good one":
        `x: Any` satisfies it."""

    def visit_FunctionDef(self, node, ctx: RuleContext):
        return self._check(node, ctx)

    def visit_AsyncFunctionDef(self, node, ctx: RuleContext):
        return self._check(node, ctx)

    def _check(self, node, ctx: RuleContext):
        if not is_whitelisted(node):
            return None
        params = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        if params and params[0].arg in _RECEIVER_NAMES:
            params = params[1:]
        missing = [p for p in params if p.annotation is None]
        if not missing:
            return None
        names = ", ".join(p.arg for p in missing)
        msg = (f"whitelisted '{node.name}' has parameters with no type annotation: {names} -- "
               f"annotate them (e.g. `{missing[0].arg}: str`)")
        return ctx.diag(missing[0], msg, self.rule_id, self.default_severity)
