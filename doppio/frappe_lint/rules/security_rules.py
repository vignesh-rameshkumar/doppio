"""
Tier 1, and the hardest rule in the set: SQL injection via a
dynamically-built frappe.db.sql() string.

Deliberately NOT a "db.sql() called with an f-string" pattern match --
that shape alone was rejected early in this project because it flags safe
code. The reference case: an app's project-search endpoint builds its
WHERE clause as an f-string, but the f-string is assembled entirely from
string literals plus `+=`, and the one real user-supplied value only ever
reaches the query through a %(query)s bound placeholder -- never through
string interpolation. A bare pattern match calls that injection. It isn't.

So instead of matching syntax shape, this traces whether the *value
actually interpolated* into a dynamically-built SQL string can be reached
from a request-controlled source:
  - a parameter of a @frappe.whitelist()-decorated function, or
  - a direct read of frappe.form_dict / frappe.local.form_dict /
    frappe.request.args / frappe.local.request.args (always
    request-controlled, regardless of which function reads it).

Taint propagates through same-function variable assignment and
augmented assignment (`x = y`, `x += f"...{y}..."`) to a fixed point,
then is checked against the three ways a SQL string actually gets built
dynamically at (or resolvable from) the frappe.db.sql() call site: an
f-string, a `.format(...)` call, or a `%` operator. A plain string
literal -- even one built from a tainted value passed as a *bound*
parameter (`%(name)s` + a params dict) rather than interpolated into the
SQL text -- is never flagged, because binding is the actual fix, not
merely "did request data touch this function."

Known limitations, stated rather than silently shipped:
  - Intraprocedural only. If a whitelisted function passes its parameter
    into a helper, and the helper does its own unsafe interpolation with
    it, this rule won't connect the two -- that needs a call graph,
    which is future work, not this rule.
  - Only top-level (module-scope) function defs are treated as their own
    taint scope. A nested function reuses its enclosing function's taint
    set rather than getting its own -- Frappe API modules essentially
    never nest handlers, so this is a deliberate simplification, not an
    oversight.
"""
from __future__ import annotations

import ast

from doppio.frappe_lint.engine import FrappeRule, RuleContext, rule, is_whitelisted, safe_unparse

_TAINT_SOURCE_PREFIXES = (
    "frappe.form_dict", "frappe.local.form_dict",
    "frappe.request.args", "frappe.local.request.args",
)

_MAX_RESOLVE_DEPTH = 4


def _expr_touches_taint_source(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Attribute, ast.Subscript, ast.Call)):
            if safe_unparse(sub).startswith(_TAINT_SOURCE_PREFIXES):
                return True
    return False


def _expr_is_tainted(node: ast.AST, tainted_names: set[str]) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id in tainted_names:
            return True
    return _expr_touches_taint_source(node)


def _propagate_taint(func, seed: set[str]) -> set[str]:
    tainted = set(seed)
    changed = True
    while changed:
        changed = False
        for node in ast.walk(func):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name):
                name = node.targets[0].id
                if name not in tainted and _expr_is_tainted(node.value, tainted):
                    tainted.add(name)
                    changed = True
            elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                # x += y: tainted if x already was, or y newly is (e.g. base_sql
                # built purely from literals via += never gets marked -- correct,
                # since neither the prior value nor a plain-literal RHS is tainted)
                name = node.target.id
                if name not in tainted and _expr_is_tainted(node.value, tainted):
                    tainted.add(name)
                    changed = True
    return tainted


def _local_assignments(func) -> dict:
    """Last assignment per simple name -- used to resolve a bare Name
    passed straight to db.sql() back to the expression that built it."""
    out = {}
    for node in ast.walk(func):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            out[node.targets[0].id] = node.value
    return out


def _find_tainted_interpolation(sql_arg: ast.AST, tainted: set[str], locals_map: dict,
                                 depth: int = 0) -> str | None:
    if depth > _MAX_RESOLVE_DEPTH:
        return None
    if isinstance(sql_arg, ast.JoinedStr):
        for v in sql_arg.values:
            if isinstance(v, ast.FormattedValue) and _expr_is_tainted(v.value, tainted):
                return safe_unparse(v.value)
        return None
    if isinstance(sql_arg, ast.Call) and safe_unparse(sql_arg.func).endswith(".format"):
        for a in list(sql_arg.args) + [kw.value for kw in sql_arg.keywords]:
            if _expr_is_tainted(a, tainted):
                return safe_unparse(a)
        return None
    if isinstance(sql_arg, ast.BinOp) and isinstance(sql_arg.op, ast.Mod):
        if _expr_is_tainted(sql_arg.right, tainted):
            return safe_unparse(sql_arg.right)
        return None
    if isinstance(sql_arg, ast.Name) and sql_arg.id in locals_map:
        return _find_tainted_interpolation(locals_map[sql_arg.id], tainted, locals_map, depth + 1)
    return None


@rule(id="FRP-SEC001", severity="error")
class SqlInjectionRisk(FrappeRule):
    """frappe.db.sql() built with an f-string / .format() / % operator
    where the interpolated value traces back to a whitelisted function's
    parameter or a direct form_dict/request.args read -- not just any
    dynamically-built SQL string (see module docstring for why that
    distinction is the whole point of this rule)."""

    def run(self):
        for func in self.ctx.tree.body:
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            seed = set()
            if is_whitelisted(func):
                seed |= {a.arg for a in func.args.args}
                seed |= {a.arg for a in func.args.kwonlyargs}
            tainted = _propagate_taint(func, seed)
            locals_map = _local_assignments(func)

            for node in ast.walk(func):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                if safe_unparse(node.func) != "frappe.db.sql":
                    continue
                culprit = _find_tainted_interpolation(node.args[0], tainted, locals_map)
                if culprit:
                    msg = (f"frappe.db.sql() interpolates '{culprit}', which traces back to "
                           f"request-controlled input -- use a %(name)s placeholder and pass "
                           f"the value as a bound parameter instead")
                    self.findings.append(self.ctx.diag(node, msg, self.rule_id, self.default_severity))
        return self.findings


# --------------------------------------------------------------------------
# FRP-SEC004: credentials written into the source
# --------------------------------------------------------------------------
import re  # noqa: E402  (kept next to the rule that uses it)

# A name "says" it holds a credential when one of its WORDS is one of these (or an adjacent
# pair is `api key` / `private key` / ...). Matching words, not substrings, is what keeps
# `author` (contains "auth") and `tokenizer` from firing.
_SECRET_WORDS = {"password", "passwd", "pwd", "passphrase", "secret", "token", "apikey",
                 "credential", "credentials"}
_SECRET_PAIRS = {("api", "key"), ("private", "key"), ("access", "key"), ("secret", "key"),
                 ("auth", "key"), ("auth", "token"), ("client", "secret"), ("signing", "key"),
                 ("encryption", "key")}
# ... unless the LAST word says the value is about the credential rather than being one:
# `password_field = "password"`, `token_type = "Bearer"`, `api_key_header = "X-Api-Key"`.
_NOT_A_VALUE_WORDS = {"field", "label", "type", "name", "doctype", "url", "uri", "path", "header",
                      "prefix", "suffix", "length", "expiry", "ttl", "endpoint", "fieldname",
                      "column", "key_name", "regex", "pattern", "message", "msg", "placeholder"}
# Whatever the variable is called, a string that LOOKS like one of these is a credential.
_KNOWN_SECRET_SHAPES = re.compile(
    r"^(?:ghp_[A-Za-z0-9]{30,}|gho_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|sk_live_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_\-]{30,}"
    r"|-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----)")
_PLACEHOLDER = re.compile(r"(your[_-]|<|>|\{|\}|%|\$|xxx|changeme|change_me|example|placeholder|dummy|"
                          r"todo|redacted|\*\*\*|^\.\.\.$)", re.I)
_AUTH_HEADER_VALUE = re.compile(r"^(?:Bearer|Basic|Token)\s+[A-Za-z0-9._~+/=\-]{8,}$")
_SPLIT_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _words(name: str) -> list[str]:
    return [w.lower() for w in re.split(r"[^A-Za-z0-9]+", _SPLIT_CAMEL.sub("_", name)) if w]


def name_says_secret(name: str | None) -> bool:
    if not name or any(ch.isspace() for ch in name):    # a dict key with spaces is a DocType / label, not a variable
        return False
    words = _words(name)
    if not words or words[-1] in _NOT_A_VALUE_WORDS:
        return False
    if any(w in _SECRET_WORDS for w in words):
        return True
    return any(pair in _SECRET_PAIRS for pair in zip(words, words[1:]))


def _looks_like_a_secret_value(value: str) -> bool:
    """Is this string plausibly the credential itself, rather than a field name, a message, a URL
    or a placeholder? Biased toward silence: every clause below exists because a real line in the
    reference bench (`password_field = "password"`, `token = "reset_password_key"`, a login URL
    with `?token=`) would otherwise be a false alarm."""
    v = value.strip()
    if len(v) < 6 or any(ch.isspace() for ch in v) or "://" in v or _PLACEHOLDER.search(v):
        return False
    # a real credential has digits or symbols (or is long and mixed-case): that alone rules out
    # `reset_password_key` and `x-api-key`, which are names, not secrets
    return bool(re.search(r"\d", v) or re.search(r"[^A-Za-z0-9_.\-]", v)
                or (len(v) >= 16 and re.search(r"[a-z]", v) and re.search(r"[A-Z]", v)))


def _is_test_path(path: str) -> bool:
    p = path.replace("\\", "/")
    base = p.rsplit("/", 1)[-1]
    return base.startswith("test_") or base.endswith("_test.py") or "/tests/" in p


def _literal_in(value: ast.AST) -> ast.Constant | None:
    """The string literal that would end up as the credential: the value itself, or the literal
    fallback in `conf.get("k") or "LITERAL"` / `os.environ.get("K", "LITERAL")`."""
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value
    if isinstance(value, ast.BoolOp) and isinstance(value.op, ast.Or):
        last = value.values[-1]
        if isinstance(last, ast.Constant) and isinstance(last.value, str):
            return last
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) \
            and value.func.attr in ("get", "getenv") and len(value.args) == 2 \
            and isinstance(value.args[1], ast.Constant) and isinstance(value.args[1].value, str):
        return value.args[1]
    return None


@rule(id="FRP-SEC004", severity="error")
class HardcodedSecret(FrappeRule):
    """A password, token, API key or secret written into the source as a string literal.

    Source code is copied everywhere -- git history, CI logs, a laptop, a screenshot -- and a
    credential in it can't be rotated without a deploy. Credentials belong in
    `site_config.json` (read with `frappe.conf.get("name")`), a Password field on a Settings
    DocType (`get_password`), or the environment.

    Two ways to be flagged, both reported on the string literal itself:
      1. The NAME says it is a credential -- an assignment target, keyword argument, dict key or
         parameter default whose words include password / secret / token / api key / private key
         ... -- and the value looks like one (no spaces, not a URL, not a placeholder, and at
         least a digit or a symbol, so a plain field name never counts).
         A literal fallback counts too: `frappe.conf.get("k") or "hunter2"`.
      2. Whatever the name, the string has the shape of a well-known credential (a GitHub or AWS
         key, a Slack token, a PEM private key, `Bearer <token>`).

    Not checked: test files (`test_*.py`, `/tests/`), positional arguments
    (`login(user, "pw")`), and values built at runtime."""

    def run(self):
        if _is_test_path(self.ctx.path):
            return []
        seen: set[int] = set()

        def report(literal: ast.Constant, what: str):
            if id(literal) in seen:
                return
            seen.add(id(literal))
            self.findings.append(self.ctx.diag(
                literal,
                f"{what} is a credential written into the source -- move it to site_config.json "
                f"(`frappe.conf.get(\"...\")`), a Password field, or the environment, and rotate it "
                f"(it is already in git history)",
                self.rule_id, self.default_severity))

        def by_name(name: str | None, value: ast.AST):
            if not name_says_secret(name):
                return
            lit = _literal_in(value)
            if lit is not None and _looks_like_a_secret_value(lit.value):
                report(lit, f"'{name}'")

        for node in ast.walk(self.ctx.tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    by_name(_target_name(target), node.value)
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                by_name(_target_name(node.target), node.value)
            elif isinstance(node, ast.keyword):
                by_name(node.arg, node.value)
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        by_name(key.value, value)
                        if key.value.lower() == "authorization" and isinstance(value, ast.Constant) \
                                and isinstance(value.value, str) and _AUTH_HEADER_VALUE.match(value.value):
                            report(value, "'Authorization'")
            elif isinstance(node, ast.arguments):
                defaults = node.defaults
                for arg, default in zip(node.args[len(node.args) - len(defaults):], defaults):
                    by_name(arg.arg, default)
                for arg, default in zip(node.kwonlyargs, node.kw_defaults):
                    if default is not None:
                        by_name(arg.arg, default)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and _KNOWN_SECRET_SHAPES.match(node.value):
                report(node, "this string")
        return self.findings


def _target_name(target: ast.AST) -> str | None:
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant) \
            and isinstance(target.slice.value, str):
        return target.slice.value
    return None
