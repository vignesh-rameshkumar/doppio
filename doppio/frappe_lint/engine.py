"""
Core engine: rule registry, diagnostic type, and the AST walk that drives
every Tier-B (Python-class) rule. Tier-A (YAML) rules are loaded separately
in yaml_engine.py and plug into the same Diagnostic/Context shapes.
"""
from __future__ import annotations

import ast
import os
from dataclasses import dataclass, field
from difflib import get_close_matches

from doppio.frappe_lint.schema import SchemaIndex


@dataclass
class Diagnostic:
    rule_id: str
    message: str
    file: str
    line: int
    severity: str = "warn"   # error | warn | info | off
    fix: str | None = None
    origin: str = "py"       # "py" or "yaml", for provenance in reports
    # Precise span, when the anchor node had one (every ast node does in
    # Python 3.8+) -- 0-indexed column, matching ast's own col_offset and
    # LSP's Position.character, so no off-by-one translation is needed at
    # either end. None when a diagnostic was built without a real node
    # (shouldn't normally happen, but nothing downstream should assume
    # these are always populated). Deliberately not part of a diagnostic's
    # baseline identity (see baseline.portable_key) -- that stays
    # rule+file+line; a diagnostic shifting columns without changing
    # meaning (e.g. a rename earlier on the same line) shouldn't silently
    # fall out of the baseline.
    col: int | None = None
    end_line: int | None = None
    end_col: int | None = None
    # Machine-readable extras a quick fix needs but the message only has as prose (e.g. WHICH name
    # was unknown, for the did-you-mean fix). Never part of a finding's identity or of reports.
    detail: dict | None = None


class RuleContext:
    """Passed to every rule's visit_* call. Holds whatever cross-file/global
    state a rule declared it needs (via @rule(needs=[...]))."""

    def __init__(self, path: str, source: str, tree: ast.AST, schema: SchemaIndex | None,
                 project_index: "ProjectIndex | None" = None):
        self.path = path
        self.source = source
        self.lines = source.splitlines()
        self.tree = tree
        self.schema = schema
        self.project = project_index
        self._parents: dict[int, ast.AST] | None = None

    @property
    def parents(self) -> dict[int, ast.AST]:
        """id(node) -> its parent node, built on first use (most rules never need it)."""
        if self._parents is None:
            self._parents = {id(child): parent for parent in ast.walk(self.tree)
                             for child in ast.iter_child_nodes(parent)}
        return self._parents

    def ancestors(self, node: ast.AST):
        """node's parent, grandparent, ... up to the Module."""
        parent = self.parents.get(id(node))
        while parent is not None:
            yield parent
            parent = self.parents.get(id(parent))

    def diag(self, node: ast.AST, message: str, rule_id: str, severity: str = "warn",
              fix: str | None = None, detail: dict | None = None) -> Diagnostic:
        return Diagnostic(rule_id=rule_id, message=message, file=self.path,
                           line=getattr(node, "lineno", 0), severity=severity, fix=fix,
                           col=getattr(node, "col_offset", None),
                           end_line=getattr(node, "end_lineno", None),
                           end_col=getattr(node, "end_col_offset", None), detail=detail)

    def suggest_closest(self, name: str, candidates) -> str | None:
        matches = get_close_matches(name, list(candidates), n=1, cutoff=0.6)
        return matches[0] if matches else None

    def resolve_doctype_call(self, node: ast.Call):
        """For frappe.get_all/get_list/db.get_all(...): return (doctype, [fieldnames])."""
        func = ast.unparse(node.func) if hasattr(ast, "unparse") else ""
        target_fns = {
            "frappe.get_all", "frappe.get_list", "frappe.db.get_all",
            "frappe.db.get_list",
        }
        if func not in target_fns or not node.args:
            return None, []
        arg0 = node.args[0]
        if not (isinstance(arg0, ast.Constant) and isinstance(arg0.value, str)):
            return None, []
        doctype = arg0.value
        fields = []
        for kw in node.keywords:
            if kw.arg == "fields" and isinstance(kw.value, ast.List):
                for elt in kw.value.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        fields.append(elt.value)
        return doctype, fields


_REGISTRY: list[type] = []


def rule(id: str, severity: str = "warn", needs: list[str] | None = None):
    """Decorator: registers a FrappeRule subclass so it runs automatically.
    Adding a Tier-B rule is: write the class, decorate it, done -- no
    separate registration file to edit."""
    def wrap(cls):
        cls.rule_id = id
        cls.default_severity = severity
        cls.needs = needs or []
        _REGISTRY.append(cls)
        return cls
    return wrap


def registered_rules() -> list[type]:
    return list(_REGISTRY)


class FrappeRule:
    """Base class for Tier-B rules. Subclass, implement visit_* methods that
    `yield` Diagnostics via ctx.diag(...), decorate with @rule(...).

    Deliberately does NOT inherit ast.NodeVisitor: that class ships
    deprecated visit_Constant/visit_Num/visit_Str compatibility stubs that
    would otherwise get picked up by the dispatch below on every subclass
    that never defined them, crashing with a wrong-arity TypeError."""
    rule_id: str = ""
    default_severity: str = "warn"
    needs: list[str] = []

    def __init__(self, ctx: RuleContext):
        self.ctx = ctx
        self.findings: list[Diagnostic] = []

    def run(self) -> list[Diagnostic]:
        own_methods = set()
        for klass in type(self).__mro__:
            if klass in (FrappeRule, object):
                continue
            own_methods.update(k for k in vars(klass) if k.startswith("visit_"))
        for node in ast.walk(self.ctx.tree):
            method = "visit_" + type(node).__name__
            if method not in own_methods:
                continue
            visitor = getattr(self, method)
            result = visitor(node, self.ctx)
            if result is None:
                continue
            if isinstance(result, Diagnostic):
                self.findings.append(result)
            else:
                self.findings.extend(d for d in result if d)
        return self.findings


def safe_unparse(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def is_whitelisted(func) -> bool:
    """True if a FunctionDef/AsyncFunctionDef is decorated @frappe.whitelist(...).
    Shared by every rule that cares whether a function is request-reachable
    (FRP-SEC001, FRP-TXN001, FRP-TXN002) -- kept in one place so "what counts
    as request-facing" can't drift between them."""
    for dec in func.decorator_list:
        name = safe_unparse(dec.func) if isinstance(dec, ast.Call) else safe_unparse(dec)
        if name == "frappe.whitelist":
            return True
    return False


WILDCARD = "{*}"


def compute_shape(node: ast.AST, local_shapes: dict, helper_shapes: dict, depth: int = 0) -> str:
    """Resolve an expression that builds a cache-key string into a "shape":
    the literal parts kept as-is, every dynamic part collapsed to a single
    WILDCARD token. f"bs:{job_id}" -> "bs:{*}". A Name is resolved through
    local_shapes (same-function assignments); a Call to a known helper is
    resolved through helper_shapes (project-wide single-return functions).
    This is what lets the cache rule tell "same key family, different
    dynamic suffix" apart from "genuinely unrelated key" -- both a set-site
    and its invalidator reduce to the same shape when they're really the
    same key.
    """
    if depth > 6:
        return WILDCARD
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            elif isinstance(v, ast.FormattedValue):
                parts.append(compute_shape(v.value, local_shapes, helper_shapes, depth + 1))
            else:
                parts.append(WILDCARD)
        return "".join(parts)
    if isinstance(node, ast.Name):
        return local_shapes.get(node.id, WILDCARD)
    if isinstance(node, ast.Call):
        fn_name = ast.unparse(node.func) if hasattr(ast, "unparse") else ""
        base = fn_name.split(".")[-1]
        if base in helper_shapes:
            return helper_shapes[base]
        return WILDCARD
    return WILDCARD


def _function_local_shapes(func_node, helper_shapes: dict) -> dict:
    """Walk a function body in source order, tracking simple `name = <expr>`
    assignments as key shapes so later references in the same function can
    resolve through them (one level of local dataflow, no branch merging --
    a deliberate prototype simplification)."""
    local_shapes: dict = {}
    for node in ast.walk(func_node):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            shape = compute_shape(node.value, local_shapes, helper_shapes)
            if shape != WILDCARD:
                local_shapes[node.targets[0].id] = shape
    return local_shapes


def _single_return_shape(func_node) -> str | None:
    returns = [n for n in ast.walk(func_node) if isinstance(n, ast.Return) and n.value is not None]
    if len(returns) != 1:
        return None
    return compute_shape(returns[0].value, {}, {})


# Calls that run a database query. The single definition both PERF01 (a
# query written directly in a loop) and PERF04 (a loop calling a helper
# that runs one) are built on -- they must agree on what "a query" is, or
# the two rules would double-report or leave a gap between them.
# Deliberately excludes doc.save()/doc.insert(): saving each of a batch of
# already-fetched docs one at a time is a normal ORM pattern, not the "raw
# read per iteration" these rules target.
DB_QUERY_CALLS = frozenset({
    "frappe.get_doc", "frappe.db.get_value", "frappe.get_all", "frappe.get_list",
    "frappe.db.sql", "frappe.db.exists", "frappe.db.set_value", "frappe.db.count",
})

_NESTED_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
LOOPS = (ast.For, ast.AsyncFor, ast.While) + COMPREHENSIONS


def loop_word(loop: ast.AST) -> str:
    """What to call this construct in a message: 'loop' or 'comprehension'."""
    return "comprehension" if isinstance(loop, COMPREHENSIONS) else "loop"


def per_iteration_nodes(loop: ast.AST):
    """Every node that is evaluated once PER ITERATION of a for/while loop
    or a comprehension / generator expression.

    Not ast.walk(loop): that also visits a for-loop's iterable
    (`for r in frappe.get_all(...)` -- evaluated once, before the first
    iteration) and its `else:` clause (runs once, after the last). Flagging
    a query there as "runs on every iteration" is simply wrong; 3 of the
    reference app's 80 PERF01 hits were exactly that. A while-loop's test,
    by contrast, IS re-evaluated every iteration, so it's included.

    A comprehension is the same shape: the FIRST generator's iterable runs
    once (`[x for x in frappe.get_all(...)]` is fine); the element
    expression, every `if` filter, and the iterable of any later generator
    (`for a in A for b in frappe.get_all(..., a)`) run per iteration.

    A loop nested inside this one is still walked in full: its iterable is
    evaluated once per iteration of the OUTER loop, which is the N+1 the
    outer loop is responsible for."""
    if isinstance(loop, COMPREHENSIONS):
        parts = [loop.key, loop.value] if isinstance(loop, ast.DictComp) else [loop.elt]
        for i, gen in enumerate(loop.generators):
            if i:
                parts.append(gen.iter)
            parts.extend(gen.ifs)
    else:
        parts = list(loop.body)
        if isinstance(loop, ast.While):
            parts.append(loop.test)
    for part in parts:
        yield from ast.walk(part)


def walk_own_scope(node: ast.AST):
    """Like ast.walk, but doesn't descend into nested function/class/lambda
    bodies -- a query inside an inner def isn't run by merely calling the
    outer function."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        n = stack.pop()
        yield n
        if not isinstance(n, _NESTED_SCOPES):
            stack.extend(ast.iter_child_nodes(n))


@dataclass
class _FuncFacts:
    direct: bool = False                 # runs a DB_QUERY_CALLS call itself
    cached: bool = False                 # decorated/uses a cache -- treated as not querying
    callees: set = field(default_factory=set)   # plain-name calls: helper(...)


def _func_facts(node) -> _FuncFacts:
    facts = _FuncFacts()
    for dec in node.decorator_list:
        if "cache" in safe_unparse(dec).lower():
            facts.cached = True
    # A memo handed in by the caller -- `def find(config, item, cache)` doing
    # `if key in cache: return cache[key]` before it queries -- is a cache
    # the caller is typically pre-filling. Found in the reference app by
    # reading the first flagged call: the helper short-circuits on it.
    all_args = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
    if any("cache" in a.arg.lower() for a in all_args):
        facts.cached = True
    for n in walk_own_scope(node):
        if not isinstance(n, ast.Call):
            continue
        name = safe_unparse(n.func)
        if name in DB_QUERY_CALLS:
            facts.direct = True
        elif "cache" in name.lower():
            # Any call with "cache" in its name (frappe.cache(), a redis_cache
            # wrapper, lru_cache...). Biased toward silence on purpose: a
            # helper that merely builds a cache key gets excluded too, which
            # can only cost a missed finding, never a false alarm.
            facts.cached = True
        elif isinstance(n.func, ast.Name):
            facts.callees.add(n.func.id)
    return facts


class ProjectIndex:
    """Lightweight whole-project facts that need more than one file to
    compute: every cache-key shape ever deleted, every helper function that
    builds a cache key, every hooks.py dotted path, and which module-level
    functions (transitively) run a database query. Built once per run
    before rules execute, so per-file rules can ask "does *anything* in
    this project invalidate a key shaped like this?" without re-walking
    the whole tree themselves."""

    def __init__(self, root: str):
        self.root = root
        self.deleted_shapes: set[str] = set()
        self.helper_key_shapes: dict[str, str] = {}
        self.hooks_dotted_paths: set[str] = set()
        self.files: list[str] = []
        # Call graph (see _build_call_graph). Keys are (abs file path, function name).
        self._abs_root = os.path.abspath(root)
        self._root_pkg = os.path.basename(self._abs_root)
        self.module_funcs: dict[str, dict[str, _FuncFacts]] = {}
        self.file_imports: dict[str, dict[str, tuple[str, str, int]]] = {}
        self._querying: dict[tuple[str, str], tuple[str, str] | None] = {}

    @classmethod
    def build(cls, root: str) -> "ProjectIndex":
        idx = cls(root)
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in
                           ("node_modules", "__pycache__", ".git", "frappe_lint")]
            for fn in filenames:
                if fn.endswith(".py"):
                    idx.files.append(os.path.join(dirpath, fn))

        parsed = {}
        for path in idx.files:
            try:
                src = open(path, encoding="utf-8").read()
                parsed[path] = ast.parse(src)
            except (SyntaxError, OSError, UnicodeDecodeError):
                continue

        # Pass 1: every module-level helper with a single return statement
        # that builds a string -- e.g. `def _cache_key(user): return f"doctype_list:{user}"`.
        for path, tree in parsed.items():
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    shape = _single_return_shape(node)
                    if shape is not None:
                        idx.helper_key_shapes[node.name] = shape

        # Pass 2: every delete_value(...)/.delete(...) call, resolved to a shape
        # using the helper shapes from pass 1 plus that function's own locals.
        for path, tree in parsed.items():
            for func in ast.walk(tree):
                if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
                    continue
                local_shapes = _function_local_shapes(func, idx.helper_key_shapes)
                for node in ast.walk(func):
                    if not isinstance(node, ast.Call):
                        continue
                    fn_name = ast.unparse(node.func) if hasattr(ast, "unparse") else ""
                    if fn_name.endswith("delete_value") or fn_name.endswith(".delete"):
                        for a in node.args:
                            idx.deleted_shapes.add(compute_shape(a, local_shapes, idx.helper_key_shapes))

            if os.path.basename(path) == "hooks.py":
                for node in ast.walk(tree):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        if "." in node.value and " " not in node.value:
                            idx.hooks_dotted_paths.add(node.value)

        # Pass 3: which module-level functions (transitively) run a query.
        idx._build_call_graph(parsed)
        return idx

    # --- call graph: "does calling this function run a DB query?" ---------
    #
    # Resolution is by the *file the call is written in*, not by a global
    # name table: a plain-name call `helper(x)` resolves to (1) a module-level
    # def of that name in the same file, else (2) the target of a
    # `from <module> import helper [as alias]` in that file -- but only when
    # the module is inside the project being linted (a relative import, or an
    # absolute one starting with the app's own package name). Anything else
    # -- a builtin, a star-import, `from frappe.utils import cint` while the
    # project also happens to define its own `cint` -- is unresolved, and
    # unresolved means "not flagged". That bias is deliberate: this rule may
    # miss an N+1, but it must not accuse a call that isn't ours.
    def _build_call_graph(self, parsed: dict) -> None:
        for path, tree in parsed.items():
            apath = os.path.abspath(path)
            self.module_funcs[apath] = {
                stmt.name: _func_facts(stmt)
                for stmt in tree.body
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            imports: dict[str, tuple[str, str, int]] = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name != "*":
                            imports[alias.asname or alias.name] = (node.module or "", alias.name, node.level)
            self.file_imports[apath] = imports

        edges: dict[tuple[str, str], set] = {}
        for fpath, funcs in self.module_funcs.items():
            for name, facts in funcs.items():
                edges[(fpath, name)] = {
                    target for callee in facts.callees
                    if (target := self.resolve_call(fpath, callee)) is not None
                }

        # Fixed point, deterministic order. A cached function is neither a
        # source nor a conduit: callers of it aren't flagged on its account.
        # `witness` records one callee that made each function "querying"
        # (None = it queries directly), so a finding can name the chain.
        for key in sorted(edges):
            facts = self.module_funcs[key[0]][key[1]]
            if facts.direct and not facts.cached:
                self._querying[key] = None
        changed = True
        while changed:
            changed = False
            for key in sorted(edges):
                if key in self._querying or self.module_funcs[key[0]][key[1]].cached:
                    continue
                for callee in sorted(edges[key]):
                    if callee in self._querying:
                        self._querying[key] = callee
                        changed = True
                        break

    def _module_file(self, from_file: str, module: str, level: int) -> str | None:
        parts = [p for p in module.split(".") if p]
        if level:
            base = os.path.dirname(from_file)
            for _ in range(level - 1):
                base = os.path.dirname(base)
        else:
            if not parts or parts[0] != self._root_pkg:
                return None      # another app / stdlib / third-party: not ours to follow
            base, parts = self._abs_root, parts[1:]
        target = os.path.normpath(os.path.join(base, *parts))
        candidates = [os.path.join(target, "__init__.py")]
        if parts:
            candidates.insert(0, target + ".py")
        return next((c for c in candidates if c in self.module_funcs), None)

    def resolve_call(self, from_file: str, name: str) -> tuple[str, str] | None:
        """(file, function) a plain-name call `name(...)` written in
        from_file refers to, or None if it can't be established."""
        from_file = os.path.abspath(from_file)
        if name in self.module_funcs.get(from_file, {}):
            return (from_file, name)
        imported = self.file_imports.get(from_file, {}).get(name)
        if imported:
            module, original, level = imported
            target = self._module_file(from_file, module, level)
            if target and original in self.module_funcs.get(target, {}):
                return (target, original)
        return None

    def querying_chain(self, key: tuple[str, str] | None) -> list[str] | None:
        """None if calling this function doesn't (as far as we can tell)
        run a query; otherwise [name, ...] ending at the function that does
        it directly -- one element means it queries itself."""
        if key is None or key not in self._querying:
            return None
        chain, seen = [key[1]], {key}
        while self._querying[key] is not None:
            key = self._querying[key]
            if key in seen:
                break
            seen.add(key)
            chain.append(key[1])
        return chain

    def key_is_invalidated(self, shape: str) -> bool:
        if shape == WILDCARD:
            return True  # fully dynamic key, nothing we can check -- don't false-positive
        for deleted in self.deleted_shapes:
            if deleted == shape or shape.startswith(deleted) or deleted.startswith(shape):
                return True
        return False
