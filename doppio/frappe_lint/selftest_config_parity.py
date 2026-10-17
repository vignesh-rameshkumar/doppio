"""
Parity oracle: the linter must never be quieter than the API Engine itself.

For every GET_CONFIGS / POST_CONFIGS entry in the bench, run the engine's real
load-time validator (core/api_engine/validators.py). Any entry the engine
REJECTS (so its endpoint silently doesn't exist) must produce at least one
error-level lint finding inside that entry. The reverse is only reported, never
failed: the linter is allowed to be stricter (e.g. a link_field that isn't
selected, a Table field in `fields`, which the engine accepts but breaks at
request time).

Needs a real bench AND a site (the validator checks DocTypes against the DB), so
it is skipped -- not failed -- anywhere else (CI, a solo app checkout).

Run via `bench lint-selftest`, or:
  python3 -m doppio.frappe_lint.selftest_config_parity
"""
from __future__ import annotations

import ast
import glob
import importlib
import os
import sys


def _site(bench: str) -> str | None:
    cur = os.path.join(bench, "sites", "currentsite.txt")
    if os.path.exists(cur):
        name = open(cur).read().strip()
        if name and os.path.exists(os.path.join(bench, "sites", name, "site_config.json")):
            return name
    for cfg in sorted(glob.glob(os.path.join(bench, "sites", "*", "site_config.json"))):
        return os.path.basename(os.path.dirname(cfg))
    return None


def main(apps_root: str | None = None) -> int:
    try:
        import frappe
        from core.api_engine.validators import validate_config_structure, validate_post_config_structure
    except Exception as exc:
        print(f"[skip] config parity: needs a bench with the core app importable ({exc.__class__.__name__})")
        return 0
    from doppio.frappe_lint.cli import get_bench_apps_root
    apps_root = apps_root or get_bench_apps_root()
    if not apps_root:
        print("[skip] config parity: no bench apps root")
        return 0
    bench = os.path.dirname(apps_root)
    site = _site(bench)
    if not site:
        print("[skip] config parity: no site found under sites/")
        return 0

    import doppio.frappe_lint.rules  # noqa: F401
    from doppio.frappe_lint import config_model as M
    from doppio.frappe_lint.engine import RuleContext, registered_rules
    from doppio.frappe_lint.schema import SchemaIndex

    schema = SchemaIndex.build(apps_root)
    cfg_rules = [c for c in registered_rules() if c.rule_id.startswith("FRP-CFG") and c.default_severity == "error"]

    frappe.init(site=site, sites_path=os.path.join(bench, "sites"))
    frappe.connect()
    missed, extra, checked, rejected = [], [], 0, 0
    try:
        for path in sorted(glob.glob(os.path.join(apps_root, "*", "*", "config", "*.py"))):
            if os.path.basename(path).startswith("__"):
                continue
            src = open(path, encoding="utf-8").read()
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            entries = M.find_entries(tree)
            if not entries:
                continue
            rel = os.path.relpath(path, apps_root).split(os.sep)
            try:
                mod = importlib.import_module(f"{rel[0]}.config.{os.path.splitext(rel[-1])[0]}")
            except Exception:
                continue
            ctx = RuleContext(path=path, source=src, tree=tree, schema=schema, project_index=None)
            errors = [d for cls in cfg_rules for d in cls(ctx).run()]
            names = [e.key for e in entries]
            for e in entries:
                if e.key is None or names.count(e.key) > 1:
                    continue   # duplicate keys are CFG004's job (the literal already collapsed them)
                live = getattr(mod, e.container, {}).get(e.key)
                if not isinstance(live, dict):
                    continue
                validator = validate_config_structure if e.kind == "get" else validate_post_config_structure
                try:
                    verdict = validator(e.key, live)
                    engine_rejects = not verdict["valid"]
                except Exception:
                    engine_rejects = True   # e.g. a DocType that doesn't exist
                finally:
                    frappe.local.message_log = []
                checked += 1
                lo, hi = e.node.lineno, getattr(e.node, "end_lineno", e.node.lineno)
                inside = [d for d in errors if lo <= d.line <= hi or d.line == getattr(e.key_node, "lineno", -1)]
                if engine_rejects:
                    rejected += 1
                    if not inside:
                        missed.append(f"{os.path.relpath(path, apps_root)}:{lo} [{e.kind}] {e.key}")
                elif inside:
                    extra.append(f"{os.path.relpath(path, apps_root)}:{lo} [{e.kind}] {e.key}: "
                                 f"{sorted({d.rule_id for d in inside})}")
    finally:
        frappe.destroy()

    print(f"[{'FAIL' if missed else 'ok'}] config parity: {checked} entries checked on '{site}'; the engine rejects "
          f"{rejected}, the linter errors on {rejected - len(missed)} of those")
    if extra:
        print(f"      linter is stricter than the engine on {len(extra)} entr{'y' if len(extra) == 1 else 'ies'} "
              f"(accepted at load, but a real problem at request time or a silent no-op):")
        for line in extra[:8]:
            print(f"        - {line}")
    for m in missed:
        print(f"      MISSED (engine rejects it, linter is silent): {m}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
