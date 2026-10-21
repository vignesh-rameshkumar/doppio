"""
bench lint* commands (frappe-lint).

These are plain (siteless) bench commands -- frappe-lint is pure
filesystem/AST analysis, it never touches a site's database, so unlike
`bench backup-app` etc. there's no `--site` to pass.

    bench lint <app> [--path SUBPATH] [--format text|json] [--fail-on new_only|all]
    bench lint-baseline <app>
    bench lint-schema <app>
    bench lint-rules
    bench lint-selftest
    bench lint-contract-sync
"""
from __future__ import annotations

import os
import sys

import click


def _apps_root():
    from doppio.frappe_lint.cli import get_bench_apps_root
    return get_bench_apps_root()


@click.command("lint")
@click.argument("app")
@click.option("--path", "subpath", default=None,
              help="Lint only this subpath of the app instead of the whole package "
                   "(relative to the app's repo root, e.g. 'core/api').")
@click.option("--format", "fmt", type=click.Choice(["text", "json"]), default="text")
@click.option("--fail-on", type=click.Choice(["new_only", "all"]), default="new_only",
              help="'new_only' (default) gates CI on violations not already in the baseline. "
                   "'all' gates on every error, including baselined debt.")
@click.option("--rule", "rules", multiple=True, metavar="CATEGORY_OR_ID",
              help="Show only these rules: a category (PERF) or a rule ID (PERF04 or FRP-PERF04). "
                   "Comma- or slash-separate several (--rule PERF/SEC001) or repeat the flag; "
                   "case and zero-padding don't matter (perf004 = PERF04). The exit code reflects "
                   "only the rules shown.")
@click.option("--no-baseline", is_flag=True, help="Ignore the baseline file; show every finding as new.")
@click.option("--show-baselined", is_flag=True, help="Also print findings already in the baseline.")
def lint(app, subpath, fmt, fail_on, rules, no_baseline, show_baselined):
    """Lint an installed app's Python code with frappe-lint."""
    from doppio.frappe_lint.baseline import load_baseline, split_baselined
    from doppio.frappe_lint.cli import (
        RuleSelectorError, filter_by_rules, parse_rule_selectors, print_report,
        require_apps_root, resolve_app_paths, run_check,
    )
    from doppio.frappe_lint.config import LintConfig

    try:
        selectors = parse_rule_selectors(rules, _rules_dir())   # fail fast, before the slow part
    except RuleSelectorError as exc:
        click.echo(f"--rule: {exc}", err=True)
        sys.exit(2)

    apps_root = require_apps_root(_apps_root())
    locations = resolve_app_paths(app, apps_root)
    if not os.path.isdir(locations["scan_path"]):
        click.echo(f"'{app}' has no importable package at {locations['scan_path']}", err=True)
        sys.exit(2)

    scan_path = os.path.join(locations["app_root"], subpath) if subpath else locations["scan_path"]
    config = LintConfig.load(locations["config"])
    all_diags = run_check([scan_path], apps_root, config, _rules_dir(), locations["schema_cache"])
    diags = filter_by_rules(all_diags, selectors)

    baseline_keys = set() if no_baseline else load_baseline(locations["baseline"])
    new, baselined = split_baselined(diags, baseline_keys, locations["baseline"])
    print_report(diags, new, baselined, show_baselined, sys.stdout.isatty(), fmt)
    if selectors:   # stderr, so --format json on stdout stays valid JSON
        click.echo(f"(--rule: showing {len(diags)} of {len(all_diags)} findings; the other "
                   f"{len(all_diags) - len(diags)} are from rules you didn't select)", err=True)

    gate = diags if fail_on == "all" else new
    if any(d.severity == "error" for d in gate):
        sys.exit(1)


@click.command("lint-baseline")
@click.argument("app")
@click.option("--path", "subpath", default=None)
def lint_baseline(app, subpath):
    """Freeze this app's current findings so `bench lint` only gates on new ones."""
    from doppio.frappe_lint.baseline import save_baseline
    from doppio.frappe_lint.cli import resolve_app_paths, run_check, require_apps_root
    from doppio.frappe_lint.config import LintConfig

    apps_root = require_apps_root(_apps_root())
    locations = resolve_app_paths(app, apps_root)
    scan_path = os.path.join(locations["app_root"], subpath) if subpath else locations["scan_path"]
    config = LintConfig.load(locations["config"])
    diags = run_check([scan_path], apps_root, config, _rules_dir(), locations["schema_cache"])
    save_baseline(locations["baseline"], diags)
    click.echo(f"baseline written: {locations['baseline']}  ({len(diags)} findings frozen)")
    click.echo(f"commit it: git -C {locations['app_root']} add {os.path.basename(locations['baseline'])}")


@click.command("lint-schema")
@click.argument("app")
def lint_schema(app):
    """Snapshot the whole bench's DocType schema into <app>'s own repo, so
    CI (which checks out only that one app, not the full bench) can run
    the schema-aware rules without the sibling apps present."""
    from doppio.frappe_lint.cli import resolve_app_paths, require_apps_root
    from doppio.frappe_lint.schema import SchemaIndex

    apps_root = require_apps_root(_apps_root())
    locations = resolve_app_paths(app, apps_root)
    schema = SchemaIndex.build(apps_root)
    schema.to_json(locations["schema_cache"])
    click.echo(f"schema cache written: {locations['schema_cache']}  "
               f"({len(schema.doctypes)} doctypes from {apps_root})")
    click.echo("Regenerate this whenever a DocType is added/renamed anywhere in the bench, "
               "then commit it -- stale cache means stale schema rules.")
    click.echo(f"commit it: git -C {locations['app_root']} add {os.path.basename(locations['schema_cache'])}")


@click.command("lint-rules")
@click.argument("selector", required=False, metavar="[CATEGORY_OR_ID]")
def lint_rules(selector):
    """What each rule flags and how to fix it, grouped by category. Give a
    category (PERF) or a rule ID (PERF04, FRP-PERF04) to see only those --
    the same selectors `bench lint --rule` takes. The text comes from the
    catalog in frappe_lint/GUIDE.md, which `bench lint-selftest` keeps in
    sync with the real rules."""
    import textwrap

    import doppio.frappe_lint.rules  # noqa: F401  (import registers all Tier-B rules)
    from doppio.frappe_lint.cli import RuleSelectorError, matches_selectors, parse_rule_selectors
    from doppio.frappe_lint.engine import registered_rules
    from doppio.frappe_lint.rule_catalog import GUIDE_PATH, load_catalog

    try:
        selectors = parse_rule_selectors([selector] if selector else [], _rules_dir())
    except RuleSelectorError as exc:
        click.echo(f"{exc}", err=True)
        sys.exit(2)

    try:
        rows = load_catalog()
    except OSError:
        click.echo(f"(couldn't read {GUIDE_PATH}; showing registered rules only)", err=True)
        rows = []

    wrap = lambda label, text: textwrap.fill(  # noqa: E731
        text, width=100, initial_indent=f"      {label:<8}", subsequent_indent=" " * 14)

    documented = {r.rule_id for r in rows}
    shown = [r for r in rows if not selectors or matches_selectors(r.rule_id, selectors)]
    category = None
    for row in shown:
        if row.category != category:
            category = row.category
            click.echo(f"{category}\n")
        click.echo(f"  {row.rule_id:<13} {row.severity:<6} tier {row.tier}")
        click.echo(wrap("Flags:", row.flags.replace("`", "")))
        click.echo(wrap("Fix:", row.fix.replace("`", "")))
        click.echo()
    undocumented = [c.rule_id for c in registered_rules() if c.rule_id not in documented
                    and (not selectors or matches_selectors(c.rule_id, selectors))]
    if undocumented:
        click.echo(f"Registered but not in GUIDE.md yet: {', '.join(undocumented)}", err=True)
    click.echo(f"{len(shown)} rule(s). Severity: error fails CI (if new), warn and info don't. "
               f"Full guide: {GUIDE_PATH}")


@click.command("lint-selftest")
def lint_selftest():
    """Run the bad.py/good.py fixture pairs shipped with every rule -- the
    check that stops a rule shipping with an unverified false-positive rate
    -- plus the baseline-portability, VS Code packaging, docs-catalog,
    --rule selector, suppression-placement and quick-fix regression tests."""
    from doppio.frappe_lint.fixtures.run_fixture_tests import main as run_fixtures
    from doppio.frappe_lint.selftest_baseline import main as run_baseline_test
    from doppio.frappe_lint.selftest_docs import main as run_docs_test
    from doppio.frappe_lint.selftest_rule_filter import main as run_rule_filter_test
    from doppio.frappe_lint.selftest_vsix import main as run_vsix_test
    from doppio.frappe_lint.selftest_completion import main as run_completion_test
    from doppio.frappe_lint.selftest_config_parity import main as run_parity_test
    from doppio.frappe_lint.selftest_contract import main as run_contract_test
    from doppio.frappe_lint.selftest_fixes import main as run_fixes_test
    from doppio.frappe_lint.selftest_scaffold import main as run_scaffold_test
    from doppio.frappe_lint.selftest_suppressions import main as run_suppress_test
    from doppio.frappe_lint.selftest_code_fixes import main as run_code_fixes_test
    results = [run_fixtures(_apps_root()), run_baseline_test(), run_vsix_test(), run_docs_test(),
               run_rule_filter_test(), run_contract_test(_apps_root()), run_completion_test(_apps_root()),
               run_parity_test(_apps_root()), run_fixes_test(_apps_root()), run_scaffold_test(_apps_root()),
               run_suppress_test(), run_code_fixes_test(_apps_root())]
    sys.exit(1 if any(results) else 0)


@click.command("lint-contract-sync")
def lint_contract_sync():
    """Copy the API Engine config contract from the `core` app into doppio's
    vendored snapshot (frappe_lint/data/config_schema.json).

    The contract is what every config check and completion reads. It lives in
    core (the engine owns it); CI has only the vendored copy, so run this after
    editing core/api_engine/config_schema.json and commit both."""
    import shutil
    from doppio.frappe_lint import contract as C
    live = C.live_path(_apps_root())
    if not live:
        raise SystemExit("core/api_engine/config_schema.json not found in this bench -- nothing to sync from.")
    if open(live, "rb").read() == open(C.VENDORED_PATH, "rb").read():
        click.echo("already in sync.")
        return
    shutil.copyfile(live, C.VENDORED_PATH)
    click.echo(f"vendored contract updated from {live}\n-> {C.VENDORED_PATH}\nCommit it with the contract change.")


@click.command("lint-lsp")
def lint_lsp():
    """Start the frappe-lint language server on stdio, for live in-editor
    diagnostics. Point your editor's LSP client at `bench lint-lsp` (run
    from inside an activated bench, same requirement as every other
    lint* command) -- see frappe_lint/README.md for editor setup."""
    from doppio.frappe_lint.lsp.server import main as run_lsp
    run_lsp()


@click.command("lint-vscode-install")
def lint_vscode_install():
    """Package and install the frappe-lint VS Code extension into your
    actual VS Code (not a throwaway dev host). Runs automatically on
    'bench install-app doppio' if VS Code is present; run this by hand
    to (re)install -- e.g. VS Code wasn't installed yet, or after an
    extension update."""
    from doppio.frappe_lint.vscode_install import install
    ok = install(echo=click.echo)
    sys.exit(0 if ok else 1)


@click.command("lint-lsp-watch")
@click.argument("path")
def lint_lsp_watch(path):
    """Watch one file and print live diagnostics as it changes -- a way to
    see frappe-lint's live-editing behavior working without setting up an
    editor's LSP client first. Edit the file with any tool; this polls it
    and re-lints on change. Ctrl+C to stop."""
    from doppio.frappe_lint.lsp.watch_file import main as run_watch
    sys.argv = [sys.argv[0], path]
    sys.exit(run_watch())


def _rules_dir():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "frappe_lint", "rules.d")


commands = [
    lint,
    lint_baseline,
    lint_schema,
    lint_rules,
    lint_selftest,
    lint_contract_sync,
    lint_lsp,
    lint_lsp_watch,
    lint_vscode_install,
]
