# frappe-lint

AST-based, schema-aware static checks for Frappe apps. Ships as part of
`doppio`, exposed as `bench lint*` commands.

**Writing app code? Start with [GUIDE.md](GUIDE.md)** -- setup, what each
severity means, do/don't, and the full rule catalog. This README is the
maintainer's side: design decisions, performance numbers, CI and editor internals.

## Run it

```bash
bench lint <app>                # e.g. bench lint core
bench lint <app> --path api     # only that subpath of the app
bench lint-rules                # list every active rule
```

First run in a fresh app: freeze the existing findings so CI only ever
gates on *new* violations, and snapshot the DocType schema so CI (which
typically checks out only that one app, not the whole bench) can resolve
DocTypes without the sibling apps present.

```bash
bench lint-schema <app>     # writes .frappe_lint_schema_cache.json
bench lint-baseline <app>   # writes .frappe_lint_baseline.json
git add frappe_lint.toml .frappe_lint_baseline.json .frappe_lint_schema_cache.json
```

Regenerate the schema cache whenever a DocType changes anywhere in the
bench -- not just in the app being linted -- otherwise schema-aware rules
run against a stale picture.

Baseline entries are keyed by path *relative to the baseline file's own
directory* (`FRP-ERR001:core/sync_handler.py:30`), so a baseline committed
from one machine matches on a teammate's bench and in CI regardless of
where the checkout lives. (An earlier version keyed on the absolute scan
path, which silently matched nothing anywhere else -- `bench lint-selftest`
now includes a regression test that moves a baselined app to a different
path and checks nothing resurfaces.) Line numbers still drift if code above
a finding changes; re-run `bench lint-baseline <app>` after large edits.

## Rule tiers

- **Tier A (YAML, `rules.d/*.yaml`)** -- mechanical call-shape checks
  (forbidden call, required/forbidden kwarg). Drop a file in, it's picked
  up on the next run, no code change.
- **Tier B (Python, `rules/*.py`)** -- anything needing cross-file
  resolution, the DocType schema, or dataflow (e.g. the SQL-injection
  taint tracer in `security_rules.py`). A class decorated `@rule(...)`,
  auto-registered by import.

Every shipped rule has a `fixtures/<RULE_ID>/{bad.py,good.py}` pair (or a
`bad/`/`good/` project-style pair for rules needing a specific filename
or a real path). Run `bench lint-selftest` before raising any rule above
`info` -- a rule with no `good.py` is how false positives ship.

## Turning a rule off or down (no code change)

Edit the target app's `frappe_lint.toml`:

```toml
[rules]
FRP-SCH006 = "off"
FRP-CACHE006 = "info"
[rules.FRP-OBS001]
severity = "off"
paths = ["/scripts/", "/commands/"]
```

Or suppress one occurrence inline, with a mandatory reason:

```python
result = frappe.get_all("X")  # frappe-lint: ignore[FRP-SEC005] perms enforced by factory layer
```

## CI and pre-commit

Templates in `ci_templates/` -- copy into the target app's own repo,
replace `<APP_NAME>`, read the comments at the top of each (they state
what's assumed and why):

- `ci_templates/pre-commit-config.yaml` -- local git hook, runs inside an
  activated bench (`bench lint` needs one).
- `ci_templates/github-actions-frappe-lint.yml` -- runs on a plain
  `ubuntu-latest` runner with **no bench at all**. The engine itself
  never imports `frappe` -- pure AST analysis plus reading DocType JSON
  off disk -- so CI only needs Python, PyYAML, tomli, this app's repo,
  and a checkout of `doppio`. Verified by running it with `frappe`
  import actively blocked and confirming it still works correctly, and
  separately confirming it fails loudly (not silently-wrong) when
  `.frappe_lint_schema_cache.json` is missing and there's no bench to
  fall back to walking.

## Live in-editor feedback (LSP)

**VS Code: zero setup.** `bench install-app doppio` installs the
frappe-lint extension into your actual VS Code automatically (via an
`after_install` hook), if `code` is on PATH. Reload any open VS Code
window (command palette -> "Developer: Reload Window") and any Python
file inside the bench gets live diagnostics -- no settings, no
per-project config. The extension auto-detects the bench root by walking
up from whatever's open looking for `sites/apps.txt`, then derives
`env/bin/python3` and `apps/doppio` from that.

If `doppio` was installed before VS Code was, or the extension needs
reinstalling after an update:

```bash
bench lint-vscode-install
```

`frappeLint.benchPythonPath` / `frappeLint.doppioPath` still exist as
settings, but only as an override for a non-standard bench layout the
auto-detection can't find -- never required.

**Other editors:** one server, standard LSP -- any editor with an LSP
client can attach.

- `bench lint-lsp` -- starts the language server on stdio, for pointing
  a generic LSP client at.
- `editors/nvim/frappe-lint.lua` -- Neovim's built-in `vim.lsp`, no
  plugin needed. Set `BENCH_PATH` and source it.

**What was actually verified, stated precisely:** the server was tested
end-to-end over the real LSP protocol -- a genuine JSON-RPC client
(`lsp/smoke_test.py`) spawns the real `bench lint-lsp` subprocess and
confirms the initialize handshake, `didOpen` producing the correct
diagnostic, a debounced `didChange` correctly clearing it once the bug
is fixed, invalid syntax mid-edit not crashing the server (last-known-
good diagnostics stay up rather than blanking), and baseline suppression
working in the live path:

```bash
python3 -m doppio.frappe_lint.lsp.smoke_test
```

The VS Code path specifically was also confirmed against a real,
already-running VS Code window (not just the Extension Development
Host): `bench lint-vscode-install` was run for real, `code
--list-extensions` confirmed `doppio.frappe-lint` installed, and a
screenshot from that actual window showed the correct diagnostic --
message, rule code, and `frappe-lint` as the source -- on a deliberately
broken file, with no manual settings.json anywhere. The Neovim config
was not GUI-tested (Neovim isn't installed in the environment that built
this) -- standard, correct wiring for the same proven server, but treat
it like any other unreviewed diff before trusting it blindly.

**Performance numbers that shaped the design** (measured against the
`core` reference app, and corrected once already -- see "Why cache the
schema at all?" below): building the DocType schema from a whole bench
takes ~0.9s on a warm filesystem -- still never done on a keystroke, but
cheap enough to always live-scan once per session whenever a real bench
is available, in preference to any `.frappe_lint_schema_cache.json` file
even if one exists. Rebuilding one app's `ProjectIndex` takes ~0.6s --
done on save, not on every keystroke. A full 19-rule pass against one
file, reusing cached schema/project state, takes ~4ms -- that's the only
thing that runs on the debounced (300ms) per-keystroke path.

### Why cache the schema at all, if live-scanning is fast?

Speed was never the real reason. `SchemaIndex.build(apps_root)` *is* the
live scan -- glob every `doctype/*.json` across the bench, parse each
one. Timed in this session: ~0.87s of that ~0.9s is the directory walk
itself (`glob`), ~0.05s is parsing 1,200+ small JSON files. An earlier
"~9s, so it has to be cached" framing was a cold-filesystem-cache
outlier, not a stable cost, and got corrected once that was checked
properly.

The cache file (`.frappe_lint_schema_cache.json`) exists for exactly one
reason: **CI, and a solo app checkout, don't have the other apps' source
on disk at all.** A GitHub Actions runner that checks out only `core`
has no `doctype/*.json` for the other 19 apps to glob -- no scan, live
or otherwise, can find files that aren't there. The cache is a portable
snapshot that ships with the one app's repo for exactly that situation.

Because of this, `bench lint`/`bench lint-lsp` **prefer a live scan over
the cache file whenever a real bench is available** (frappe importable),
even if a cache file exists -- freshness costs nothing at ~0.9s, so
there's no reason to risk a stale cache locally (add a DocType elsewhere
in the bench, forget to re-run `bench lint-schema`, and a
cache-preferring linter would silently keep flagging it as unknown). The
cache is only ever read when there's no reliable bench under the process
at all -- see `cli.py`'s `_load_schema` and `lsp/server.py`'s
`_get_schema`, which both implement this same priority.

## Config authoring (live completion + structure checks)

Writing an API Engine config (`GET_CONFIGS` / `POST_CONFIGS` in `<app>/config/*.py`) gets
two things in the editor, both driven by the same three pieces:

| Piece | File | Job |
|---|---|---|
| **Contract** | `core/core/api_engine/config_schema.json` (vendored: `data/config_schema.json`) | The one declarative list of keys, types, enums, defaults, GET/POST applicability and Factory-era keywords. `contract.py` loads it. |
| **Model + walker** | `config_model.py` | Finds entries by anchor (`GET_CONFIGS = {...}`, `NAME["k"] = {...}`, `NAME.update({...})`) and validates each against the contract and the DocType schema. Rules `FRP-CFG010`-`CFG023` are thin views over it. |
| **Completion** | `completion.py` + the handler in `lsp/server.py` | A pure `complete(source, line, char, schema, ...)`; the LSP handler only converts to protocol objects. |

**What it does:** suggests config keys (only those valid for GET vs POST, required first, with a
snippet skeleton), DocType names (current app first), field names *of the doctype already typed in
that entry* (Table and layout fields excluded; `date_field` only Date/Datetime; `link_field` ranks the
Link that points at the related doctype first), child-table keys and their child doctype, roles
(learned from other configs + stock roles), enums, booleans. It validates structure while you type.

**Engine-only.** Only the API Engine exists. A legacy Factory (v1) keyword (`success_message`,
`child_table`, `parent_field`, `is_single`, `rate_per_minute`, `fast_mode`, ...) is a
**warning** (`FRP-CFG011`) that names the Engine replacement, never a completion.

**Why not parso / tree-sitter for half-typed code.** The buffer rarely parses mid-edit, so
`complete()` tries `ast.parse` as-is (VS Code auto-closes quotes and brackets, so this usually works),
and otherwise *repairs the text left of the cursor* (closes the open string, supplies `None` for a
missing dict value, closes the brackets). A lone `{"fil"}` parses but as a **set**, so that case is repaired
too. A `"doctype"` typed *after* the cursor is recovered by scanning the enclosing dict in the full
text. This needs no new dependency and keeps one `ast` model for rules and completion.

**Typing-aware diagnostics.** On `didChange` the completeness findings (`CFG014` missing key, `CFG016`
link_field not selected, `CFG020`) are held back; they appear on open and save. Everything else is
live. VS Code turns string quick-suggestions off for Python, so the server advertises trigger
characters (`"` `'` `,` `[` `{` `:` space); the handler returns immediately for any file that doesn't
contain `GET_CONFIGS` / `POST_CONFIGS`.

### Field picker, hints and "why no suggestions?"

- **Fields side panel.** The right-hand **Fields** panel is compact (11px
  text, 19px rows, a filter box): a tick box per field showing **every field that fits the list under your
  cursor** (`fields`, `search_fields`, `sort_by`, `filters.optional` / `mandatory`, each related-parent's
  `fields`, each child table's `fields`; the header names the list and its doctype, with a ticked/total
  count; `sort_by` only offers sortable fields, `search_fields` only text fields, as typing would). Fields
  already in the list are ticked. **Tick a field to add it, untick to remove it** -- each click is one small
  edit that keeps the list the way it was written (single line / one-per-line, trailing comma, comments),
  so Undo works. The panel follows the cursor and keeps the last list when you click elsewhere. A name in
  the list that doesn't fit it shows with a ⚠ so you can untick it. The code lens
  `Pick fields… · <DocType>` above every list (and `frappe-lint: Show the fields panel for the list at the
  cursor`) opens the panel on that list. A pop-up version for quick adds remains in the palette
  (`frappe-lint: Quick-add fields to the list at the cursor`).
  **Where it lives.** In the right-hand (secondary) side bar, next to your code, so it doesn't compete with
  Explorer: the extension contributes its container with `contributes.viewsContainers.secondarySidebar`
  (needs VS Code 1.142+, the version this was checked against; older builds don't know the key, so the
  manifest's `engines` refuses them rather than silently showing nothing). The lens, the palette command
  or *View: Toggle Secondary Side Bar* (Ctrl+Alt+B) opens it. It can be dragged anywhere else and VS Code
  remembers. The panel is a webview (`media/panel.html`) rather than a native tree because a tree's font
  and row height can't be set by an extension. The server does the work (`frappe-lint.fieldPanel` /
  `fieldToggle`); `extension.js` is the webview host and the `WorkspaceEdit`.
- **`alias` suggests only listed fields.** Inside `"alias": {"…"}` (the entry's own and each related
  parent's) the key list is limited to the fields already in that entry's `fields` -- the engine rejects
  an alias for a field that isn't listed -- minus the ones that already have an alias. With no `fields`
  yet it says "list the fields first". Driven by `restrict_to_sibling` in the contract.
- **A spot completion can't help says why** (a non-inserting `⚠` item): no `"doctype"` typed yet, the
  doctype isn't a known DocType (with a did-you-mean), or every field is already listed. Silence used to
  look identical to "broken".
- **`frappe-lint: Why no suggestions here?`** prints the diagnosis for the cursor position: not a config
  file / not inside an entry / a syntax error elsewhere in the file / doctype unknown / N suggestions
  available.
- **First request is fast.** On `initialized` the server builds the DocType schema and the roles index in a
  background thread (the schema is ~1.5s on a warm disk and measured ~11s on a cold one; done lazily it
  made the first completion arrive after VS Code had given up). The roles index is built only when a role
  list is actually completed.
- **Typing inside a string.** VS Code switches string quick-suggestions off for Python, and trigger
  characters only fire on `"` `,` `[`... so typing `emp` inside an existing `"..."` never opened the list.
  `extension.js` opens it on the first letter of a word typed inside a string in a file that contains a
  config; later letters just filter. Ctrl+Space always works.

Client changes need the extension reinstalled and the window reloaded: `bench lint-vscode-install`, then
"Developer: Reload Window". The client glue is covered by `node editors/vscode/test_client.js` (against a
faked `vscode` API); everything server-side by `lsp/smoke_test.py` over real JSON-RPC.

### Quick fixes (`fixes.py`)

`textDocument/codeAction` re-analyses the buffer with the same walker the rules use, takes the findings
that touch the cursor/selection, and turns each finding's `meta` (`fix_kind` + the AST nodes involved) into
one text edit. Kinds: `replace_string`, `delete_pair`, `delete_elt`, `literal`, `wrap_list`, `insert_key`,
`append_list`, `move_key_up`, `factory_message`. The edits are *minimal and style-preserving*: quote style kept,
a pair deleted together with its comma (and its whole line when alone on it), appends match the literal's own
layout (one line vs one per line, trailing comma or not, a trailing `# comment` stays on its own line).
The older `FRP-CFG001`-`003` get their did-you-mean through `Diagnostic.data` (`{"fix": suggestion}`).
`selftest_fixes` applies **every** fix it can generate, one at a time, to the rule fixtures and all real configs
in the bench, and requires: still valid Python, the finding is gone, no new finding appears (except "add a
missing key", which knowingly leaves an empty value). That test is what found two real defects while this was
built (stray whitespace after one-line deletes; a fuzzy "did you mean" that would have created a duplicate key).

### Quick fixes for the code rules (`code_fixes.py`)

Everything that isn't a `FRP-CFG*` rule. `codeAction` takes the frappe-lint diagnostics the client sends with the
request, converts their LSP range back to the `ast` position (`byte_col`: LSP columns are UTF-16 code units, `ast`
columns are UTF-8 bytes, and the two differ on any line with non-ASCII text before the node -- which also meant the
squiggles themselves were off on such lines until `_to_lsp_diagnostics` started converting), re-parses the *current*
buffer, finds the node again (`_locate`, per rule: `_ANCHORS`) and runs that rule's builder. Nothing is remembered from
when the diagnostic was published, so a fix can't apply to text that has since moved.

A builder returns `FixSpec`s: ready edits, or a `prompt` + `build(answer)` for a fix that needs one answer. A prompt
fix reaches the editor as a `CodeAction` carrying a command (`frappeLint.applyFix`, in the extension) instead of an
edit: the extension asks the server what to ask (`frappe-lint.fixPrompt`), shows an input box / multi-select,
sends the answer (`frappe-lint.fixEdit`; the server validates it and builds the edit, and a refusal re-opens the box
with the reason), and applies the result as one `WorkspaceEdit`. A client older than 0.6.0 (it reports its version in
`initializationOptions`) is offered only the fixes without a prompt. Every finding also gets "Suppress with a reason…".

Offered only when safe, and each exclusion is a test: no suppression comment when the line starts inside a multi-line
string or follows a `\`; commit moves only when the commit is directly in the loop body; a DocType "did you mean" only when
the suggestion has every field the call uses; `except: pass` is fixed *and* logged in one step because the plain
`except Exception: pass` would just become FRP-ERR003.

`selftest_code_fixes` has three layers: exact before/after text for the shapes people write (quote style, trailing
commas, trailing comments, a docstring/`__future__` header, non-ASCII before the node), every fix applied to every rule
fixture, and a sample of every fix kind applied to real code in the bench -- each result must parse, lose its finding
and gain none. It found four defects in the new fixes while being written (a trailing comment glued to the new
comma, a fix that traded one finding for another, a multi-`*` field list only half-fixed, a wrong-DocType
suggestion), plus two older ones: the same trailing-comment bug in `fixes.append_items`, and the UTF-16 squiggle
offset above.

### Scaffold (`scaffold.py`)

"New config from DocType…": the server computes defaults from what the DocType declares (list-view fields,
title field, its own `search_fields` / `sort_field` / `sort_order`, standard filters, Table fields for POST,
read-only / hidden fields excluded from POST), renders the entry, and inserts it into an empty container, an
existing one (blank line between entries) or a new container at the end of the file. `roles` is a narrow
placeholder with a TODO. `selftest_scaffold` scaffolds **every DocType in the bench, GET and POST** (2,455
combinations), and requires zero findings from the rules; on a bench with a site it also requires the engine's own
validator to accept a sample. `SchemaIndex` therefore also keeps `in_list_view`, `in_standard_filter`,
`read_only`, `hidden` per field and `title_field` / `search_fields` / `sort_*` per DocType (old caches still load).

### Changing the contract
1. Edit `core/core/api_engine/config_schema.json` (and the engine code it describes).
2. `bench lint-contract-sync` copies it into doppio's vendored snapshot. Commit both.
3. `bench lint-selftest` fails if they drift (`selftest_contract`), and fails if a config the engine's
   own validator rejects is not flagged with an error by the linter (`selftest_config_parity`, runs
   only where a bench + site exist).

### What it can't see
- **Roles** are database rows. Suggestions come from roles other configs use plus stock roles; there is
  no "unknown role" check.
- **Custom Fields** are read from `fixtures/custom_field.json`. Ones created on a live site and never
  exported are invisible (same limit the older schema rules had, now narrower).
- Values that are variables, calls or `**spread` are never judged. A syntax error elsewhere in the
  file (outside the config) stops completion for that buffer.
- `ast` columns are UTF-8 bytes; completion converts them, but a diagnostic range on a line with
  non-ASCII text before the token is only as exact as the existing rules' ranges.

## Adding a rule tomorrow

Mechanical (forbidden/required call shape)? Drop a YAML file in
`rules.d/`. Needs the schema, cross-file state, or dataflow? Add a
`@rule(...)`-decorated class in `rules/`. Either way, add a fixture pair
and run `bench lint-selftest` before shipping above `info`.
