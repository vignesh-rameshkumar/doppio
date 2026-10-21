"""
Tier 4: outbound network calls. Needs only the AST of one file.
"""
from __future__ import annotations

import ast

from doppio.frappe_lint.engine import FrappeRule, rule, safe_unparse

_HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "request"}


def _requests_names(tree: ast.AST):
    """(names the `requests` module is bound to, names bound to its Session class, names of its
    verb functions imported directly) -- so `import requests as rq`, `from requests import post`
    and `from requests import Session as S` are all understood."""
    modules, session_classes, verb_funcs = set(), set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "requests":
                    modules.add(alias.asname or "requests")
        elif isinstance(node, ast.ImportFrom) and node.module == "requests" and node.level == 0:
            for alias in node.names:
                bound = alias.asname or alias.name
                if alias.name in _HTTP_VERBS:
                    verb_funcs[bound] = alias.name
                elif alias.name in ("Session", "session"):
                    session_classes.add(bound)
    return modules, session_classes, verb_funcs


@rule(id="FRP-NET001", severity="warn")
class RequestWithoutTimeout(FrappeRule):
    """`requests.get/post/put/patch/delete/head/options/request(...)` (or the same on a
    `requests.Session()`) with no `timeout=`.

    `requests` waits forever by default. A third party that accepts the connection and then goes
    quiet pins the calling worker until the web server kills it -- every other request on that
    worker waits, or fails, meanwhile. One slow vendor API can take an entire site down.

    A call that passes `**kwargs` is not flagged (the timeout may be inside). Not checked:
    `urllib`, `httpx`, and HTTP helpers wrapped by another function (including
    `frappe.integrations.utils.make_*_request`)."""

    def run(self):
        modules, session_classes, verb_funcs = _requests_names(self.ctx.tree)
        if not (modules or session_classes or verb_funcs):
            return []
        session_vars: set[str] = set()
        for node in ast.walk(self.ctx.tree):
            value = None
            if isinstance(node, ast.Assign):
                value, targets = node.value, node.targets
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                value, targets = node.value, [node.target]
            elif isinstance(node, ast.withitem) and node.optional_vars is not None:
                value, targets = node.context_expr, [node.optional_vars]
            if value is not None and self._makes_session(value, modules, session_classes):
                session_vars.update(t.id for t in targets if isinstance(t, ast.Name))

        for node in ast.walk(self.ctx.tree):
            if not isinstance(node, ast.Call):
                continue
            verb = self._verb(node.func, modules, verb_funcs, session_vars)
            if verb is None:
                continue
            if any(kw.arg == "timeout" or kw.arg is None for kw in node.keywords):
                continue
            self.findings.append(self.ctx.diag(
                node,
                f"'{safe_unparse(node.func)}(...)' has no timeout -- requests waits forever by default, so a "
                f"vendor that stops answering ties up this worker; add timeout=<seconds> (for example timeout=30)",
                self.rule_id, self.default_severity))
        return self.findings

    @staticmethod
    def _makes_session(value: ast.AST, modules, session_classes) -> bool:
        if not isinstance(value, ast.Call):
            return False
        f = value.func
        if isinstance(f, ast.Attribute) and f.attr in ("Session", "session") \
                and isinstance(f.value, ast.Name) and f.value.id in modules:
            return True
        return isinstance(f, ast.Name) and f.id in session_classes

    @staticmethod
    def _verb(func: ast.AST, modules, verb_funcs, session_vars) -> str | None:
        if isinstance(func, ast.Attribute) and func.attr in _HTTP_VERBS and isinstance(func.value, ast.Name) \
                and (func.value.id in modules or func.value.id in session_vars):
            return func.attr
        if isinstance(func, ast.Name) and func.id in verb_funcs:
            return verb_funcs[func.id]
        return None
