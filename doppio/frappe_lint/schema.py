"""
Builds a DocType -> fieldnames index from every doctype/*.json across all
installed apps in a bench, so rules can resolve "is this DocType real?" and
"does it actually have this field?" without a running Frappe site.
"""
from __future__ import annotations

import json
import glob
import os
from dataclasses import dataclass, field

# Fields every Frappe DocType carries even if not declared in its own JSON.
IMPLICIT_FIELDS = {
    "name", "owner", "creation", "modified", "modified_by", "docstatus",
    "idx", "parent", "parenttype", "parentfield",
    "_user_tags", "_comments", "_assign", "_liked_by",
}


# Field types that exist only in the form layout (no value, no DB column), and
# Table types (their rows live in another table). A GET config's `fields` list
# becomes a SELECT column list, so neither can ever be selected.
LAYOUT_FIELDTYPES = {"Section Break", "Column Break", "Tab Break", "HTML", "Button", "Heading", "Fold"}
TABLE_FIELDTYPES = {"Table", "Table MultiSelect"}
NO_COLUMN_FIELDTYPES = LAYOUT_FIELDTYPES | TABLE_FIELDTYPES

# Implicit fields: (fieldtype, label) so completion can describe them.
_IMPLICIT_META = {
    "name": ("Data", "ID"), "owner": ("Link", "Created By"), "creation": ("Datetime", "Created On"),
    "modified": ("Datetime", "Last Modified"), "modified_by": ("Link", "Last Modified By"),
    "docstatus": ("Int", "Document Status"), "idx": ("Int", "Index"), "parent": ("Data", "Parent"),
    "parenttype": ("Data", "Parent Type"), "parentfield": ("Data", "Parent Field"),
}


@dataclass
class FieldMeta:
    fieldname: str
    fieldtype: str = "Data"
    options: str = ""        # Link target / Table child doctype / Select choices (newline separated)
    reqd: bool = False
    label: str = ""
    # form behaviour, used by the scaffold command to pick sensible defaults
    in_list_view: bool = False
    in_standard_filter: bool = False
    read_only: bool = False
    hidden: bool = False

    @property
    def has_column(self) -> bool:
        return self.fieldtype not in NO_COLUMN_FIELDTYPES


@dataclass
class DocTypeInfo:
    name: str
    fields: set = field(default_factory=set)
    app: str = ""
    json_path: str = ""
    is_child_table: bool = False
    # fieldname -> FieldMeta. Empty for a schema cache written before this
    # existed; every consumer must cope with a missing entry (see field_meta()).
    meta: dict = field(default_factory=dict)
    # DocType-level properties (scaffold defaults)
    title_field: str = ""
    search_fields: list = field(default_factory=list)
    sort_field: str = "modified"
    sort_order: str = "DESC"


class SchemaIndex:
    """DocType name -> DocTypeInfo, built once and reused across a lint run."""

    def __init__(self):
        self.doctypes: dict[str, DocTypeInfo] = {}

    def __contains__(self, name: str) -> bool:
        return name in self.doctypes

    def __getitem__(self, name: str) -> DocTypeInfo:
        return self.doctypes[name]

    def get(self, name: str) -> DocTypeInfo | None:
        return self.doctypes.get(name)

    def has_field(self, doctype: str, fieldname: str) -> bool:
        info = self.doctypes.get(doctype)
        if info is None:
            return True  # unknown doctype is SCH001's problem, not SCH002's
        base = fieldname.split(".")[0].strip()
        if not base or base.startswith("`") or base == "*" or "(" in base:
            # backtick-quoted raw SQL, "*", and SQL expressions like
            # "count(name) as total" aren't real fieldnames -- can't resolve
            # them against the schema, so don't flag them as unknown.
            return True
        return base in info.fields or base in IMPLICIT_FIELDS

    # --- richer lookups (completion, config rules) --------------------
    def field_meta(self, doctype: str, fieldname: str) -> FieldMeta | None:
        info = self.doctypes.get(doctype)
        if info is None:
            return None
        meta = info.meta.get(fieldname)
        if meta is not None:
            return meta
        if fieldname in _IMPLICIT_META:
            ft, label = _IMPLICIT_META[fieldname]
            return FieldMeta(fieldname, ft, "User" if ft == "Link" else "", False, label)
        return None   # declared (older cache) or implicit-but-undescribed: type unknown

    def link_target(self, doctype: str, fieldname: str) -> str | None:
        m = self.field_meta(doctype, fieldname)
        return m.options if m and m.fieldtype == "Link" and m.options else None

    def table_fields(self, doctype: str) -> list[FieldMeta]:
        info = self.doctypes.get(doctype)
        if info is None:
            return []
        return sorted((m for m in info.meta.values() if m.fieldtype in TABLE_FIELDTYPES),
                      key=lambda m: m.fieldname)

    def column_names(self, doctype: str) -> set:
        """Fieldnames of `doctype` that are real columns: declared non-layout,
        non-Table fields plus the implicit ones. A declared field with no
        metadata (older cache) is assumed to be a column -- never flag on a guess."""
        info = self.doctypes.get(doctype)
        if info is None:
            return set()
        out = set(IMPLICIT_FIELDS)
        for name in info.fields:
            m = info.meta.get(name)
            if m is None or m.has_column:
                out.add(name)
        return out

    def to_json(self, path: str) -> None:
        """Serialize the index so it can be committed and reused where the
        full bench isn't checked out -- e.g. a CI runner that only clones
        one app's repo and has no sibling apps to walk."""
        data = {
            name: {
                "fields": sorted(info.fields), "app": info.app, "is_child_table": info.is_child_table,
                "meta": {fn: [m.fieldtype, m.options, m.reqd, m.label, m.in_list_view, m.in_standard_filter,
                              m.read_only, m.hidden] for fn, m in info.meta.items()},
                "title_field": info.title_field, "search_fields": info.search_fields,
                "sort_field": info.sort_field, "sort_order": info.sort_order,
            }
            for name, info in self.doctypes.items()
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")

    @classmethod
    def load_cache(cls, path: str) -> "SchemaIndex":
        idx = cls()
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        for name, info in data.items():
            meta = {}
            for fn, v in (info.get("meta") or {}).items():
                if len(v) >= 4:
                    v = list(v) + [False] * (8 - len(v))
                    meta[fn] = FieldMeta(fn, v[0] or "Data", v[1] or "", bool(v[2]), v[3] or "",
                                         bool(v[4]), bool(v[5]), bool(v[6]), bool(v[7]))
            idx.doctypes[name] = DocTypeInfo(
                name=name, fields=set(info.get("fields", [])),
                app=info.get("app", ""), json_path="<cache>",
                is_child_table=bool(info.get("is_child_table")), meta=meta,
                title_field=info.get("title_field", ""), search_fields=list(info.get("search_fields", [])),
                sort_field=info.get("sort_field", "modified"), sort_order=info.get("sort_order", "DESC"),
            )
        return idx

    @classmethod
    def build(cls, apps_root: str) -> "SchemaIndex":
        idx = cls()
        pattern = os.path.join(apps_root, "*", "**", "doctype", "*", "*.json")
        for path in glob.glob(pattern, recursive=True):
            try:
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (json.JSONDecodeError, OSError):
                continue
            if not isinstance(data, dict) or data.get("doctype") != "DocType":
                continue
            name = data.get("name")
            if not name:
                continue
            fieldnames = set()
            meta = {}
            for f in data.get("fields", []):
                if isinstance(f, dict) and f.get("fieldname"):
                    fieldnames.add(f["fieldname"])
                    meta[f["fieldname"]] = FieldMeta(
                        f["fieldname"], f.get("fieldtype") or "Data", f.get("options") or "",
                        bool(f.get("reqd")), f.get("label") or "", bool(f.get("in_list_view")),
                        bool(f.get("in_standard_filter")), bool(f.get("read_only")), bool(f.get("hidden")))
            rel = os.path.relpath(path, apps_root)
            app = rel.split(os.sep)[0]
            idx.doctypes[name] = DocTypeInfo(
                name=name,
                fields=fieldnames,
                app=app,
                json_path=path,
                is_child_table=bool(data.get("istable")),
                meta=meta,
                title_field=data.get("title_field") or "",
                search_fields=[x.strip() for x in (data.get("search_fields") or "").split(",") if x.strip()],
                sort_field=data.get("sort_field") or "modified",
                sort_order=(data.get("sort_order") or "DESC").upper(),
            )
        idx._merge_custom_field_fixtures(apps_root)
        return idx

    def _merge_custom_field_fixtures(self, apps_root: str) -> None:
        """Custom Fields are database rows, but apps usually export them as
        fixtures/custom_field.json. Reading those closes most of the "field
        added via Custom Field looks unknown" gap with no database access.
        (Custom Fields created only on a live site and never exported remain
        invisible -- same limit as before, now narrower.)"""
        for path in glob.glob(os.path.join(apps_root, "*", "*", "fixtures", "custom_field.json")):
            try:
                with open(path, encoding="utf-8") as fh:
                    rows = json.load(fh)
            except (json.JSONDecodeError, OSError):
                continue
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                info = self.doctypes.get(row.get("dt"))
                fieldname = row.get("fieldname")
                if info is None or not fieldname:
                    continue
                info.fields.add(fieldname)
                info.meta.setdefault(fieldname, FieldMeta(
                    fieldname, row.get("fieldtype") or "Data", row.get("options") or "",
                    bool(row.get("reqd")), row.get("label") or ""))
