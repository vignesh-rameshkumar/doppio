# frappe-lint: Developer Guide

frappe-lint reads your app's Python (it never runs it, and never touches a
site's database) and reports problems that only otherwise show up at runtime:
a DocType name with a typo, an N+1 query, SQL built from user input, an
endpoint open to guests. It checks names against every installed app's
DocType definitions, which is what a generic linter like Ruff can't do.

It ships inside `doppio`, runs as `bench lint*` commands, and shows
squiggles live in VS Code.

> Maintainer notes (design decisions, performance numbers, CI internals) are
> in [README.md](README.md). This page is for people writing app code.

---

## 1. Setup

**Once per bench**

```bash
bench get-app <doppio-repo-url>
bench install-app doppio --site <site>
bench lint-rules          # sanity check: lists every active rule
```

`install-app` also installs the VS Code extension automatically if `code` is
on your PATH. If VS Code wasn't installed yet, or the step was skipped, run
`bench lint-vscode-install` later. Then reload VS Code
(*Command Palette → Developer: Reload Window*). There is nothing to
configure: the extension finds your bench by looking for `sites/apps.txt`.

**Once per app** (the person adopting it for that app)

```bash
bench lint <app>             # see what it finds today
bench lint-baseline <app>    # freeze today's findings as accepted existing debt
git -C apps/<app> add .frappe_lint_baseline.json   # and frappe_lint.toml, if you created one
```

After that, `bench lint <app>` only fails on **new** errors. The baseline
isn't a place to hide things: see section 5.

**Optional, for CI only:** `bench lint-schema <app>` writes
`.frappe_lint_schema_cache.json`, a snapshot of every DocType in the bench.
CI usually checks out one app, not the whole bench, so it needs this to know
which DocTypes exist. Locally the tool scans the live bench and ignores the
cache. Regenerate it whenever any DocType changes anywhere in the bench.
Ready-made CI and pre-commit templates are in `ci_templates/`.

## 2. Daily use

| Command | What it does |
|---|---|
| `bench lint <app>` | Lint the whole app. Exit code 1 if there is a **new** error. |
| `bench lint <app> --path core/api` | Only that subpath. |
| `bench lint <app> --show-baselined` | Also print findings already in the baseline. |
| `bench lint <app> --no-baseline` | Treat every finding as new. |
| `bench lint <app> --fail-on all` | Fail on every error, including baselined ones. |
| `bench lint <app> --format json` | Machine-readable output. |
| `bench lint <app> --rule PERF` | Show only some rules: a category (`PERF`), a rule (`PERF04`), or several (`PERF/SEC001`). See below. |
| `bench lint-baseline <app>` | Re-freeze the baseline (see the warning in section 5). |
| `bench lint-schema <app>` | Write the CI schema snapshot. |
| `bench lint-rules [PERF or PERF04]` | What each rule flags and how to fix it. Give a category or a rule ID (same selectors as `--rule`) to see only those. |
| `bench lint-selftest` | Run the linter's own tests (rule fixtures + the checks below). |
| `bench lint-vscode-install` | (Re)install the VS Code extension. |
| `bench lint-lsp` | Start the language server on stdio, for other editors. |
| `bench lint-lsp-watch <file>` | Print live diagnostics for one file as you edit it elsewhere. |

A finding looks like this:

```
ERROR apps/core/core/api/projects.py:88  FRP-SCH001  'AGK_Projcts' does not match any installed DocType (did you mean 'AGK_Projects'?)
      ^severity  ^file:line                ^rule ID    ^what is wrong, and a suggested fix when there is one
```

In VS Code, hover the squiggle to see the same message; the rule ID is the
`frappe-lint(FRP-…)` tag. Findings already in the baseline are hidden in the
editor so you only see what's new. Cross-file rules (cache invalidation,
N+1 through a helper) read the last *saved* state of other files, so they
refresh when you save.

### Writing an API Engine config

Inside `GET_CONFIGS = {...}` / `POST_CONFIGS = {...}` the editor now completes as you type: config keys,
DocType names, and the **fields of the doctype you already typed in that entry** (whichever key you
wrote first). Mistakes show up live (`FRP-CFG010`-`CFG023`): unknown or misplaced keys, wrong types, a
missing `roles`, a `link_field` that isn't in `fields`, a Table field in `fields`, and Factory-era
keywords (a warning that names the Engine replacement). "Missing key" findings wait until you save, so
they don't nag while you are mid-sentence. Design notes: README, "Config authoring".

The **Fields panel** (right-hand side bar) lists every field that fits the list your
cursor is in -- tick to add, untick to remove -- and the **`Pick fields… · <DocType>`** code lens above each
list opens it on that list (main, related-parent and child-table lists alike). Inside `alias` only the fields
you already put in `fields` are suggested. If suggestions ever don't appear, run **`frappe-lint: Why no suggestions here?`**
from the command palette; it says why for that exact spot.

**Quick fixes.** Click the lightbulb (or Ctrl+.) on a finding for a one-click fix when the right answer is
mechanical: change a typo'd key or field name to the suggestion, rename or convert a Factory keyword
(`rate_per_minute` → `rate_limit`, `success_message` → `custom_messages`), remove a key the engine ignores,
`1` → `True`, `"10"` → `10`, wrap a lone string in a list, add a missing key, move a misplaced key up, add
the join key to `fields`, drop a Table field or a duplicate. Fixes that need judgement (a resolver written as
call syntax, a `date_field` that isn't a date) get a message and no button.

**Quick fixes for code rules.** The same lightbulb (or Ctrl+.) works on every other finding. Some fixes
change the code at once; some first ask you one question in an input box (the question, a sensible default,
and a refusal with the reason if the answer is unusable, so nothing broken is ever written). One undo reverts a fix.

| Finding | Fix offered | Asks you |
|---|---|---|
| `FRP-API001` no `methods=` | Add `methods=["GET"]` or `["POST"]`, the likelier one first (a function that saves/inserts/deletes is offered POST first). The title says callers must use that verb. | nothing |
| `FRP-SEC002` `allow_guest=True` | Remove it. | nothing |
| `FRP-SEC004` hardcoded secret | Replace the literal with `frappe.conf.get("<name>")` (put the value in `site_config.json` first, and rotate the old one), or drop a literal fallback/default. | nothing |
| `FRP-ERR001` bare `except:` | `except Exception:`. When the body is just `pass`, it also logs, in one step. | the log message, if the body is `pass` |
| `FRP-ERR003` `except X: pass` | Replace `pass` with `frappe.log_error(title="<your message>")` (the traceback is attached automatically) and add `import frappe` if missing. | the Error Log message (max 140 chars) |
| `FRP-OBS001` `print(x)` | `frappe.logger().info(x)` (single-argument prints only). | nothing |
| `FRP-TXN001` commit in a whitelisted function | Delete the `frappe.db.commit()`. | nothing |
| `FRP-TXN002` commit in a loop | Move it to just after the loop (only when it is directly in the loop body). | nothing |
| `FRP-PERF02` no limit | Add `limit_page_length=<n>`. | the number (default 100; 0 = deliberately unlimited) |
| `FRP-PERF05` `fields=["*"]` | Replace `*` with the fields you tick (a list of the DocType's columns), or type names when the DocType isn't known. | which fields |
| `FRP-PERF06` `get_doc(...).field` | `frappe.db.get_value(doctype, name, "field")`. The title warns it returns `None` instead of raising when the record is missing. | nothing |
| `FRP-NET001` no timeout | Add `timeout=<seconds>`. | the number (default 30) |
| `FRP-CACHE001` no TTL | Add `expires_in_sec=<seconds>` (`ex=` for `.set`). | the number (default 3600) |
| `FRP-API002` unannotated parameters | Annotate them: type taken from the default (`=1` → `int`, `="x"` → `str`, `=True` → `bool`, ...), otherwise `Any` (and `from typing import Any` is added). | nothing |
| `FRP-SCH001`-`SCH003` unknown name | Change it to the suggested name. For a DocType typo this is only offered when the suggestion also has every field the call uses. | nothing |
| `FRP-META001` ignore with no reason | Add the reason. | the reason |
| **any rule** | **Suppress `FRP-X` with a reason…**: inserts `# frappe-lint: ignore[FRP-X] <reason>` on the line above, same indentation. | the reason (required) |

A fix is only offered when it is safe: no "suppress" inside a multi-line string, no commit move out of an
`if`, no guess at a `get_doc` variable's fields. Older VS Code extensions (before 0.6.0) get only the fixes that
need no answer; `bench lint-vscode-install` and reload the window to get the rest.

**New config from a DocType.** Above every `GET_CONFIGS = {` / `POST_CONFIGS = {` is a
`New GET config from DocType…` lens (also in the command palette). Pick the DocType, tick the fields
(pre-ticked from the DocType's list view / required fields), name it; a complete entry is inserted in the
file's style with the cursor on `roles`, which is a deliberately narrow `["System Manager"]` placeholder, not a
guess. The name is checked against the file and the whole bench (a duplicate key is silently ignored by the engine).

### Showing only some rules

```bash
bench lint core --rule PERF                  # every performance rule
bench lint core --rule PERF04                # exactly one rule (FRP-PERF04 works too)
bench lint core --rule PERF/SEC001           # several: separate with / or , (or repeat --rule)
bench lint core --rule sec --format json     # case doesn't matter; combines with other flags
```

A selector is a **category** (the letters of an ID: `SEC`, `SCH`, `CFG`, `PERF`,
`TXN`, `CACHE`, `NET`, `ERR`, `API`, `OBS`, `HYG`, `META`) or one **rule**. Numbers are
compared as numbers, so `PERF004`, `PERF04` and `perf4` are the same rule. A
selector that matches nothing is an **error** (with a "did you mean"), not an
empty report, so a typo can't look like a clean run.

Two things to remember: the exit code reflects **only the rules you selected**
(`--rule SEC` can pass while other errors exist), and the baseline still
applies. The summary line counts only the selected rules; a note on stderr
("showing N of M findings") tells you others exist. It combines with `--path`.

## 3. What the severities mean

| Severity | Meaning | Fails CI? | In the editor |
|---|---|---|---|
| **error** | A bug, a security hole, or something that will fail at runtime. Fix before merging. | **Yes**, if it's new (not in the baseline) | Red |
| **warn** | Probably wrong, or risky enough that you should fix it or consciously accept it. | No | Yellow |
| **info** | A smell or a hint. Worth a look; often fine. | No | Blue |

**N+1 queries are errors**, whether the query sits in the loop
(`FRP-PERF01`) or one function call away (`FRP-PERF04`). A loop that issues
one query per item turns a 100-row page into 100 round trips, and the cost
grows with your data. The second rule reports "may query" (a helper with an
early return is flagged on its worst path), so a loop you *know* is tiny can
be suppressed with a reason; see section 5.

## 4. Do and don't

**Do**

- Run `bench lint <app>` before opening a PR. Fix errors; read warnings.
- Fetch in bulk, then look up in a dict:
  ```python
  # N+1: one query per name
  for name in names:
      status = frappe.db.get_value("AGK_Projects", name, "status")

  # one query
  rows = frappe.get_all("AGK_Projects", filters={"name": ["in", names]},
                        fields=["name", "status"], limit_page_length=0)
  status_by_name = {r.name: r.status for r in rows}
  ```
- Ask for the columns you use, not all of them: `fields=["name", "status"]`, not `fields=["*"]` (`FRP-PERF05`).
- Read several fields of one record with one call: `frappe.db.get_value("Project", name, ["status", "owner"], as_dict=True)`, not one call per field (`FRP-PERF07`); and use `get_value` instead of `frappe.get_doc(...)` when you only want a field (`FRP-PERF06`).
- Give every outbound HTTP call a timeout: `requests.get(url, timeout=30)` (`FRP-NET001`).
- Keep credentials out of the source: `frappe.conf.get("fleet_api_key")` (from `site_config.json`) or a Password field (`FRP-SEC004`).
- Annotate the parameters of whitelisted functions (`FRP-API002`): they are the endpoint's public contract.
- Bind SQL values, never interpolate them:
  ```python
  frappe.db.sql("SELECT * FROM tabUser WHERE name = %(name)s", {"name": name})
  ```
  (Binding doesn't help for a table or column name. Don't take those from
  request input at all.)
- When you suppress something, write *why*: `# frappe-lint: ignore[FRP-SEC002] public health probe`, on the line or on the comment line directly above it.
- When a finding looks wrong to you, say so. Either it's a bug in a rule
  (tell a maintainer), or a case the rule can't know about (suppress it).
- Commit `.frappe_lint_baseline.json` and `frappe_lint.toml` with the app.

**Don't**

- Don't re-run `bench lint-baseline` to make a red build green. That
  accepts the *new* problem along with the old ones. Fix it or suppress that
  one line.
- Don't turn a rule `"off"` for a whole app because a few lines are noisy;
  use an inline ignore, or downgrade it.
- Don't build SQL with f-strings, `.format()` or `%` from anything a request
  can influence (`FRP-SEC001`).
- Don't paste an API key, token or password into code, not even "temporarily"
  (`FRP-SEC004`). Once committed it is in git history; rotate it.
- Don't edit `.frappe_lint_schema_cache.json` by hand. Regenerate it.
- Don't add `allow_guest=True` to reach for a quick demo; it's an error for a
  reason.
- Don't commit `*.vsix` or `node_modules`.

## 5. Silencing a finding, in order of preference

1. **Fix it.**
2. **One line is a justified exception** → inline ignore, on the line the
   finding is reported on, **or in the comment lines directly above it**:
   ```python
   @frappe.whitelist(allow_guest=True)  # frappe-lint: ignore[FRP-SEC002] public health probe

   # frappe-lint: ignore[FRP-PERF05] -- the backup must keep every column
   parent_docs = frappe.get_all(doctype, fields=["*"])
   ```
   What counts: the end of the finding's own line, or a block of comment-only
   lines immediately above it (no blank line and no code in between), so a
   reason can wrap onto a second comment line, and two ignores can be stacked
   above a line that triggers two rules. What doesn't: a comment above a blank
   line; a trailing comment on an earlier line of *code* (it belongs to that
   code, not the next statement); and a comment above the *start* of a
   multi-line call when the finding is reported on a later line of it. Put it
   directly above the line the editor squiggles. An ignore silences only the
   rule ID you name; other rules on that line still report. An ignore with no
   reason still works, but raises `FRP-META001` (on the comment's line).
3. **A rule doesn't suit an app or a folder** → `apps/<app>/frappe_lint.toml`:
   ```toml
   [rules]
   FRP-CACHE006 = "info"            # downgrade; keeps it visible
   FRP-PERF04 = "warn"              # e.g. an app full of small, bounded loops

   [rules.FRP-OBS001]
   severity = "off"
   paths = ["/scripts/", "/commands/"]   # only for files matching these
   ```
4. **Existing debt you can't fix today** → the baseline. Baseline entries are
   `RULE:path-relative-to-the-app:line`, so they match on any machine and in
   CI. The line number still counts: if you add or remove code *above* a
   baselined finding, it shifts and reappears as new. Re-run
   `bench lint-baseline <app>` after big edits, and **review the baseline diff
   in the PR**. Lines added to it are debt someone accepted.

## 6. Rule catalog

Every rule has a stable ID, `FRP-<CATEGORY><number>`, and **IDs are never
reused or renumbered**, so a suppression written today still means the same
thing in two years. *Tier A* rules are a YAML file in `rules.d/`; *Tier B* are
a Python class in `rules/` (needed for anything that uses the DocType schema,
other files, or dataflow).

This table is also what `bench lint-rules` prints (all rules, grouped by category);
`bench lint-rules PERF` or `bench lint-rules api002` shows just those. The same text, in the terminal.

### Security

| ID | Severity | Tier | What it flags | Suggested fix |
|---|---|---|---|---|
| `FRP-SEC001` | error | B | `frappe.db.sql()` built with an f-string / `.format()` / `%` from a value that traces back to a whitelisted function's parameter or `frappe.form_dict` / `request.args`. | Pass values as bound parameters: `frappe.db.sql("... WHERE name = %(name)s", {"name": name})`. A table or column name can't be bound, so never take one from request input; check it against an allow-list. |
| `FRP-SEC004` | error | B | A password, token, API key or secret written into the source as a string literal: an assignment, keyword argument, dict key or parameter default whose NAME says it is a credential (`password`, `secret`, `token`, `api_key`, `private_key`...) and whose value looks like one (no spaces, not a URL or placeholder, not a plain lowercase field name, has a digit or symbol); a literal fallback such as `conf.get("k") or "hunter2"` or `os.environ.get("K", "hunter2")`; and, whatever the name, a string shaped like a GitHub/AWS/Slack key, a PEM private key, or `Bearer <token>`. Reported on the literal. Test files (`test_*.py`, `/tests/`) are skipped. | Read it from `site_config.json` (`frappe.conf.get("name")`), a Password field (`get_password`) or the environment, and rotate the one that was committed. |
| `FRP-SEC002` | error | A | `@frappe.whitelist(allow_guest=True)`: the endpoint is reachable without logging in. | Remove `allow_guest=True`. If the endpoint really is public, keep it, add `methods=[...]`, validate every input, and suppress with a reason. |

### Schema (names that must exist)

| ID | Severity | Tier | What it flags | Suggested fix |
|---|---|---|---|---|
| `FRP-SCH001` | error | B | A DocType name literal passed to `get_all` / `get_list` / `get_doc` / `new_doc` / `db.get_value` / `db.exists` / `db.count` that no installed app defines. | Fix the spelling (the message suggests the closest DocType). If it lives in an app that isn't installed in this bench, install that app, or suppress with a reason. |
| `FRP-SCH002` | error | B | A field in `fields=[...]` that isn't on that DocType. (`*` and SQL expressions like `count(name) as total` are skipped.) | Use the field's real name (the message suggests the closest). Check the DocType's JSON if unsure. |
| `FRP-SCH003` | error | B | A field in `filters=` or `order_by=` that isn't on that DocType. | Same as SCH002: correct the field name in the filter or sort. |
| `FRP-SCH006` | error | B | `hooks.py` points at a `module.function` that doesn't exist (checked when the module is inside the app being linted). | Correct the dotted path in `hooks.py`, or define the missing function. |

### Config registry (POST_CONFIGS / GET_CONFIGS / FIELD_CONFIG style dicts)

`FRP-CFG001`-`CFG004` treat any dict literal with both a `"doctype"` and a `"fields"` key as a config entry.
`FRP-CFG010`-`CFG023` are stricter: they only judge entries inside a module-level `GET_CONFIGS = {...}` or
`POST_CONFIGS = {...}` (also `NAME["key"] = {...}` and `NAME.update({...})`), validate them against the API Engine
contract (`core/api_engine/config_schema.json`), and skip the places CFG002/CFG003 already report. A value that is
a variable, a call or a `**spread` is never judged. The same contract drives live completion in the editor
(see README "Config authoring").

| ID | Severity | Tier | What it flags | Suggested fix |
|---|---|---|---|---|
| `FRP-CFG001` | error | B | `"doctype"` names a DocType that isn't installed. | Correct the DocType name, or remove the dead config entry. |
| `FRP-CFG002` | error | B | A `"fields"` entry that isn't on that DocType. | Use the field's real name, or remove it from the list. |
| `FRP-CFG003` | error | B | A `filters.static` key or `filters.optional` entry that isn't on that DocType. | Use the field's real name, or remove the filter. |
| `FRP-CFG004` | error | B | The same string key twice in one dict literal. Python silently keeps the last, so the first is dead. | Delete the dead entry, or rename one of the keys if both were meant to exist. |
| `FRP-CFG010` | warn | B | A key the API Engine doesn't know (a typo, or a leftover). The engine ignores unknown keys silently. | Use the suggested key, or delete it. |
| `FRP-CFG011` | warn | B | A legacy Factory (v1) keyword (`success_message`, `error_message`, `child_table`, `parent_field`, `is_single`, `rate_per_minute`, `fast_mode`, `validations`...). The API Engine ignores it. | Replace it as the message says (e.g. `custom_messages`, `child_tables`, `rate_limit`), or delete it. |
| `FRP-CFG012` | error | B | A config value of the wrong type, e.g. `"flat_payload": 1`, a string where a list is required. The engine rejects the whole config. | Use the right type (`True`/`False`, a list, an int). |
| `FRP-CFG013` | error | B | A value outside what its key allows: `limit` below 1, `sort_order` not ASC/DESC, a custom message over 500 characters, an empty `roles` list (the engine skips the config). | Use a value the key accepts; list at least one role. |
| `FRP-CFG014` | error | B | A required key is missing: `roles`, or `doctype`/`fields` on a config that isn't computed-only (GET) or hook-only (POST). The engine skips the config, so the endpoint doesn't exist. | Add the key, or make the config genuinely computed-only / hook-only. |
| `FRP-CFG015` | warn | B | A real key in the wrong place: a GET-only key in a POST config (or the reverse), or a top-level key nested inside `filters` / a related entry, e.g. `"limit": 1` inside `filters`. The engine ignores it there. | Move it to the level the message names. |
| `FRP-CFG016` | error | B | A `related_parents[].link_field` that isn't in the config's own `fields`. The join key is never selected, so related data silently comes back empty. | Add the link field to `fields` (it will appear in the response). |
| `FRP-CFG017` | error | B | An `alias` map the engine rejects: a key not in `fields`, an alias equal to a real field name, two fields sharing an alias, or an empty alias. | Fix the alias map. |
| `FRP-CFG018` | error | B | A field or doctype that doesn't exist in a location CFG002/CFG003 don't cover: `search_fields`, `sort_by`, `date_field`, `filters.mandatory`/`or_static`, `alias`, `resolvers`, `link_field`/`rel_field`, `return`, `counts`, or a `child_tables` key that isn't a Table field (or whose doctype doesn't match its options). | Use the real name (the message suggests the closest). |
| `FRP-CFG019` | error | B | A `fields` entry with no database column: a layout field (Section Break, Column Break, HTML...) or a Table field. `fields` becomes a SELECT list, so the query fails. | Remove it; use `child_tables` / `related_parents` for a Table field's rows. |
| `FRP-CFG020` | warn | B | A POST config with `filters.static`. Static filters are also lookup conditions: a request that doesn't identify a document updates the first record matching them instead of creating one. | Always send `name`/an optional identifier, set `allow_create: False`, or move fixed values to a resolver. |
| `FRP-CFG021` | warn | B | A POST resolver written as call syntax, e.g. `"frappe.defaults.get_user_default('company')"`. It is not executed; the text itself is written to the field. | Use a dotted function path (`"myapp.utils.default_company"`) or a callable. |
| `FRP-CFG022` | warn | B | `date_field` names a field that isn't a Date/Datetime. `from_date`/`to_date` compare against it as a date. | Point `date_field` at a Date/Datetime field, or `creation`/`modified`. |
| `FRP-CFG023` | info | B | The same name listed twice in one config list (e.g. `search_fields`). Harmless; usually a copy-paste slip. | Delete the duplicate. |

### Performance

| ID | Severity | Tier | What it flags | Suggested fix |
|---|---|---|---|---|
| `FRP-PERF01` | error | B | A DB query written directly in a `for`/`while` body, or in a list/set/dict comprehension or generator expression (N+1). A query in the loop's iterable or `else:`, or in a comprehension's first `for ... in`, runs once and is not flagged; `doc.save()` / `doc.insert()` aren't counted as queries. | Query once before the loop with `filters={"name": ["in", names]}`, build a dict, and look up inside the loop (example in section 4). |
| `FRP-PERF04` | error | B | A loop (or comprehension / generator expression) that calls a project function which runs a DB query, directly or through other project functions (N+1 one call away). Resolves plain-name calls to functions in the same file or imported from the same app; cached helpers count as not querying. | Bulk-fetch before the loop and pass the data into the helper, or give the helper a version that takes the whole list. If the loop is genuinely tiny or bounded, suppress with a reason saying why. |
| `FRP-PERF02` | info | B | `get_all` / `get_list` with no `limit_page_length` / `limit`. Fine on a small table today; loads the whole table as it grows. | Add `limit_page_length=<n>`, or paginate. `limit_page_length=0` is fine when your filter already bounds the result. |
| `FRP-PERF05` | warn | B | `get_all` / `get_list` / `db.get_all` / `db.get_list` with `fields=["*"]` (also the string `fields="*"`, a tuple, or a table-qualified `tabX.*` or `p.*`), which selects every column of the DocType. One finding per call, on the `*` itself. `count(*)`-style aggregates are not select-all and are never flagged. Only the `fields=` keyword is checked: a variable, a positional argument, `db.get_value(dt, name, "*")` and config-registry `fields` lists are not. | List only the fields you use: `fields=["name", "status"]`. If every column really is needed (a backup or export command, say), suppress with a reason (on the line with the `*`, or directly above it, even in a multi-line call), or turn the rule off for that folder with `paths` in `frappe_lint.toml`. |

| `FRP-PERF06` | warn | B | `frappe.get_doc(doctype, name)` used only to read one field: `frappe.get_doc("Project", p).status`, or `doc = frappe.get_doc(...)` whose only other use is a single `doc.status`. `get_doc` loads the whole row and every child table; `get_value` is one narrow query. Not flagged: child-table or controller attributes, a variable that is passed on / called / assigned to / returned, `get_cached_doc`, `get_doc({...})`, and a `get_doc` inside a `try` that catches `DoesNotExistError`. | `frappe.db.get_value("Project", p, "status")`. It returns `None` for a missing record instead of raising, so check for that if you relied on the error. |
| `FRP-PERF07` | warn | B | The same record read with `frappe.db.get_value` more than once in one function (same first two arguments, by text), e.g. `status` then `owner` of the same project: one query per field. Reported on the 2nd and later reads. Not flagged when a name in the key is reassigned between the reads, something writes in between (`db.set_value`, `db.sql`, `doc.save()`, commit...), the reads are in different branches of one `if`/`try`, or the first read's branch always returns. | One call for all the fields: `frappe.db.get_value("Project", p, ["status", "owner"], as_dict=True)`. |

### Network

| ID | Severity | Tier | What it flags | Suggested fix |
|---|---|---|---|---|
| `FRP-NET001` | warn | B | `requests.get/post/put/patch/delete/head/options/request(...)`, or the same on a `requests.Session()`, with no `timeout=`. `requests` waits forever by default, so one vendor that stops answering ties up a worker. A call that passes `**kwargs` is not flagged. | Add `timeout=<seconds>`, e.g. `timeout=30`. |

### Transactions

| ID | Severity | Tier | What it flags | Suggested fix |
|---|---|---|---|---|
| `FRP-TXN001` | warn | B | A manual `frappe.db.commit()` inside a `@frappe.whitelist()` function. Frappe commits at the end of a successful request; a mid-handler commit is redundant and can leave a half-done transaction committed. | Delete the `frappe.db.commit()`; Frappe commits when the request succeeds. |
| `FRP-TXN002` | info | B | `frappe.db.commit()` inside a loop. Sometimes a deliberate checkpoint in a long batch job, sometimes a mistake; the linter can't tell, so it only asks. | Move the commit after the loop. If it's a deliberate checkpoint (so a crash keeps earlier work), keep it and suppress with a reason. |

### Cache

| ID | Severity | Tier | What it flags | Suggested fix |
|---|---|---|---|---|
| `FRP-CACHE001` | warn | B | A cache write with no TTL **and** no `delete_value` / `.delete()` anywhere in the app that clears the same key. A missing TTL alone isn't flagged; event-invalidated caches are fine. | Add `expires_in_sec=...` to the write, or delete the key where the underlying data changes (for example a doc event in `hooks.py`). |
| `FRP-CACHE006` | info | B | Four or more cache keys with the same dynamic prefix written in one function. | Store the related values in one hash (or one dict) under a single key with a single TTL, so eviction can't drop half of them. |

### Error handling

| ID | Severity | Tier | What it flags | Suggested fix |
|---|---|---|---|---|
| `FRP-ERR001` | error | A | A bare `except:`; it also catches `SystemExit` and `KeyboardInterrupt`. | Catch the specific exception you expect, or at least `except Exception:`. |
| `FRP-ERR003` | error | A | `except SomeError: pass`; the error vanishes silently. | Log it (`frappe.log_error(...)`), or handle it. If ignoring it is truly correct, suppress with a reason. |

### API

| ID | Severity | Tier | What it flags | Suggested fix |
|---|---|---|---|---|
| `FRP-API001` | warn | A | `@frappe.whitelist()` with no `methods=[...]`, so it accepts GET and POST alike. | Add `methods=["GET"]` for reads or `methods=["POST"]` for anything that changes data. |
| `FRP-API002` | info | B | A `@frappe.whitelist()` function with parameters that have no type annotation (positional, keyword-or-positional and keyword-only, with or without a default; a leading `self`/`cls` is skipped). One finding per function, naming every unannotated parameter. `*args` / `**kwargs` aren't counted, and a function with no parameters isn't flagged. | Annotate each parameter, e.g. `def get_projects(status: str, limit: int = 20)`. `Any` satisfies the rule if you really can't be more specific. |

### Hygiene and readability

| ID | Severity | Tier | What it flags | Suggested fix |
|---|---|---|---|---|
| `FRP-OBS001` | warn | A | `print()` in application code. Allowed under `/commands/` and in `test_*` files. | Use `frappe.logger().info(...)` so it reaches the log files instead of stdout. |
| `FRP-HYG002` | info | B | A function whose `if` blocks nest 4 or more levels deep. `elif` / `else` chains don't count; only an `if` inside another `if`'s true branch does. | Use early returns / guard clauses, a lookup table, or pull the inner block into its own function. |

### Meta (raised by the engine itself)

| ID | Severity | Tier | What it flags | Suggested fix |
|---|---|---|---|---|
| `FRP-META001` | warn | engine | An inline `ignore[...]` with no reason after it. | Add the reason: `# frappe-lint: ignore[FRP-XXX000] <why this is fine>`. |

### Reserved IDs (designed but not built, or deliberately dropped; do not reuse)

- Planned: `FRP-SCH004` (attribute access on a `get_doc()` result checked against its DocType), `FRP-SCH005` (a Link field's value checked against its target DocType), `FRP-SEC003` (whitelisted function with no permission check), `FRP-SEC005` (`get_all` where `get_list` would respect permissions), `FRP-CACHE002` (very long TTL with no invalidation), `FRP-CACHE003` (cache key with no namespace prefix).
- Skipped on purpose: `FRP-PERF03` (the first, broader take on "`get_doc` where `db.get_value` would do": too heuristic; a narrower rule that only fires on the clear cases shipped under Performance instead), `FRP-ERR002` (`except Exception:` with no logging: far too noisy), `FRP-CFG005` (checks one app's own config validator: doesn't generalize).
- Not possible here: `FRP-CFG006` (a `roles` entry naming a Role that doesn't exist: Roles are database rows, and this tool never touches a database).

## 7. What it can't see

- Only string **literals**. `frappe.get_all(doctype_var)` and a DocType name
  built at runtime are skipped, not guessed.
- Fields added by **Custom Field** fixtures or Property Setters aren't in the
  schema (it reads each DocType's own JSON). If a field you know exists is
  reported as unknown for that reason, suppress it with a reason.
- N+1 through `self.method()` or `obj.method()` is not detected. Only
  plain-name function calls resolve. (Comprehensions and generator
  expressions are checked like loops.)
- `FRP-PERF07` compares the first two arguments of `get_value` by their text,
  so `p` and `row.project` are different records to it even if they are the same
  value at runtime, and a duplicate hidden behind a helper isn't seen.
- `FRP-SEC004` goes by names and shapes: a secret in a variable called `x`,
  or built at runtime, is invisible to it.
- Data-flow rules (`FRP-SEC001`) follow a value within one function. They
  won't connect a parameter passed into a helper that interpolates it.
- It reads files from disk. In the editor, other files count as of their
  last save.

## 8. Adding a rule

1. Pick a category and the next unused number. Check the reserved list above;
   never reuse an ID.
2. Write it: a YAML file in `rules.d/` for a simple call-shape check, or a
   class decorated `@rule(id=..., severity=...)` in `rules/` (import the
   module in `rules/__init__.py`).
3. Add `fixtures/<ID>/bad.py` and `good.py` (or `bad/` and `good/` folders for
   multi-file cases). **`good` must contain the lookalike that must *not*
   fire.** That file is what keeps a rule's false-alarm rate honest.
4. Run it on a real app and read the hits. Several rules here were
   downgraded or fixed after exactly this step.
5. Start at `info`. Promote once the real hits have been reviewed.
6. Add its row to the catalog in section 6, under its category, **including a
   suggested fix**. `bench lint-selftest` fails if the catalog and the registry
   disagree on a rule's ID, severity or tier, or if a row has no fix, so a rule
   can't ship undocumented. `bench lint-rules` will then print it automatically.
7. If the right fix is mechanical (or you can ask for the one missing piece),
   add a builder to `code_fixes.py` and a golden before/after case to
   `selftest_code_fixes.py`. That test applies every fix to the rule's bad
   fixture and to a sample of real bench code, and fails if the result doesn't
   parse, still has the finding, or has a new one.
