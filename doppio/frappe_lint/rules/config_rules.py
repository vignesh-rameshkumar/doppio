"""
Tier B: structure checks for API Engine configs (GET_CONFIGS / POST_CONFIGS).

Everything here is a thin view over config_model.analyze_tree(): the walker
validates each config entry once against the contract (contract.py) and the
DocType schema, and each rule below just reports one family of its findings.
That keeps the CLI, CI and the editor (live diagnostics) agreeing, and keeps
the key list in ONE place -- core/api_engine/config_schema.json.

The original FRP-CFG001..004 (schema_rules.py) are untouched, so existing
baselines still match. The walker skips the places those already cover.

Severity follows what the API Engine actually does with the mistake:
  error -- the engine rejects the config at load (so the endpoint does not
           exist), or the SQL it builds would fail at request time;
  warn  -- the engine silently ignores / misreads it (a bug nobody sees);
  info  -- harmless smell.
"""
from __future__ import annotations

from doppio.frappe_lint import config_model as M
from doppio.frappe_lint.engine import FrappeRule, RuleContext, rule


def _issues(ctx: RuleContext) -> list:
    """Walk the module once per lint pass; every rule below shares the result."""
    cached = getattr(ctx, "_config_issues", None)
    if cached is None:
        cached = M.analyze_tree(ctx.tree, ctx.schema)
        ctx._config_issues = cached
    return cached


class _ConfigRule(FrappeRule):
    def visit_Module(self, node, ctx: RuleContext):
        return [ctx.diag(i.node, i.message, self.rule_id, self.default_severity, fix=i.fix)
                for i in _issues(ctx) if i.rule_id == self.rule_id]


@rule(id="FRP-CFG010", severity="warn", needs=["schema"])
class ConfigUnknownKey(_ConfigRule):
    """A key the API Engine does not know (a typo, or a leftover). The engine
    silently ignores unknown keys, so a misspelt `serch_fields` just stops working."""


@rule(id="FRP-CFG011", severity="warn")
class ConfigFactoryKeyword(_ConfigRule):
    """A legacy Factory (v1) keyword (`success_message`, `child_table`, `parent_field`...).
    Only the API Engine exists now and it ignores these; the message names the replacement."""


@rule(id="FRP-CFG012", severity="error")
class ConfigWrongType(_ConfigRule):
    """A config value of the wrong type (e.g. `"flat_payload": 1` instead of True,
    a string where a list is required). The engine's validator rejects the whole config."""


@rule(id="FRP-CFG013", severity="error")
class ConfigBadValue(_ConfigRule):
    """A value outside what the key allows: `limit` < 1, `sort_order` not ASC/DESC,
    a custom message over 500 characters, an empty `roles` list (the engine skips the config)."""


@rule(id="FRP-CFG014", severity="error")
class ConfigMissingKey(_ConfigRule):
    """A required key is missing (`roles`, or `doctype`/`fields` on a config that is not
    computed-only / hook-only). The engine skips such a config, so the endpoint does not exist."""


@rule(id="FRP-CFG015", severity="warn")
class ConfigMisplacedKey(_ConfigRule):
    """A real key in the wrong place: a GET-only key in a POST config (or the reverse), or a
    top-level key nested inside `filters` / a related entry (e.g. `"limit": 1` inside
    `filters`). The engine ignores it where it sits, so it silently has no effect."""


@rule(id="FRP-CFG016", severity="error", needs=["schema"])
class ConfigLinkFieldNotSelected(_ConfigRule):
    """`related_parents[].link_field` is not listed in the config's own `fields`. The join
    key is never selected, so the related data silently comes back empty."""


@rule(id="FRP-CFG017", severity="error")
class ConfigAliasProblem(_ConfigRule):
    """An `alias` map the engine rejects: a key not in `fields`, an alias equal to a real
    field name, two fields sharing one alias, or an empty alias."""


@rule(id="FRP-CFG018", severity="error", needs=["schema"])
class ConfigUnknownReference(_ConfigRule):
    """A field or doctype named in a config location the older CFG001-003 don't cover:
    `search_fields`, `sort_by`, `date_field`, `filters.mandatory` / `or_static`, `alias`,
    `resolvers`, `link_field` / `rel_field`, `return`, `counts`, and `child_tables` keys
    (must be a Table field whose options match the child doctype)."""


@rule(id="FRP-CFG019", severity="error", needs=["schema"])
class ConfigFieldHasNoColumn(_ConfigRule):
    """A `fields` entry that has no database column: a layout field (Section Break, Column
    Break, HTML...) or a Table field. `fields` becomes a SELECT list, so the query fails."""


@rule(id="FRP-CFG020", severity="warn")
class ConfigStaticLookupHazard(_ConfigRule):
    """POST config with `filters.static`. Static filters are also lookup conditions: a request
    that doesn't identify a document updates the FIRST record matching them instead of creating."""


@rule(id="FRP-CFG021", severity="warn")
class ConfigResolverCallSyntax(_ConfigRule):
    """A POST resolver written as call syntax, e.g. `"frappe.defaults.get_user_default('company')"`.
    Resolvers are not executed from a string like that: the text itself is written to the field."""


@rule(id="FRP-CFG022", severity="warn", needs=["schema"])
class ConfigDateFieldType(_ConfigRule):
    """`date_field` names a field that is not a Date/Datetime, but from_date/to_date compare
    against it as a date."""


@rule(id="FRP-CFG023", severity="info")
class ConfigDuplicateEntry(_ConfigRule):
    """The same name listed twice in one config list (e.g. in `search_fields`). Harmless, but
    usually a copy-paste slip."""
