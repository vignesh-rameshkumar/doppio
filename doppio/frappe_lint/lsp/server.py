"""
frappe-lint Language Server.

Architecture, and the numbers that shaped it (measured against the
`core` app in this session before writing this file -- and re-measured,
with a correction, when a later question asked why the schema is cached
at all rather than always scanned live):

  SchemaIndex.build(whole bench)   ~0.9s   -- NEVER on a keystroke, but
                                               fine once per session on
                                               save/first-open: live-built
                                               from the real bench
                                               whenever apps_root is
                                               reliable (frappe
                                               importable), ignoring any
                                               .frappe_lint_schema_cache
                                               .json even if one exists,
                                               so this session is never
                                               working from a stale
                                               snapshot. Falls back to
                                               the cache file only when
                                               there's no reliable bench
                                               under this process at all
                                               -- an earlier "~9s, so it
                                               must be cached" framing
                                               overstated the speed
                                               argument (that number was
                                               a cold-filesystem-cache
                                               outlier); the real reason
                                               the cache file exists is
                                               portability -- CI/a solo
                                               checkout that doesn't have
                                               the other apps' DocType
                                               JSON on disk at all, not
                                               performance.
  ProjectIndex.build(one app)      ~0.64s  -- fine on save, not on every
                                               keystroke. Cached; rebuilt
                                               only on textDocument/didSave.
  full 19-rule pass, one file       ~4ms   -- this is the only thing that
                                               runs on every debounced
                                               keystroke, reusing the
                                               cached schema+project.

That's the whole design: expensive whole-bench/whole-app state is cached
IN MEMORY per session and only ever rebuilt on an explicit trigger (save,
or the frappe-lint.reloadSchema command); the per-keystroke path only
ever touches the one file being edited. Whether that in-memory state
came from a live scan or a cache file is a separate question from
whether it's rebuilt on every keystroke -- it never is, either way.

Other decisions carried over from the CLI, deliberately kept identical
rather than reimplemented:
  - Baseline-respecting: a file's pre-existing (baselined) findings don't
    light up on open -- only genuinely new ones do. Same reasoning as
    the CI baseline: showing 400 red squiggles on file-open is how a
    team disables the extension, not how it gets adopted.
  - Config resolution is nearest-ancestor frappe_lint.toml lookup, since
    an editor only ever hands us a file path, never an app name the way
    `bench lint <app>` gets one.
  - Tier-A YAML rules are re-read from rules.d/ on every lint pass rather
    than file-watched -- at 5 small files this is sub-millisecond, so a
    saved rule edit takes effect on the very next keystroke with no
    watcher, no restart, and no added dependency.
  - Every rule runs inside its own try/except -- one rule's bug must not
    blank out diagnostics for the other 18.

Launch: `bench lint-lsp` (stdio transport) -- see doppio/commands/frappe_lint.py.
"""
from __future__ import annotations

import ast
import asyncio
import os
import threading

from lsprotocol import types
from pygls.lsp.server import LanguageServer
from pygls.uris import to_fs_path

from doppio.frappe_lint import code_fixes as _code_fixes
from doppio.frappe_lint import completion as _completion
from doppio.frappe_lint import fixes as _fixes
from doppio.frappe_lint import scaffold as _scaffold
from doppio.frappe_lint.baseline import load_baseline, portable_key
from doppio.frappe_lint.cli import get_bench_apps_root
from doppio.frappe_lint.config import LintConfig
from doppio.frappe_lint.engine import ProjectIndex, RuleContext, registered_rules
from doppio.frappe_lint.schema import SchemaIndex
from doppio.frappe_lint.suppressions import apply_suppressions
from doppio.frappe_lint.yaml_engine import load_yaml_rules, run_yaml_rules
import doppio.frappe_lint.rules  # noqa: F401  (import registers all Tier-B rules)

DEBOUNCE_SECONDS = 0.3

# Findings that only mean something once a config is COMPLETE. While the user is
# still typing (didChange) they are held back -- "missing required key 'fields'"
# on a config you are halfway through writing is noise that teaches people to
# ignore the squiggles. They appear on open and on save.
_HELD_BACK_WHILE_TYPING = frozenset({"FRP-CFG014", "FRP-CFG016", "FRP-CFG020"})

# Characters that open the completion list. VS Code switches string
# quick-suggestions OFF for Python by default, so without trigger characters
# nothing would pop up inside `"fields": ["`. A trigger character fires
# regardless of that setting. Space is there for `"doctype": |`; the handler
# returns immediately (a substring test) for any file with no config in it.
COMPLETION_TRIGGERS = ['"', "'", ",", "[", "{", ":", " "]
_HERE = os.path.dirname(os.path.abspath(__file__))
_RULES_DIR = os.path.join(os.path.dirname(_HERE), "rules.d")

_SEVERITY_MAP = {
    "error": types.DiagnosticSeverity.Error,
    "warn": types.DiagnosticSeverity.Warning,
    "info": types.DiagnosticSeverity.Information,
}

# Full-document sync, not pygls's default Incremental: every handler here
# reads doc.source as the complete current text (never applies a diff
# itself), so there's no reason to take on incremental-patch complexity.
server = LanguageServer("frappe-lint", "0.1.0",
                         text_document_sync_kind=types.TextDocumentSyncKind.Full)

# The DocType schema is bench-wide -- there's exactly one, regardless of
# which app's file triggered the lookup -- so it's a single session-wide
# value, not something keyed per app_root the way ProjectIndex is (each
# app genuinely has its own project state; the bench has one schema).
_schema_singleton: SchemaIndex | None = None
_warned_no_schema = False
_schema_lock = threading.RLock()   # the warm-up thread and a first request must not both build it

# app_root -> cached ProjectIndex (this one IS legitimately per-app).
_project_by_root: dict[str, ProjectIndex] = {}

# uri -> (source, tree) from the last successfully-parsed version of that
# file, used while the buffer is transiently unparseable mid-edit so
# diagnostics don't flash to nothing on every incomplete keystroke.
_last_good: dict[str, tuple[str, ast.AST]] = {}

# uri -> monotonically increasing generation counter, for the async
# debounce pattern below (cancel-by-comparison instead of literal task
# cancellation, since pygls dispatches one coroutine per notification).
_generation: dict[str, int] = {}


def _find_nearest(fs_path: str, marker_filename: str) -> str | None:
    """Walk up from a file path looking for a marker file -- the same
    "nearest config wins" convention eslint/ruff use, since an editor
    only ever gives us a file path, never an app name."""
    current = os.path.dirname(os.path.abspath(fs_path))
    for _ in range(30):  # bounded: never walk past a sane repo depth
        if os.path.exists(os.path.join(current, marker_filename)):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent
    return None


def _find_app_root(fs_path: str) -> str | None:
    """Nearest frappe_lint.toml -- used for CONFIG and BASELINE, which are
    genuinely per-app. Deliberately NOT used to decide whether a schema is
    available: an earlier version gated _get_schema behind this, which
    meant a file in any app with no frappe_lint.toml yet (every app, in
    this bench, as of when this bug was found -- none has one committed)
    got an EMPTY schema, and every real DocType reference in it looked
    unknown. Schema only depends on whether a real bench exists at all,
    which _get_schema checks independently below."""
    return _find_nearest(fs_path, "frappe_lint.toml")


def _get_schema(ls: LanguageServer, fs_path: str) -> SchemaIndex:
    """Bench-wide and session-wide: built (or loaded) once, reused for
    every file in every app for the rest of the session, regardless of
    whether that app has a frappe_lint.toml. Live scan wins whenever a
    real bench is available -- same reasoning as cli.py's _load_schema:
    measured well under a second on a warm local filesystem (an earlier
    "~9s" estimate here was a cold-cache outlier during development, not
    a stable cost of the approach), and always fresh.

    The cache file is reached only when this process doesn't have a
    reliable bench under it at all (frappe isn't importable) -- e.g. an
    editor whose configured interpreter isn't the bench's own venv. In
    that narrower case there's no apps_root to derive a single bench-wide
    answer from, so the nearest .frappe_lint_schema_cache.json to the
    file actually being linted is used instead."""
    global _schema_singleton, _warned_no_schema
    if _schema_singleton is not None:
        return _schema_singleton
    with _schema_lock:
        return _get_schema_locked(ls, fs_path)


def _get_schema_locked(ls: LanguageServer, fs_path: str) -> SchemaIndex:
    global _schema_singleton, _warned_no_schema
    if _schema_singleton is not None:
        return _schema_singleton

    apps_root = get_bench_apps_root()
    if apps_root:
        _schema_singleton = SchemaIndex.build(apps_root)
        return _schema_singleton

    cache_root = _find_nearest(fs_path, ".frappe_lint_schema_cache.json")
    if cache_root:
        _schema_singleton = SchemaIndex.load_cache(
            os.path.join(cache_root, ".frappe_lint_schema_cache.json"))
        return _schema_singleton

    if not _warned_no_schema:
        _warned_no_schema = True
        ls.window_show_message(types.ShowMessageParams(
            type=types.MessageType.Warning,
            message=("frappe-lint: no bench available (frappe isn't importable from this "
                     "process) and no .frappe_lint_schema_cache.json found above any open "
                     "file -- schema-aware rules (unknown DocType/field checks) are disabled "
                     "for this session. Run 'bench lint-schema <app>' and commit the cache, "
                     "or point this editor's Python at the bench's own env/bin/python3."),
        ))
    _schema_singleton = SchemaIndex()  # empty: schema-dependent rules will just find nothing to flag
    return _schema_singleton


def _find_project_root(fs_path: str) -> str | None:
    """The directory to build the cross-file ProjectIndex from -- the same
    apps/<app>/<app> package directory `bench lint <app>` scans, so the
    editor and the CLI agree on what "the project" is.

    Derived from the file's position under the bench, NOT from finding a
    frappe_lint.toml. An earlier version only built a project index when a
    toml was found; none of the apps had one, so every cross-file rule
    (CACHE001/CACHE006/SCH006) silently never ran in the editor -- 24
    CACHE001 findings the CLI reported on one file showed as zero in VS
    Code. Falls back to the toml's directory only when this process has
    no bench to derive a path from."""
    apps_root = get_bench_apps_root()
    if apps_root:
        rel = os.path.relpath(os.path.abspath(fs_path), apps_root)
        if not rel.startswith(".."):
            app = rel.split(os.sep)[0]
            package_dir = os.path.join(apps_root, app, app)
            if os.path.isdir(package_dir):
                return package_dir
    return _find_app_root(fs_path)


def _get_project(project_root: str, rebuild: bool = False) -> ProjectIndex:
    if rebuild or project_root not in _project_by_root:
        _project_by_root[project_root] = ProjectIndex.build(project_root)
    return _project_by_root[project_root]


def _to_lsp_diagnostics(diags, source: str) -> list[types.Diagnostic]:
    """Three-tier fallback, from most to least precise, depending on what
    the originating Diagnostic actually captured:
      1. Full span (col + end_line + end_col) -- e.g. an unknown DocType
         string, an unbounded get_all() call -- squiggles exactly that
         token/expression, nothing more.
      2. col only, no end -- e.g. a bare `except:` -- squiggles from that
         column to the end of ITS OWN line (never the node's own AST
         "end", which for a compound statement like an except block would
         span the whole body).
      3. Neither -- squiggles the whole line, same as every diagnostic did
         before this was added. Never worse than the old behavior, only
         better when position info is available (which is most rules)."""
    lines = source.splitlines()
    out = []

    def u16(line1: int, byte_col: int) -> int:
        # ast columns are UTF-8 byte offsets; LSP positions are UTF-16 code units. They only differ on a
        # line with non-ASCII text in front of the node -- which the squiggle must still land correctly on.
        return _code_fixes.utf16_col(lines[line1 - 1] if 0 < line1 <= len(lines) else "", byte_col)

    for d in diags:
        line0 = max(0, d.line - 1)
        line_text_len = u16(d.line, 10 ** 9) if line0 < len(lines) else 0

        if d.col is not None and d.end_line is not None and d.end_col is not None:
            start_char, end_line0, end_char = u16(d.line, d.col), max(0, d.end_line - 1), u16(d.end_line, d.end_col)
        elif d.col is not None:
            start_char, end_line0, end_char = u16(d.line, d.col), line0, line_text_len
        else:
            start_char, end_line0, end_char = 0, line0, line_text_len

        data = {k: v for k, v in (("fix", d.fix), ("detail", d.detail)) if v}
        out.append(types.Diagnostic(
            range=types.Range(
                start=types.Position(line=line0, character=start_char),
                end=types.Position(line=end_line0, character=end_char),
            ),
            message=f"[{d.rule_id}] {d.message}",
            severity=_SEVERITY_MAP.get(d.severity, types.DiagnosticSeverity.Warning),
            source="frappe-lint",
            code=d.rule_id,
            data=data or None,
        ))
    return out


def _lint_and_publish(ls: LanguageServer, uri: str, force_project_rebuild: bool = False,
                      typing: bool = False) -> None:
    doc = ls.workspace.get_text_document(uri)
    source = doc.source
    fs_path = to_fs_path(uri) or uri

    try:
        tree = ast.parse(source)
        _last_good[uri] = (source, tree)
    except SyntaxError:
        cached = _last_good.get(uri)
        if cached is None:
            ls.text_document_publish_diagnostics(
                types.PublishDiagnosticsParams(uri=uri, diagnostics=[]))
            return
        source, tree = cached  # lint the last version that actually parsed

    app_root = _find_app_root(fs_path)  # per-app config + baseline only; optional
    config = LintConfig.load(os.path.join(app_root, "frappe_lint.toml") if app_root else None)
    schema = _get_schema(ls, fs_path)  # bench-wide: needs no app_root
    project_root = _find_project_root(fs_path)  # derived from bench layout: needs no toml either
    project = _get_project(project_root, rebuild=force_project_rebuild) if project_root else None

    ctx = RuleContext(path=fs_path, source=source, tree=tree, schema=schema, project_index=project)

    all_diags = []
    for cls in registered_rules():
        try:
            all_diags.extend(cls(ctx).run())
        except Exception as exc:  # one broken rule must not blank every other rule's diagnostics
            ls.window_log_message(types.LogMessageParams(
                type=types.MessageType.Error,
                message=f"frappe-lint: rule {getattr(cls, 'rule_id', cls.__name__)} crashed on "
                        f"{fs_path}: {exc!r}",
            ))

    try:
        yaml_rules = load_yaml_rules(_RULES_DIR)  # re-read every pass -- true hot reload, <1ms
        all_diags.extend(run_yaml_rules(yaml_rules, fs_path, tree))
    except Exception as exc:
        ls.window_log_message(types.LogMessageParams(
            type=types.MessageType.Error,
            message=f"frappe-lint: YAML rule evaluation failed: {exc!r}",
        ))

    resolved = []
    for d in all_diags:
        sev = config.effective_severity(d.rule_id, d.severity, d.file)
        if sev is None:
            continue
        d.severity = sev
        resolved.append(d)
    resolved = apply_suppressions(resolved, {fs_path: source.splitlines()})
    if typing:
        resolved = [d for d in resolved if d.rule_id not in _HELD_BACK_WHILE_TYPING]

    if app_root:
        baseline_path = os.path.join(app_root, ".frappe_lint_baseline.json")
        baseline_keys = load_baseline(baseline_path)
        resolved = [d for d in resolved if portable_key(d, baseline_path) not in baseline_keys]

    ls.text_document_publish_diagnostics(
        types.PublishDiagnosticsParams(uri=uri, diagnostics=_to_lsp_diagnostics(resolved, source)))


async def _debounced_lint(ls: LanguageServer, uri: str) -> None:
    gen = _generation.get(uri, 0) + 1
    _generation[uri] = gen
    await asyncio.sleep(DEBOUNCE_SECONDS)
    if _generation.get(uri) != gen:
        return  # a newer edit superseded this one while we were sleeping
    _lint_and_publish(ls, uri, typing=True)


@server.feature(types.TEXT_DOCUMENT_DID_OPEN)
def did_open(ls: LanguageServer, params: types.DidOpenTextDocumentParams) -> None:
    _lint_and_publish(ls, params.text_document.uri)


@server.feature(types.TEXT_DOCUMENT_DID_CHANGE)
async def did_change(ls: LanguageServer, params: types.DidChangeTextDocumentParams) -> None:
    await _debounced_lint(ls, params.text_document.uri)


@server.feature(types.TEXT_DOCUMENT_DID_SAVE)
def did_save(ls: LanguageServer, params: types.DidSaveTextDocumentParams) -> None:
    uri = params.text_document.uri
    _generation[uri] = _generation.get(uri, 0) + 1  # invalidate any in-flight debounce
    _lint_and_publish(ls, uri, force_project_rebuild=True)


@server.feature(types.TEXT_DOCUMENT_DID_CLOSE)
def did_close(ls: LanguageServer, params: types.DidCloseTextDocumentParams) -> None:
    uri = params.text_document.uri
    _last_good.pop(uri, None)
    _generation.pop(uri, None)
    ls.text_document_publish_diagnostics(types.PublishDiagnosticsParams(uri=uri, diagnostics=[]))


_roles_cache: list | None = None

# The language server always runs the repo's current code, but the VS Code extension is a separate,
# installed copy that only changes when it is reinstalled. Code lenses name commands that live in the
# extension, so a stale extension would show buttons that fail with "command not found". The client
# therefore reports its version at initialize, and lenses are only offered to a client new enough to
# own their commands. Bump this when a lens / command is added that an older extension doesn't have.
MIN_CLIENT_VERSION_FOR_LENSES = (0, 3, 1)   # 0.3.0 had the commands but did not report its version
# Quick fixes that ask a question (limit, timeout, Error Log message, fields, suppression reason) run
# through frappeLint.applyFix in the extension. A client without it is only offered the fixes that need
# no answer, rather than buttons that fail with "command not found".
MIN_CLIENT_VERSION_FOR_INPUT_FIXES = (0, 6, 0)
_client_version: tuple | None = None


def _parse_version(text) -> tuple | None:
    try:
        return tuple(int(x) for x in str(text).split(".")[:3])
    except (TypeError, ValueError):
        return None


@server.feature(types.INITIALIZE)
def initialize(ls: LanguageServer, params: types.InitializeParams) -> None:
    global _client_version
    opts = params.initialization_options
    _client_version = _parse_version(opts.get("clientVersion") if isinstance(opts, dict) else None)

_ITEM_KIND = {
    "key": types.CompletionItemKind.Property, "field": types.CompletionItemKind.Field,
    "doctype": types.CompletionItemKind.Class, "function": types.CompletionItemKind.Function,
    "enum": types.CompletionItemKind.EnumMember, "role": types.CompletionItemKind.Value,
    "value": types.CompletionItemKind.Value, "table": types.CompletionItemKind.Struct,
    "hint": types.CompletionItemKind.Text,
}


def _get_roles() -> list:
    global _roles_cache
    if _roles_cache is None:
        _roles_cache = _completion.build_roles_index(get_bench_apps_root())
    return _roles_cache


@server.feature(types.TEXT_DOCUMENT_COMPLETION,
                types.CompletionOptions(trigger_characters=COMPLETION_TRIGGERS))
def completion(ls: LanguageServer, params: types.CompletionParams):
    """Suggestions inside GET_CONFIGS / POST_CONFIGS entries: config keys, DocTypes,
    and field names of the doctype already typed in that entry. Anywhere else the
    list is empty, so it never competes with the Python language server."""
    uri = params.text_document.uri
    doc = ls.workspace.get_text_document(uri)
    fs_path = to_fs_path(uri) or uri
    try:
        schema = _get_schema(ls, fs_path)
        project_root = _find_project_root(fs_path)
        project = (lambda: _get_project(project_root)) if project_root else None
        items = _completion.complete(doc.source, params.position.line, params.position.character,
                                     schema, fs_path, project=project, roles=_get_roles)
    except Exception as exc:  # completion must never throw into the editor
        ls.window_log_message(types.LogMessageParams(
            type=types.MessageType.Error, message=f"frappe-lint: completion failed: {exc!r}"))
        return None
    out = []
    for it in items:
        out.append(types.CompletionItem(
            label=it.label,
            kind=_ITEM_KIND.get(it.kind, types.CompletionItemKind.Text),
            detail=it.detail or None,
            documentation=types.MarkupContent(kind=types.MarkupKind.Markdown, value=it.documentation)
            if it.documentation else None,
            sort_text=it.sort, filter_text=it.filter_text or it.label,
            insert_text_format=types.InsertTextFormat.Snippet if it.snippet else types.InsertTextFormat.PlainText,
            text_edit=types.TextEdit(
                range=types.Range(start=types.Position(line=it.start[0], character=it.start[1]),
                                  end=types.Position(line=it.end[0], character=it.end[1])),
                new_text=it.new_text),
        ))
    return types.CompletionList(is_incomplete=False, items=out)


# ---- warm-up: pay the one-off costs when the editor connects, not on the first keystroke
@server.feature(types.INITIALIZED)
def initialized(ls: LanguageServer, params) -> None:
    """Building the DocType schema takes ~1.5s on a warm disk and measured 11s on a cold
    one. Done lazily it made the FIRST completion arrive after VS Code had already given up
    on it, which looks exactly like 'suggestions don't work'. Doing it here, in the
    background, means the first request finds everything ready."""
    def warm():
        try:
            if get_bench_apps_root():
                _get_schema(ls, "")
                _get_roles()
        except Exception as exc:
            ls.window_log_message(types.LogMessageParams(
                type=types.MessageType.Warning, message=f"frappe-lint: warm-up failed: {exc!r}"))
    threading.Thread(target=warm, name="frappe-lint-warmup", daemon=True).start()


# ---- code lens: "Pick fields..." above every list of field names in a config
@server.feature(types.TEXT_DOCUMENT_CODE_LENS, types.CodeLensOptions(resolve_provider=False))
def code_lens(ls: LanguageServer, params: types.CodeLensParams):
    uri = params.text_document.uri
    doc = ls.workspace.get_text_document(uri)
    if "_CONFIGS" not in doc.source:
        return []
    if _client_version is None or _client_version < MIN_CLIENT_VERSION_FOR_LENSES:
        # A stale (or version-less) extension can't run our lens commands. Say so once, clearly; the
        # click reloads the window, which is the step that follows `bench lint-vscode-install`.
        return [types.CodeLens(
            range=types.Range(start=types.Position(line=0, character=0), end=types.Position(line=0, character=1)),
            command=types.Command(
                title="$(warning) frappe-lint: your VS Code extension is out of date. Run `bench lint-vscode-install`, "
                      "then click here to reload the window",
                command="workbench.action.reloadWindow"))]
    try:
        lists = _completion.field_lists(doc.source, _get_schema(ls, to_fs_path(uri) or uri))
        containers = _scaffold.container_lenses(doc.source)
    except Exception as exc:
        ls.window_log_message(types.LogMessageParams(
            type=types.MessageType.Error, message=f"frappe-lint: code lens failed: {exc!r}"))
        return []
    add_lenses = [types.CodeLens(
        range=types.Range(start=types.Position(line=c["line"], character=0),
                          end=types.Position(line=c["line"], character=1)),
        command=types.Command(title=f"$(add) New {c['kind'].upper()} config from DocType…",
                              command="frappeLint.scaffoldConfig", arguments=[uri, c["kind"]]))
        for c in containers]
    return add_lenses + [types.CodeLens(
        range=types.Range(start=types.Position(line=d["line"], character=d["character"]),
                          end=types.Position(line=d["line"], character=d["character"] + 1)),
        command=types.Command(title=f"$(checklist) Pick fields… · {d['doctype']}",
                              command="frappeLint.pickFields",
                              arguments=[uri, d["line"], d["character"], d["label"]]))
        for d in lists]


def _args(args):
    """pygls hands command arguments either spread or as one list, depending on version."""
    return list(args[0]) if len(args) == 1 and isinstance(args[0], (list, tuple)) else list(args)


# ---- quick fixes (lightbulb)
def _overlap(a: types.Range, b: types.Range) -> bool:
    return not ((a.end.line, a.end.character) < (b.start.line, b.start.character)
                or (b.end.line, b.end.character) < (a.start.line, a.start.character))


def _as_action(uri: str, source: str, fx, context_diags) -> types.CodeAction:
    edits = [types.TextEdit(
        range=types.Range(start=types.Position(line=e["start"][0], character=e["start"][1]),
                          end=types.Position(line=e["end"][0], character=e["end"][1])),
        new_text=e["new_text"]) for e in _fixes.to_positions(source, fx)]
    first = edits[0].range if edits else None
    matching = [d for d in context_diags if d.code == fx.rule_id and first is not None
                and _overlap(d.range, types.Range(start=first.start, end=first.end))] or \
               [d for d in context_diags if d.code == fx.rule_id]
    return types.CodeAction(
        title=fx.title, kind=types.CodeActionKind.QuickFix, diagnostics=matching or None,
        is_preferred=fx.preferred or None, edit=types.WorkspaceEdit(changes={uri: edits}))


def _finding_ref(source_lines: list[str], d) -> dict:
    """What the client hands back to identify a finding: the rule, where its diagnostic was published
    (LSP positions) and the extras the rule attached. Re-resolved against the current text each time."""
    data = d.data if isinstance(d.data, dict) else {}
    return {"rule": d.code,
            "start": [d.range.start.line, d.range.start.character],
            "end": [d.range.end.line, d.range.end.character],
            "fix": data.get("fix"), "detail": data.get("detail")}


def _resolve_ref(source: str, ref: dict) -> dict:
    """LSP positions -> the (line, byte column, end) that code_fixes locates nodes by."""
    lines = source.splitlines()

    def at(pos):
        line0, ch = pos
        text = lines[line0] if 0 <= line0 < len(lines) else ""
        return line0 + 1, _code_fixes.byte_col(text, ch)

    line, col = at(ref["start"])
    end = at(ref["end"])
    return {"rule_id": ref["rule"], "line": line, "col": col, "end": end,
            "fix": ref.get("fix"), "detail": ref.get("detail")}


def _code_fix_actions(ls, uri: str, source: str, diags, schema) -> list:
    allow_input = _client_version is not None and _client_version >= MIN_CLIENT_VERSION_FOR_INPUT_FIXES
    lines = source.splitlines()
    actions = []
    for d in diags:
        if d.source != "frappe-lint" or not isinstance(d.code, str) or not d.code.startswith("FRP-"):
            continue
        ref = _finding_ref(lines, d)
        r = _resolve_ref(source, ref)
        for spec in _code_fixes.fixes_for_finding(source, r["rule_id"], r["line"], r["col"], r["end"],
                                                  fix=r["fix"], detail=r["detail"], schema=schema,
                                                  allow_input=allow_input):
            if spec.edits is not None:
                edits = [types.TextEdit(
                    range=types.Range(start=types.Position(line=e["start"][0], character=e["start"][1]),
                                      end=types.Position(line=e["end"][0], character=e["end"][1])),
                    new_text=e["new_text"]) for e in _code_fixes.to_lsp_edits(source, spec.edits)]
                actions.append(types.CodeAction(
                    title=spec.title, kind=types.CodeActionKind.QuickFix, diagnostics=[d],
                    is_preferred=spec.preferred or None, edit=types.WorkspaceEdit(changes={uri: edits})))
            else:
                actions.append(types.CodeAction(
                    title=spec.title, kind=types.CodeActionKind.QuickFix, diagnostics=[d],
                    is_preferred=spec.preferred or None,
                    command=types.Command(title=spec.title, command="frappeLint.applyFix",
                                          arguments=[uri, ref, spec.fix_id])))
    return actions


@server.feature(types.TEXT_DOCUMENT_CODE_ACTION,
                types.CodeActionOptions(code_action_kinds=[types.CodeActionKind.QuickFix]))
def code_action(ls: LanguageServer, params: types.CodeActionParams):
    """One-click fixes. For API Engine configs: did-you-mean, rename/convert/remove Factory keywords,
    True/False and number literals, wrap a lone string in a list, add a missing key, move a misplaced
    key up, add the join key to `fields`, drop a Table field, drop a duplicate (fixes.py). For the code
    rules: add `methods=`, `limit_page_length=`, `timeout=`, log a swallowed error, replace `*` with
    chosen fields, ... and "Suppress with a reason" on any of them (code_fixes.py). Only offered when the
    right answer is mechanical or the user supplies it."""
    wanted = params.context.only
    if wanted and not any(str(k).startswith("quickfix") for k in wanted):
        return []
    uri = params.text_document.uri
    source = ls.workspace.get_text_document(uri).source
    diags = list(params.context.diagnostics or [])
    actions = []
    try:
        schema = _get_schema(ls, to_fs_path(uri) or uri)
        if "_CONFIGS" in source:
            r = params.range
            found = _fixes.fixes_in_range(source, (r.start.line, r.start.character), (r.end.line, r.end.character), schema)
            for d in diags:                       # CFG001-003: the did-you-mean rides on the diagnostic
                data = d.data if isinstance(d.data, dict) else {}
                found += _fixes.fixes_for_diagnostic(
                    source, (d.range.start.line, d.range.start.character), (d.range.end.line, d.range.end.character),
                    d.code, data.get("fix"))
            seen = set()
            for fx in found:
                k = (fx.title, tuple(fx.edits))
                if k not in seen:
                    seen.add(k)
                    actions.append(_as_action(uri, source, fx, diags))
        actions += _code_fix_actions(ls, uri, source, diags, schema)
    except Exception as exc:
        ls.window_log_message(types.LogMessageParams(
            type=types.MessageType.Error, message=f"frappe-lint: quick fix failed: {exc!r}"))
        return []
    return actions


@server.command("frappe-lint.fixPrompt")
def fix_prompt(ls: LanguageServer, *args):
    """What to ask for a fix that needs an answer -> {kind, title, prompt, value, ...} or null."""
    uri, ref, fix_id = _args(args)[:3]
    source = ls.workspace.get_text_document(uri).source
    r = _resolve_ref(source, ref)
    return _code_fixes.prompt_for(source, r["rule_id"], fix_id, r["line"], r["col"], r["end"],
                                  fix=r["fix"], detail=r["detail"], schema=_get_schema(ls, to_fs_path(uri) or uri))


@server.command("frappe-lint.fixEdit")
def fix_edit(ls: LanguageServer, *args):
    """The edits for that fix once the user answered -> {edits: [{start, end, new_text}]} or {error: why}."""
    uri, ref, fix_id, answer = _args(args)[:4]
    source = ls.workspace.get_text_document(uri).source
    r = _resolve_ref(source, ref)
    try:
        edits = _code_fixes.resolve_input_fix(
            source, r["rule_id"], fix_id, r["line"], r["col"], r["end"], answer, fix=r["fix"], detail=r["detail"],
            schema=_get_schema(ls, to_fs_path(uri) or uri))
    except (_code_fixes.FixInputError, LookupError) as exc:
        return {"error": str(exc)}
    return {"edits": _code_fixes.to_lsp_edits(source, edits)}


# ---- scaffold: "New config from DocType..."
@server.command("frappe-lint.listDoctypes")
def list_doctypes(ls: LanguageServer, *args):
    uri = _args(args)[0]
    return _scaffold.list_doctypes(_get_schema(ls, to_fs_path(uri) or uri), to_fs_path(uri) or "")


@server.command("frappe-lint.scaffoldInfo")
def scaffold_info(ls: LanguageServer, *args):
    uri, kind, doctype = _args(args)[:3]
    try:
        return _scaffold.scaffold_info(ls.workspace.get_text_document(uri).source,
                                       _get_schema(ls, to_fs_path(uri) or uri), kind, doctype, get_bench_apps_root())
    except ValueError as exc:
        return {"error": str(exc)}


@server.command("frappe-lint.scaffoldEdit")
def scaffold_edit(ls: LanguageServer, *args):
    uri, kind, doctype, key, fields = _args(args)[:5]
    try:
        return _scaffold.scaffold_edit(ls.workspace.get_text_document(uri).source,
                                       _get_schema(ls, to_fs_path(uri) or uri), kind, doctype, key, list(fields))
    except ValueError as exc:
        return {"error": str(exc)}


@server.command("frappe-lint.fieldCandidates")
def field_candidates(ls: LanguageServer, *args):
    """Fields the list at (uri, line, character) doesn't have yet -> [{label, detail, documentation}]."""
    uri, line, char = _args(args)[:3]
    doc = ls.workspace.get_text_document(uri)
    items = _completion.pick_candidates(doc.source, line, char, _get_schema(ls, to_fs_path(uri) or uri))
    return [{"label": i.label, "detail": i.detail, "documentation": i.documentation} for i in items]


@server.command("frappe-lint.fieldEdit")
def field_edit(ls: LanguageServer, *args):
    """The edit that appends the chosen names to that list -> {start, end, new_text} or null."""
    uri, line, char, names = _args(args)[:4]
    return _completion.pick_edit(ls.workspace.get_text_document(uri).source, line, char, list(names))


@server.command("frappe-lint.fieldPanel")
def field_panel(ls: LanguageServer, *args):
    """For the side panel: the field list the cursor is in, with ALL fields that fit it, each ticked
    when already listed -> {label, doctype, line, character, fields:[{name, detail, doc, listed, unknown}]}
    or null when the cursor isn't in a field list."""
    uri, line, char = _args(args)[:3]
    doc = ls.workspace.get_text_document(uri)
    if "_CONFIGS" not in doc.source:               # called on every cursor move: stay free for ordinary files
        return None
    return _completion.panel_fields(doc.source, line, char, _get_schema(ls, to_fs_path(uri) or uri))


@server.command("frappe-lint.fieldToggle")
def field_toggle(ls: LanguageServer, *args):
    """Tick / untick in the side panel: ONE minimal edit that adds `add` to and removes `remove` from the
    list whose `[` is at (line, character) -> {start, end, new_text} or null (nothing to change)."""
    uri, line, char, add, remove = _args(args)[:5]
    return _completion.toggle_edit(ls.workspace.get_text_document(uri).source, line, char, list(add), list(remove))


@server.command("frappe-lint.explain")
def explain_here(ls: LanguageServer, *args):
    """Plain-language answer to 'why am I not getting suggestions here?' -> [str]."""
    uri, line, char = _args(args)[:3]
    doc = ls.workspace.get_text_document(uri)
    return _completion.explain(doc.source, line, char, _get_schema(ls, to_fs_path(uri) or uri))


@server.command("frappe-lint.reloadSchema")
def reload_schema(ls: LanguageServer, *args) -> None:
    """Drop the cached SchemaIndex and every cached ProjectIndex so the
    next lint pass rebuilds them -- for when a DocType changed elsewhere
    in the bench, or an app's code changed enough to warrant a fresh
    ProjectIndex sooner than the next save."""
    global _schema_singleton, _warned_no_schema, _roles_cache
    _schema_singleton = None
    _warned_no_schema = False
    _roles_cache = None
    _project_by_root.clear()
    ls.window_show_message(types.ShowMessageParams(
        type=types.MessageType.Info, message="frappe-lint: schema and project caches cleared."))


def main() -> None:
    server.start_io()


if __name__ == "__main__":
    main()
