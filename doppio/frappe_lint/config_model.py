"""
Shared model of "an API Engine config entry" and a walker that checks one
against the contract (contract.py) and the DocType schema (schema.py).

Used by the structure rules (rules/config_rules.py -> CLI, CI, editor) so
every consumer agrees on what a config is and what is wrong with it.

What counts as a config entry -- by ANCHOR, not by guessing from key names:

    GET_CONFIGS  = {"key": {...}}        -> kind "get"
    POST_CONFIGS = {"key": {...}}        -> kind "post"
    GET_CONFIGS["key"] = {...}           -> kind "get"
    POST_CONFIGS.update({"key": {...}})  -> kind "post"

(the older FRP-CFG001..003 rules still use the looser "dict with doctype and
fields" test; they are unchanged so existing baselines stay valid.)

Principle carried over from the other rule families: only ever judge what is
statically decidable. A value that is a variable, a call, or a `**spread`
can't be resolved here, so it is skipped -- never guessed at.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from doppio.frappe_lint import contract as C
from doppio.frappe_lint.schema import SchemaIndex

CONTAINERS = {"GET_CONFIGS": "get", "POST_CONFIGS": "post"}

# Issue codes -> rule IDs live in rules/config_rules.py; the walker only
# classifies. (Codes are the rule number so the mapping is obvious.)
UNKNOWN_KEY = "FRP-CFG010"
FACTORY_KEY = "FRP-CFG011"
WRONG_TYPE = "FRP-CFG012"
BAD_VALUE = "FRP-CFG013"
MISSING_KEY = "FRP-CFG014"
WRONG_SECTION = "FRP-CFG015"
LINK_NOT_IN_FIELDS = "FRP-CFG016"
ALIAS_PROBLEM = "FRP-CFG017"
UNKNOWN_REF = "FRP-CFG018"
NO_COLUMN = "FRP-CFG019"
LOOKUP_HAZARD = "FRP-CFG020"
RESOLVER_CALL = "FRP-CFG021"
DATE_FIELD_TYPE = "FRP-CFG022"
DUPLICATE_ENTRY = "FRP-CFG023"

# Locations already checked by the original FRP-CFG002 / CFG003 for any dict
# with "doctype" + "fields": the walker must not report them a second time.
_COVERED_BY_EXISTING = {("fields",), ("filters", "static"), ("filters", "optional")}

_CALL_SYNTAX = re.compile(r"^\s*[A-Za-z_][\w.]*\s*\(.*\)\s*$")
_DATE_TYPES = {"Date", "Datetime"}


@dataclass
class Issue:
    rule_id: str
    node: ast.AST
    message: str
    fix: str | None = None
    # Machine-readable description of the mechanical fix, if there is one. fixes.py turns it into
    # a text edit. {"fix_kind": "replace_string" | "delete_pair" | "delete_elt" | "literal" |
    # "wrap_list" | "insert_key" | "move_key_up" | "append_list" | "factory_message", ...nodes/values}
    meta: dict = field(default_factory=dict)


@dataclass
class ConfigEntry:
    kind: str                 # "get" | "post"
    key: str | None           # the config's own name, e.g. "get_efforts"
    key_node: ast.AST | None  # the string node of that name (small, precise anchor)
    node: ast.Dict
    container: str


@dataclass
class Scope:
    doctype: str | None
    parent: "Scope | None" = None


def _const_str(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def module_constants(tree: ast.AST) -> dict[str, str]:
    """`DT = "Employee"` at module level, so `"doctype": DT` still resolves."""
    out = {}
    for stmt in getattr(tree, "body", []):
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            v = _const_str(stmt.value)
            if v is not None:
                out[stmt.targets[0].id] = v
    return out


def find_entries(tree: ast.AST) -> list[ConfigEntry]:
    entries: list[ConfigEntry] = []

    def add_dict(container: str, d: ast.Dict):
        kind = CONTAINERS[container]
        for k, v in zip(d.keys, d.values):
            if isinstance(v, ast.Dict):
                entries.append(ConfigEntry(kind, _const_str(k), k, v, container))

    for stmt in getattr(tree, "body", []):
        # NAME = {...}  /  NAME: dict = {...}
        targets, value = [], None
        if isinstance(stmt, ast.Assign):
            targets, value = stmt.targets, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            targets, value = [stmt.target], stmt.value
        for t in targets:
            if isinstance(t, ast.Name) and t.id in CONTAINERS and isinstance(value, ast.Dict):
                add_dict(t.id, value)
            # NAME["key"] = {...}
            elif isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id in CONTAINERS \
                    and isinstance(value, ast.Dict):
                sl = t.slice
                entries.append(ConfigEntry(CONTAINERS[t.value.id], _const_str(sl), sl, value, t.value.id))
        # NAME.update({...})
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            f = stmt.value.func
            if isinstance(f, ast.Attribute) and f.attr == "update" and isinstance(f.value, ast.Name) \
                    and f.value.id in CONTAINERS:
                for arg in stmt.value.args:
                    if isinstance(arg, ast.Dict):
                        add_dict(f.value.id, arg)
    return entries


def _dict_get(d: ast.Dict, key: str):
    for k, v in zip(d.keys, d.values):
        if _const_str(k) == key:
            return k, v
    return None, None


def _has_spread(d: ast.Dict) -> bool:
    return any(k is None for k in d.keys)


def _literal_str_list(node) -> list[str] | None:
    """A list/tuple literal whose elements are ALL string constants, else None
    (anything dynamic means we can't reason about membership)."""
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    out = []
    for e in node.elts:
        s = _const_str(e)
        if s is None:
            return None
        out.append(s)
    return out


class ConfigWalker:
    """Validates one ConfigEntry. Collect results with walk()."""

    def __init__(self, tree: ast.AST, schema: SchemaIndex | None, contract: dict | None = None):
        self.schema = schema
        self.contract = contract or C.load_contract()
        self.consts = module_constants(tree)
        self.issues: list[Issue] = []
        self.kind = "get"
        self.entry: ConfigEntry | None = None
        self.root_doctype: str | None = None
        self.child_doctypes: set[str] = set()

    # ------------------------------------------------------------ public
    def walk(self, entry: ConfigEntry) -> list[Issue]:
        self.issues = []
        self.kind = entry.kind
        self.entry = entry
        root = self.contract["root"]
        self.root_doctype = self._doctype_of(entry.node)
        self.child_doctypes = self._collect_child_doctypes(entry.node)
        scope = Scope(self.root_doctype)
        anchor = entry.key_node or entry.node
        self._object(entry.node, root, scope, (), anchor, is_root=True)
        self._root_checks(entry)
        return self.issues

    # ------------------------------------------------------------ helpers
    def _add(self, rule_id, node, message, fix=None, **meta):
        self.issues.append(Issue(rule_id, node, message, fix, meta))

    def _doctype_of(self, d: ast.Dict) -> str | None:
        _, v = _dict_get(d, "doctype")
        if v is None:
            return None
        s = _const_str(v)
        if s is not None:
            return s
        if isinstance(v, ast.Name):
            return self.consts.get(v.id)
        return None

    def _collect_child_doctypes(self, d: ast.Dict) -> set[str]:
        out = set()
        _, ct = _dict_get(d, "child_tables")
        if isinstance(ct, ast.Dict):
            for v in ct.values:
                if isinstance(v, ast.Dict):
                    dt = self._doctype_of(v)
                    if dt:
                        out.add(dt)
        return out

    def _known_doctype(self, name: str | None) -> bool:
        return bool(name and self.schema is not None and name in self.schema)

    def _fields_of(self, doctype: str | None):
        if not self._known_doctype(doctype):
            return None
        return self.schema[doctype].fields

    # ------------------------------------------------------------ objects
    def _object(self, d: ast.Dict, node: dict, scope: Scope, rel_path: tuple, anchor, is_root=False,
                hint_doctype: str | None = None):
        node = C.resolve(node, self.kind)
        keys = node.get("keys") or {}
        dynamic = _has_spread(d)

        if node.get("context_doctype") and not is_root:
            dt = self._doctype_of(d) or hint_doctype
            scope = Scope(dt, scope)

        present = {}
        for k, v in zip(d.keys, d.values):
            name = _const_str(k)
            if name is None:
                continue
            present[name] = (k, v)
            kn = keys.get(name)
            if kn is None:
                if node.get("allow_unknown"):
                    continue
                if node.get("strict_keys"):
                    self._strict_key(name, k, keys, rel_path, d)
                else:
                    self._unknown_key(name, k, keys, is_root, rel_path, v, d)
                continue
            if is_root and not C.applies_to(kn, self.kind):
                other = " and ".join(a.upper() for a in kn.get("applies", [])) or "other"
                self._add(WRONG_SECTION, k,
                          f"'{name}' only applies to {other} configs, and this is a {self.kind.upper()} config "
                          f"(the API Engine ignores it here)",
                          fix_kind="delete_pair", key=k, value=v,
                          title=f"Remove '{name}' (only used by {other} configs)")
                continue
            self._value(v, kn, scope, rel_path + (name,), k)

        if not dynamic:
            self._required(d, node, present, anchor, scope, is_root)

    def _strict_key(self, name: str, key_node: ast.AST, keys: dict, rel_path: tuple, container: ast.Dict | None = None):
        """Objects whose key set the ENGINE itself validates at load (custom_messages):
        an unknown key makes the engine reject the whole config, so it is an error."""
        allowed = [k for k in keys if C.applies_to(keys[k], self.kind)]
        where = ".".join(map(str, rel_path)) or "this object"
        msg = f"invalid key '{name}' in '{where}' -- the API Engine rejects the whole config; allowed: {', '.join(allowed)}"
        fk = C.factory_keyword(self.contract, name)
        if fk is not None:
            replacement = (fk.get("replace_with") or {}).get(self.kind)
            msg += f". '{name}' is a Factory (v1) keyword" + (f"; use {replacement} instead" if replacement else "")
        sug = C.nearest_known_key(name, allowed)
        if sug:
            msg += f" (did you mean '{sug}'?)"
        meta = {}
        if sug and not (container is not None and _dict_get(container, sug)[0] is not None):
            meta = {"fix_kind": "replace_string", "target": key_node, "new": sug, "title": f"Change '{name}' to '{sug}'"}
        self._add(BAD_VALUE, key_node, msg, sug, **meta)

    def _unknown_key(self, name: str, key_node: ast.AST, keys: dict, is_root: bool = True, rel_path: tuple = (),
                     value_node: ast.AST | None = None, container: ast.Dict | None = None):
        root_keys = self.contract["root"]["keys"]
        if not is_root and name in root_keys and C.applies_to(root_keys[name], self.kind):
            where = ".".join(map(str, rel_path)) or "this object"
            root_has = _dict_get(self.entry.node, name)[0] is not None
            meta = {} if value_node is None else (
                {"fix_kind": "delete_pair", "key": key_node, "value": value_node,
                 "title": f"Remove '{name}' (the config already has its own)"} if root_has else
                {"fix_kind": "move_key_up", "key": key_node, "value": value_node, "root": self.entry.node,
                 "name": name, "title": f"Move '{name}' up to the top level of the config"})
            self._add(WRONG_SECTION, key_node,
                      f"'{name}' is a top-level config key, but it is inside '{where}', where the API Engine "
                      f"ignores it -- move it up to the config's own level", name, **meta)
            return
        fk = C.factory_keyword(self.contract, name)
        if fk is not None:
            replacement = (fk.get("replace_with") or {}).get(self.kind)
            if replacement:
                msg = (f"'{name}' is a Factory (v1) keyword and the API Engine ignores it -- "
                       f"use {replacement} instead")
            else:
                msg = f"'{name}' is a Factory (v1) keyword with no API Engine equivalent -- {fk['note']}"
            fix = replacement if replacement and re.fullmatch(r"[a-z_]+", replacement) else None
            meta = {}
            if fix and container is not None and _dict_get(container, fix)[0] is not None:
                msg += f" (this entry already has '{fix}', so just delete '{name}')"
                meta = {"fix_kind": "delete_pair", "key": key_node, "value": value_node,
                        "title": f"Remove '{name}' (already has '{fix}')"} if value_node is not None else {}
            elif fix:
                meta = {"fix_kind": "replace_string", "target": key_node, "new": fix, "title": f"Rename '{name}' to '{fix}'"}
            elif name in ("success_message", "error_message") and value_node is not None and container is not None:
                meta = {"fix_kind": "factory_message", "key": key_node, "value": value_node, "dict": container,
                        "name": name, "config_kind": self.kind,
                        "title": f"Convert '{name}' to custom_messages"}
            elif not replacement and value_node is not None:
                meta = {"fix_kind": "delete_pair", "key": key_node, "value": value_node,
                        "title": f"Remove '{name}' (no API Engine equivalent)"}
            self._add(FACTORY_KEY, key_node, msg, fix, **meta)
            return
        applicable = [k for k, kn in keys.items() if C.applies_to(kn, self.kind) and not kn.get("internal")]
        hint = (self.contract.get("likely_meant") or {}).get(name)   # curated knowledge beats fuzzy matching
        msg = f"unknown key '{name}'"
        if hint and hint["use"] in keys:
            suggestion = hint["use"]
            msg += f" -- {hint['note']}"
        else:
            suggestion = C.nearest_known_key(name, applicable)
            msg += (f" (did you mean '{suggestion}'?)" if suggestion
                    else " -- the API Engine ignores keys it doesn't know")
        meta = {}
        if suggestion and not (container is not None and _dict_get(container, suggestion)[0] is not None):
            meta = {"fix_kind": "replace_string", "target": key_node, "new": suggestion,
                    "title": f"Change '{name}' to '{suggestion}'"}
        elif suggestion:
            msg += f" ('{suggestion}' is already set in this entry)"
            suggestion = None
        self._add(UNKNOWN_KEY, key_node, msg, suggestion, **meta)

    def _required(self, d, node, present, anchor, scope, is_root):
        for req in node.get("required") or []:
            key, when = req["key"], req["when"]
            if key in present:
                continue
            if when == "doctype_required" and not self._doctype_required(present):
                continue
            if when == "fields_required" and not self._fields_required(present):
                continue
            default = {"roles": "[]", "doctype": '""', "fields": "[]"}.get(key, "None")
            self._add(MISSING_KEY, anchor, f"config is missing required key '{key}'"
                      + (self._missing_hint(key, when)),
                      fix_kind="insert_key", dict=d, key_name=key, value_text=default,
                      title=f'Add "{key}": {default}')

    def _doctype_required(self, present) -> bool:
        if self.kind == "post":
            return not ("before_save" in present or "after_save" in present)
        return ("computed" not in present) or ("related_parents" in present)

    def _fields_required(self, present) -> bool:
        if self.kind == "post":
            return not ("before_save" in present or "after_save" in present)
        return "doctype" in present

    def _missing_hint(self, key, when) -> str:
        if key == "doctype" and self.kind == "post":
            return " (omit it only for a hook-only config that defines before_save/after_save)"
        if key == "doctype" and self.kind == "get":
            return " (omit it only for a computed-only config: `computed` without `related_parents`)"
        if key == "roles":
            return " -- the API Engine skips configs without roles, so this endpoint would not exist"
        return ""

    # ------------------------------------------------------------ values
    def _value(self, v: ast.AST, node: dict, scope: Scope, rel_path: tuple, key_node):
        node = C.resolve(node, self.kind)
        t = node.get("type")

        if t == "object":
            if isinstance(v, ast.Dict):
                self._object(v, node, scope, rel_path, key_node)
            elif self._is_literal(v):
                self._add(WRONG_TYPE, v, f"'{rel_path[-1]}' must be a dict")
        elif t == "list":
            self._list(v, node, scope, rel_path)
        elif t == "str_or_list":
            if isinstance(v, (ast.List, ast.Tuple)):
                self._list(v, node, scope, rel_path)
            elif _const_str(v) is not None:
                self._scalar(v, node.get("item") or {"type": "str"}, scope, rel_path)
            elif self._is_literal(v):
                self._add(WRONG_TYPE, v, f"'{rel_path[-1]}' must be a string or a list of strings")
        elif t == "map":
            self._map(v, node, scope, rel_path)
        elif t == "args":
            self._args(v, rel_path)
        elif t in ("str", "bool", "int"):
            self._scalar(v, node, scope, rel_path)
        # "any": nothing to say

    @staticmethod
    def _is_literal(v) -> bool:
        return isinstance(v, (ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Set))

    def _list(self, v, node, scope, rel_path):
        if not isinstance(v, (ast.List, ast.Tuple)):
            if self._is_literal(v):
                meta = {"fix_kind": "wrap_list", "target": v, "title": "Wrap in a list"} \
                    if isinstance(v, ast.Constant) and isinstance(v.value, str) else {}
                self._add(WRONG_TYPE, v, f"'{rel_path[-1]}' must be a list", **meta)
            return
        item = node.get("item") or {"type": "any"}
        seen = {}
        for e in v.elts:
            anchor = (e.keys[0] if isinstance(e, ast.Dict) and e.keys and e.keys[0] is not None else e)
            self._value(e, item, scope, rel_path, anchor)
            s = _const_str(e)
            if s is not None:
                if s in seen:
                    self._add(DUPLICATE_ENTRY, e, f"'{s}' is listed twice in '{rel_path[-1]}'",
                              fix_kind="delete_elt", target=e, title=f"Remove the duplicate '{s}'")
                seen[s] = e

    def _scalar(self, v, node, scope, rel_path):
        t = node.get("type")
        name = rel_path[-1] if rel_path else "value"
        if t == "bool":
            if isinstance(v, ast.Constant) and not isinstance(v.value, bool):
                meta = {}
                raw = v.value
                if raw in (0, 1) and not isinstance(raw, str):
                    new = "True" if raw == 1 else "False"
                elif isinstance(raw, str) and raw.strip().lower() in ("true", "false", "1", "0", "yes", "no"):
                    new = "True" if raw.strip().lower() in ("true", "1", "yes") else "False"
                else:
                    new = None
                if new:
                    meta = {"fix_kind": "literal", "target": v, "text": new, "title": f"Change to {new}"}
                self._add(WRONG_TYPE, v, f"'{name}' must be a boolean (True or False)", **meta)
            return
        if t == "int":
            if isinstance(v, ast.Constant):
                if isinstance(v.value, bool) or not isinstance(v.value, int):
                    meta = {}
                    if isinstance(v.value, str) and v.value.strip().isdigit():
                        meta = {"fix_kind": "literal", "target": v, "text": str(int(v.value.strip())),
                                "title": f"Change to {int(v.value.strip())}"}
                    self._add(WRONG_TYPE, v, f"'{name}' must be an integer", **meta)
                elif "min" in node and v.value < node["min"]:
                    self._add(BAD_VALUE, v, f"'{name}' must be >= {node['min']}")
            return
        if t != "str" and t is not None and t != "any":
            return
        s = _const_str(v)
        if s is None:
            if isinstance(v, ast.Constant) and t == "str":
                self._add(WRONG_TYPE, v, f"'{name}' must be a string")
            return
        if node.get("max_len") and len(s) > node["max_len"]:
            self._add(BAD_VALUE, v, f"'{name}' exceeds {node['max_len']} characters")
        kind = node.get("kind")
        if kind == "enum":
            allowed = node.get("enum") or []
            cmp = (lambda x: x.upper()) if node.get("case_insensitive") else (lambda x: x)
            if cmp(s) not in [cmp(a) for a in allowed]:
                self._add(BAD_VALUE, v, f"'{name}' must be one of {', '.join(allowed)} (got '{s}')")
        elif kind in ("field", "link_field", "rel_field"):
            self._field_ref(s, v, node, scope, rel_path)

    # ------------------------------------------------------------ field refs
    def _scope_doctype(self, node: dict, scope: Scope, override: str | None = None) -> str | None:
        if override:
            return override
        which = node.get("scope", "self")
        if which == "parent":
            return scope.parent.doctype if scope.parent else None
        return scope.doctype

    def _field_ref(self, name: str, v, node, scope, rel_path, doctype_override: str | None = None):
        doctype = self._scope_doctype(node, scope, doctype_override)
        if not self._known_doctype(doctype):
            return  # unknown/dynamic doctype: CFG001's job, nothing to resolve against
        base = name.split(".")[0].strip()
        if not base or base == "*" or base.startswith("`") or "(" in base:
            return
        info = self.schema[doctype]
        covered = tuple(rel_path[-2:]) if rel_path and rel_path[-1] in ("static", "optional") else tuple(rel_path[-1:])
        # existence: skipped where the original CFG002/CFG003 already report it
        if rel_path[-1:] != ("fields",) and covered not in _COVERED_BY_EXISTING \
                and not self.schema.has_field(doctype, base):
            sug = C.nearest_known_key(base, info.fields)
            msg = f"{doctype} has no field '{base}' (in {'.'.join(map(str, rel_path))})"
            if sug:
                msg += f" (did you mean '{sug}'?)"
            meta = {"fix_kind": "replace_string", "target": v, "new": sug, "title": f"Change '{base}' to '{sug}'"} if sug else {}
            self._add(UNKNOWN_REF, v, msg, sug, **meta)
            return
        if not self.schema.has_field(doctype, base):
            return
        meta = self.schema.field_meta(doctype, base)
        if node.get("column") and meta is not None and not meta.has_column:
            what = "a Table field (its rows live in another table)" if meta.fieldtype in ("Table", "Table MultiSelect") \
                else f"a {meta.fieldtype} (layout only)"
            hint = " -- use child_tables / related_parents for its rows" if meta.fieldtype in ("Table", "Table MultiSelect") else ""
            self._add(NO_COLUMN, v, f"{doctype}.{base} is {what} and has no database column, so it cannot be "
                                    f"selected{hint}",
                      fix_kind="delete_elt", target=v, title=f"Remove '{base}' from the list")
        if node.get("field_filter") == "date" and meta is not None and meta.fieldtype not in _DATE_TYPES \
                and base not in ("creation", "modified"):
            self._add(DATE_FIELD_TYPE, v, f"'{base}' is a {meta.fieldtype} field, not a Date/Datetime; "
                                          f"from_date/to_date compare against it as a date")

    # ------------------------------------------------------------ maps
    def _map(self, v, node, scope, rel_path):
        if not isinstance(v, ast.Dict):
            if self._is_literal(v):
                self._add(WRONG_TYPE, v, f"'{rel_path[-1]}' must be a dict")
            return
        key_kind = node.get("key_kind")
        value_node = node.get("value") or {"type": "any"}
        resolver_map = rel_path and rel_path[-1] == "resolvers"
        for k, val in zip(v.keys, v.values):
            ks = _const_str(k)
            if ks is None:
                continue
            if key_kind == "field":
                self._field_ref(ks, k, node, scope, rel_path)
            elif key_kind == "table_field":
                fallback = self._table_field_key(ks, k, val, scope)
                if isinstance(val, ast.Dict):
                    self._object(val, value_node, scope, rel_path + (ks,), k, hint_doctype=fallback)
                elif self._is_literal(val):
                    self._add(WRONG_TYPE, val, f"child_tables['{ks}'] must be a dict")
                continue
            elif key_kind == "doctype_in_config":
                known_here = {self.root_doctype} | self.child_doctypes
                if known_here - {None} and ks not in known_here:
                    self._add(UNKNOWN_REF, k, f"'{ks}' is neither this config's doctype nor one of its child_tables "
                                              f"doctypes, so it never appears in the response")
                    continue
                self._value(val, {"type": "list", "item": {"type": "str", "kind": "field", "scope": "self"}},
                            Scope(ks, scope), rel_path + (ks,), k)
                continue
            if resolver_map and _const_str(val) is not None and _CALL_SYNTAX.match(_const_str(val)):
                self._add(RESOLVER_CALL, val,
                          f"resolver '{ks}' is written as call syntax; resolvers are NOT executed from a string "
                          f"like that -- the text itself would be written to the field. Use a dotted function path "
                          f"(\"module.func\") or a callable")
            self._value(val, value_node, scope, rel_path + (ks,), k)

    def _table_field_key(self, name: str, key_node, val, scope: Scope) -> str | None:
        """child_tables keys must be Table fields of the parent doctype; the
        child doctype must match that field's options. Returns the doctype to
        fall back to when the entry doesn't name its own."""
        parent_dt = scope.doctype
        child_dt = self._doctype_of(val) if isinstance(val, ast.Dict) else None
        if not self._known_doctype(parent_dt):
            return None
        meta = self.schema.field_meta(parent_dt, name)
        if not self.schema.has_field(parent_dt, name):
            tables = [m.fieldname for m in self.schema.table_fields(parent_dt)]
            sug = C.nearest_known_key(name, tables)
            msg = f"{parent_dt} has no field '{name}'"
            msg += f" (did you mean '{sug}'?)" if sug else (f" (Table fields: {', '.join(tables)})" if tables else "")
            self._add(UNKNOWN_REF, key_node, msg, sug)
        elif meta is not None and meta.fieldtype not in ("Table", "Table MultiSelect"):
            self._add(UNKNOWN_REF, key_node, f"child_tables key '{name}' is a {meta.fieldtype} field of {parent_dt}, "
                                             f"not a Table field")
        elif meta is not None and child_dt and meta.options and child_dt != meta.options:
            dv = _dict_get(val, "doctype")[1]
            self._add(UNKNOWN_REF, key_node, f"'{name}' holds {meta.options} rows, but this entry says "
                                             f"doctype '{child_dt}'", meta.options,
                      **({"fix_kind": "replace_string", "target": dv, "new": meta.options,
                          "title": f"Change doctype to '{meta.options}'"} if dv is not None else {}))
        if child_dt is None and meta is not None and meta.options:
            return meta.options   # fall back to the Table field's own child doctype
        return None

    # ------------------------------------------------------------ args
    def _args(self, v, rel_path):
        if isinstance(v, (ast.List, ast.Tuple)):
            for e in v.elts:
                if isinstance(e, ast.Constant) and not isinstance(e.value, str):
                    self._add(WRONG_TYPE, e, "each arg must be a string")
        elif isinstance(v, ast.Dict):
            for k, val in zip(v.keys, v.values):
                ks = _const_str(k)
                if ks is None:
                    continue
                if ks not in ("mandatory", "optional"):
                    sug = C.nearest_known_key(ks, ["mandatory", "optional"])
                    self._add(BAD_VALUE, k, f"invalid args key '{ks}' -- the API Engine rejects the config; allowed: 'mandatory', 'optional'"
                              + (f" (did you mean '{sug}'?)" if sug else ""), sug)
                elif self._is_literal(val) and not isinstance(val, (ast.List, ast.Tuple)):
                    self._add(WRONG_TYPE, val, f"'args.{ks}' must be a list")
        elif self._is_literal(v):
            self._add(WRONG_TYPE, v, "'args' must be a list of names or a {mandatory, optional} dict")

    # ------------------------------------------------------------ cross-key checks
    def _root_checks(self, entry: ConfigEntry):
        d = entry.node
        if _has_spread(d):
            return
        _, fields_node = _dict_get(d, "fields")
        fields = _literal_str_list(fields_node)
        _, roles_node = _dict_get(d, "roles")
        if isinstance(roles_node, (ast.List, ast.Tuple)) and not roles_node.elts:
            self._add(BAD_VALUE, roles_node, "'roles' must list at least one role -- the API Engine skips a config "
                                             "with no roles, so this endpoint would not exist")

        # related_parents[].link_field must be one of this config's own fields
        _, rp = _dict_get(d, "related_parents")
        if entry.kind == "get" and isinstance(rp, (ast.List, ast.Tuple)) and fields is not None:
            for item in rp.elts:
                if not isinstance(item, ast.Dict):
                    continue
                lk, lv = _dict_get(item, "link_field")
                link = _const_str(lv)
                if link and link not in fields:
                    self._add(LINK_NOT_IN_FIELDS, lv,
                              f"related_parents link_field '{link}' is not in this config's `fields`: the join key "
                              f"is never selected, so the related data silently comes back empty",
                              link, fix_kind="append_list", list_node=fields_node, names=[link],
                              title=f"Add '{link}' to fields")
        # alias consistency (same rules the engine's validator enforces at load)
        if entry.kind == "get":
            self._alias_check(d, "alias", fields)
            if isinstance(rp, (ast.List, ast.Tuple)):
                for item in rp.elts:
                    if isinstance(item, ast.Dict):
                        _, rf = _dict_get(item, "fields")
                        self._alias_check(item, "alias", _literal_str_list(rf))

        # POST lookup hazard (documented known issue): static filters are lookup conditions
        if entry.kind == "post":
            _, filters = _dict_get(d, "filters")
            if isinstance(filters, ast.Dict):
                sk, sv = _dict_get(filters, "static")
                _, ac = _dict_get(d, "allow_create")
                creates = not (isinstance(ac, ast.Constant) and ac.value is False)
                has_doctype = _dict_get(d, "doctype")[1] is not None
                if isinstance(sv, ast.Dict) and sv.keys and creates and has_doctype:
                    self._add(LOOKUP_HAZARD, sk,
                              "filters.static is also a LOOKUP condition: a request that doesn't identify a document "
                              "(no `name` / optional filter) updates the FIRST record matching it instead of creating one. "
                              "Pass `name`, or set allow_create/use a resolver for fixed values",
                              fix_kind="insert_key", dict=d, key_name="allow_create", value_text="False",
                              title='Add "allow_create": False (update-only)')

    def _alias_check(self, d: ast.Dict, key: str, declared: list[str] | None):
        _, alias = _dict_get(d, key)
        if not isinstance(alias, ast.Dict) or declared is None:
            return
        declared_set = set(declared)
        seen: dict[str, str] = {}
        for k, v in zip(alias.keys, alias.values):
            real, name = _const_str(k), _const_str(v)
            if real is None:
                continue
            if real not in declared_set:
                self._add(ALIAS_PROBLEM, k, f"alias key '{real}' is not listed in `fields`")
            if v is not None and isinstance(v, ast.Constant) and (not isinstance(v.value, str) or not v.value.strip()):
                self._add(ALIAS_PROBLEM, v, f"alias for '{real}' must be a non-empty string")
                continue
            if name is None:
                continue
            if name in declared_set:
                self._add(ALIAS_PROBLEM, v, f"alias '{name}' (for '{real}') collides with a real field name")
            if name in seen:
                self._add(ALIAS_PROBLEM, v, f"alias '{name}' is already used for '{seen[name]}'")
            else:
                seen[name] = real


def analyze_tree(tree: ast.AST, schema: SchemaIndex | None, contract: dict | None = None) -> list[Issue]:
    """Every issue across every config entry in one module."""
    entries = find_entries(tree)
    if not entries:
        return []
    walker = ConfigWalker(tree, schema, contract)
    out: list[Issue] = []
    for e in entries:
        out.extend(walker.walk(e))
    return out
