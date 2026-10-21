"""
Regression test for the quick fixes of the code rules (code_fixes.py).

Three layers, each catching what the one before can't:

  1. Golden cases      exact before -> after text for the shapes people really write: one-liners,
                       one-argument-per-line calls with trailing commas, decorators, files with a
                       docstring or `from __future__` imports, non-ASCII text in front of the code.
                       This is what pins the "minimal, keeps your style" promise.
  2. Fixture sweep     every fix offered for every finding in every rule's bad fixture is applied;
                       the result must still parse, the finding must be gone, and nothing else may
                       get worse (no rule's count may go up).
  3. Real-code sweep   the same property on real files from the bench's apps (a sample per fix, so it
                       stays quick) -- the fixtures are what we imagined; this is what is there.

Also checks the prompt side: a bad answer is refused with a message instead of producing a broken
edit, and the UTF-16 conversions the editor protocol needs round-trip.

Run via `bench lint-selftest`, or: python3 -m doppio.frappe_lint.selftest_code_fixes
"""
from __future__ import annotations

import ast
import collections
import os
import random
import shutil
import sys
import tempfile

from doppio.frappe_lint import code_fixes as CF
from doppio.frappe_lint.engine import ProjectIndex, RuleContext, registered_rules
from doppio.frappe_lint.schema import SchemaIndex
from doppio.frappe_lint.suppressions import apply_suppressions
from doppio.frappe_lint.yaml_engine import load_yaml_rules, run_yaml_rules
import doppio.frappe_lint.rules  # noqa: F401  (registers every Tier-B rule)

_HERE = os.path.dirname(os.path.abspath(__file__))
_RULES_DIR = os.path.join(_HERE, "rules.d")
_FIXTURES = os.path.join(_HERE, "fixtures")

# What to type into each prompt, keyed by rule (fix_id "suppress" / "add_reason" are handled apart).
CANNED_ANSWERS = {
    "FRP-PERF02": "50", "FRP-NET001": "30", "FRP-CACHE001": "3600",
    "FRP-ERR003": "Ignored error in the sweep", "FRP-ERR001": "Ignored error in the sweep",
    "FRP-PERF05": "name",
}
SUPPRESS_REASON = "kept on purpose, see the sweep"


def lint_text(source: str, schema, workdir: str, name: str = "m.py", project=None):
    """All findings (Tier B + Tier A, suppressions applied) for `source`, as the CLI would report them.
    Each call gets its own little project, so the ProjectIndex only ever sees this one file -- unless the
    caller passes one in (the real-code sweep builds it once per file and reuses it for the "after" lint,
    because building it is the slow part)."""
    pkg = tempfile.mkdtemp(prefix="p", dir=workdir)
    try:
        path = os.path.join(pkg, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(source)
        tree = ast.parse(source)
        project = project or ProjectIndex.build(pkg)
        out = []
        for cls in registered_rules():
            if cls.rule_id.startswith("FRP-CFG"):
                continue
            out.extend(cls(RuleContext(path, source, tree, schema, project)).run())
        out.extend(run_yaml_rules(load_yaml_rules(_RULES_DIR), path, tree))
        return apply_suppressions(out, {path: source.splitlines()})
    finally:
        shutil.rmtree(pkg, ignore_errors=True)


def _end(d):
    return (d.end_line, d.end_col) if d.end_line is not None and d.end_col is not None else None


def specs_for(source, d, schema, allow_input=True):
    return CF.fixes_for_finding(source, d.rule_id, d.line, d.col, _end(d), fix=d.fix, detail=d.detail,
                                schema=schema, allow_input=allow_input)


def apply_spec(source, d, spec, schema):
    """The text after applying `spec` to finding `d`, answering any prompt with the canned reply."""
    if spec.edits is not None:
        return CF.apply_edits(source, spec.edits)
    if spec.fix_id in ("suppress", "add_reason"):
        answer = SUPPRESS_REASON
    elif spec.prompt.get("kind") == "pick":
        options = spec.prompt.get("options") or []
        answer = [options[0]["label"]] if options else "name"
    else:
        answer = CANNED_ANSWERS[d.rule_id]
    return CF.apply_edits(source, spec.build(answer))


# ------------------------------------------------------------------ 1. golden cases
# (label, rule, fix_id, answer, before, after).  `before` must produce exactly one finding of `rule`.
H = "import frappe\n\n\n"
GOLDEN = [
    ("API001 no arguments -> POST",
     "FRP-API001", "add_post", None,
     H + "@frappe.whitelist()\ndef f():\n    return 1\n",
     H + '@frappe.whitelist(methods=["POST"])\ndef f():\n    return 1\n'),
    ("API001 keeps the existing arguments",
     "FRP-API001", "add_get", None,
     H + "@frappe.whitelist(allow_guest=False)\ndef f():\n    return 1\n",
     H + '@frappe.whitelist(allow_guest=False, methods=["GET"])\ndef f():\n    return 1\n'),
    ("API001 multi-line decorator keeps one-per-line and the trailing comma",
     "FRP-API001", "add_get", None,
     H + "@frappe.whitelist(\n    allow_guest=False,\n)\ndef f():\n    return 1\n",
     H + '@frappe.whitelist(\n    allow_guest=False,\n    methods=["GET"],\n)\ndef f():\n    return 1\n'),
    ("API001 offers the verb the body suggests first",
     "FRP-API001", "@first:add_post", None,
     H + "@frappe.whitelist()\ndef f(doc):\n    doc.save()\n",
     H + '@frappe.whitelist(methods=["POST"])\ndef f(doc):\n    doc.save()\n'),
    ("SEC002 sole argument",
     "FRP-SEC002", "remove_allow_guest", None,
     H + '@frappe.whitelist(allow_guest=True, methods=["GET"])\ndef f():\n    return 1\n',
     H + '@frappe.whitelist(methods=["GET"])\ndef f():\n    return 1\n'),
    ("SEC002 allow_guest is the last argument",
     "FRP-SEC002", "remove_allow_guest", None,
     H + '@frappe.whitelist(methods=["GET"], allow_guest=True)\ndef f():\n    return 1\n',
     H + '@frappe.whitelist(methods=["GET"])\ndef f():\n    return 1\n'),
    ("ERR001 bare except",
     "FRP-ERR001", "except_exception", None,
     H + "def f():\n    try:\n        g()\n    except:\n        raise\n",
     H + "def f():\n    try:\n        g()\n    except Exception:\n        raise\n"),
    ("ERR001 `except: pass` is fixed and logged in one step (else it just becomes ERR003)",
     "FRP-ERR001", "except_and_log", "g failed",
     H + "def f():\n    try:\n        g()\n    except:\n        pass\n",
     H + 'def f():\n    try:\n        g()\n    except Exception:\n        frappe.log_error(title="g failed")\n'),
    ("PERF05 several select-all entries all go",
     "FRP-PERF05", "pick_fields", "name",
     H + 'def f():\n    return frappe.get_all("ToDo", fields=["*", "tabToDo.*"], limit_page_length=5)\n',
     H + 'def f():\n    return frappe.get_all("ToDo", fields=["name"], limit_page_length=5)\n'),
    ("ERR003 pass -> log_error, message quoted safely",
     "FRP-ERR003", "log_error", 'tricky "quotes" and \\ slash',
     H + "def f():\n    try:\n        g()\n    except ValueError:\n        pass\n",
     H + 'def f():\n    try:\n        g()\n    except ValueError:\n        frappe.log_error(title="tricky \\"quotes\\" and \\\\ slash")\n'),
    ("ERR003 one-liner except stays one line",
     "FRP-ERR003", "log_error", "ignored",
     H + "def f():\n    try:\n        g()\n    except ValueError: pass\n",
     H + 'def f():\n    try:\n        g()\n    except ValueError: frappe.log_error(title="ignored")\n'),
    ("ERR003 adds `import frappe` after the docstring and imports when the file lacks it",
     "FRP-ERR003", "log_error", "ignored",
     '"""Doc."""\nfrom __future__ import annotations\n\nimport os\n\n\ndef f():\n    try:\n        os.stat(".")\n    except OSError:\n        pass\n',
     '"""Doc."""\nfrom __future__ import annotations\n\nimport os\nimport frappe\n\n\ndef f():\n    try:\n        os.stat(".")\n    except OSError:\n        frappe.log_error(title="ignored")\n'),
    ("OBS001 print -> logger",
     "FRP-OBS001", "use_logger", None,
     H + "def f(x):\n    print(x)\n",
     H + "def f(x):\n    frappe.logger().info(x)\n"),
    ("TXN001 delete the commit",
     "FRP-TXN001", "remove_commit", None,
     H + '@frappe.whitelist(methods=["POST"])\ndef f():\n    a = 1\n    frappe.db.commit()\n    return a\n',
     H + '@frappe.whitelist(methods=["POST"])\ndef f():\n    a = 1\n    return a\n'),
    ("TXN001 only statement in the block -> pass",
     "FRP-TXN001", "remove_commit", None,
     H + '@frappe.whitelist(methods=["POST"])\ndef f(x):\n    if x:\n        frappe.db.commit()\n    return 1\n',
     H + '@frappe.whitelist(methods=["POST"])\ndef f(x):\n    if x:\n        pass\n    return 1\n'),
    ("TXN002 commit moves to after the loop",
     "FRP-TXN002", "move_commit_after_loop", None,
     H + "def f(rows):\n    for r in rows:\n        process(r)\n        frappe.db.commit()\n    return 1\n",
     H + "def f(rows):\n    for r in rows:\n        process(r)\n    frappe.db.commit()\n    return 1\n"),
    ("PERF02 limit appended",
     "FRP-PERF02", "add_limit", "25",
     H + 'def f():\n    return frappe.get_all("ToDo", fields=["name"])\n',
     H + 'def f():\n    return frappe.get_all("ToDo", fields=["name"], limit_page_length=25)\n'),
    ("PERF02 multi-line call, trailing comma",
     "FRP-PERF02", "add_limit", "25",
     H + 'def f():\n    return frappe.get_all(\n        "ToDo",\n        fields=["name"],\n    )\n',
     H + 'def f():\n    return frappe.get_all(\n        "ToDo",\n        fields=["name"],\n        limit_page_length=25,\n    )\n'),
    ("PERF02 trailing comment on the last argument is kept",
     "FRP-PERF02", "add_limit", "25",
     H + 'def f():\n    return frappe.get_all(\n        "ToDo",\n        fields=["name"]  # only these\n    )\n',
     H + 'def f():\n    return frappe.get_all(\n        "ToDo",\n        fields=["name"],  # only these\n        limit_page_length=25\n    )\n'),
    ("PERF05 star -> chosen fields, quote style kept",
     "FRP-PERF05", "pick_fields", "name, status",
     H + "def f():\n    return frappe.get_all('ToDo', fields=['*'], limit_page_length=5)\n",
     H + "def f():\n    return frappe.get_all('ToDo', fields=['name', 'status'], limit_page_length=5)\n"),
    ("PERF05 fields=\"*\" string becomes a list",
     "FRP-PERF05", "pick_fields", "name",
     H + 'def f():\n    return frappe.get_all("ToDo", fields="*", limit_page_length=5)\n',
     H + 'def f():\n    return frappe.get_all("ToDo", fields=["name"], limit_page_length=5)\n'),
    ("NET001 timeout",
     "FRP-NET001", "add_timeout", "15",
     "import requests\n\n\ndef f(u):\n    return requests.get(u, params={'a': 1})\n",
     "import requests\n\n\ndef f(u):\n    return requests.get(u, params={'a': 1}, timeout=15)\n"),
    ("CACHE001 set_value gets expires_in_sec",
     "FRP-CACHE001", "add_ttl", "600",
     H + 'def f(user, v):\n    frappe.cache().set_value(f"k:{user}", v)\n',
     H + 'def f(user, v):\n    frappe.cache().set_value(f"k:{user}", v, expires_in_sec=600)\n'),
    ("API002 types from defaults, otherwise Any (+ the import)",
     "FRP-API002", "annotate", None,
     H + '@frappe.whitelist(methods=["GET"])\ndef f(a, b=1, c="x", d=None, *, e=True):\n    return a\n',
     "import frappe\nfrom typing import Any\n\n\n" + '@frappe.whitelist(methods=["GET"])\ndef f(a: Any, b: int = 1, c: str = "x", d: Any = None, *, e: bool = True):\n    return a\n'),
    ("API002 no Any needed -> no import added",
     "FRP-API002", "annotate", None,
     H + '@frappe.whitelist(methods=["GET"])\ndef f(b=1, c="x"):\n    return b\n',
     H + '@frappe.whitelist(methods=["GET"])\ndef f(b: int = 1, c: str = "x"):\n    return b\n'),
    ("API002 leaves existing annotations alone",
     "FRP-API002", "annotate", None,
     H + '@frappe.whitelist(methods=["GET"])\ndef f(a: int, b):\n    return a\n',
     "import frappe\nfrom typing import Any\n\n\n" + '@frappe.whitelist(methods=["GET"])\ndef f(a: int, b: Any):\n    return a\n'),
    ("SEC004 assignment -> frappe.conf.get",
     "FRP-SEC004", "use_site_config", None,
     H + 'def f():\n    api_key = "e5cb15721fd22dfe1844b0d75b198d48"\n    return api_key\n',
     H + 'def f():\n    api_key = frappe.conf.get("api_key")\n    return api_key\n'),
    ("SEC004 camelCase name gets a snake_case key",
     "FRP-SEC004", "use_site_config", None,
     H + 'def f():\n    apiKey = "AbCdEf0123456789xyz"\n    return apiKey\n',
     H + 'def f():\n    apiKey = frappe.conf.get("api_key")\n    return apiKey\n'),
    ("SEC004 literal fallback is dropped",
     "FRP-SEC004", "remove_fallback", None,
     H + 'def f():\n    token = frappe.conf.get("fleet_token") or "tok_8f3a91c2d0b7"\n    return token\n',
     H + 'def f():\n    token = frappe.conf.get("fleet_token")\n    return token\n'),
    ("SEC004 environ default is dropped",
     "FRP-SEC004", "remove_default", None,
     "import os\n\n\ndef f():\n    secret_key = os.environ.get('APP_SECRET_KEY', 's3cr3t-value-123')\n    return secret_key\n",
     "import os\n\n\ndef f():\n    secret_key = os.environ.get('APP_SECRET_KEY')\n    return secret_key\n"),
    ("PERF06 get_doc(...).field -> get_value",
     "FRP-PERF06", "use_get_value", None,
     H + 'def f(n):\n    return frappe.get_doc("ToDo", n).status\n',
     H + 'def f(n):\n    return frappe.db.get_value("ToDo", n, "status")\n'),
    ("SCH001 did-you-mean for a DocType",
     "FRP-SCH001", "did_you_mean", None,
     H + 'def f():\n    return frappe.get_all("ToDoo", limit_page_length=1)\n',
     H + 'def f():\n    return frappe.get_all("ToDo", limit_page_length=1)\n'),
    ("SCH002 did-you-mean for a field in fields=[...]",
     "FRP-SCH002", "did_you_mean", None,
     H + 'def f():\n    return frappe.get_all("ToDo", fields=["name", "statuss"], limit_page_length=1)\n',
     H + 'def f():\n    return frappe.get_all("ToDo", fields=["name", "status"], limit_page_length=1)\n'),
    ("SCH003 did-you-mean in order_by keeps the direction",
     "FRP-SCH003", "did_you_mean", None,
     H + 'def f():\n    return frappe.get_all("ToDo", order_by="statuss desc", limit_page_length=1)\n',
     H + 'def f():\n    return frappe.get_all("ToDo", order_by="status desc", limit_page_length=1)\n'),
    ("suppress: comment goes on the line above with the same indentation",
     "FRP-PERF02", "suppress", "small table",
     H + 'def f():\n    return frappe.get_all("ToDo", fields=["name"])\n',
     H + 'def f():\n    # frappe-lint: ignore[FRP-PERF02] small table\n    return frappe.get_all("ToDo", fields=["name"])\n'),
    ("suppress: a decorator line",
     "FRP-SEC002", "suppress", "public health probe",
     H + '@frappe.whitelist(allow_guest=True, methods=["GET"])\ndef f():\n    return 1\n',
     H + '# frappe-lint: ignore[FRP-SEC002] public health probe\n@frappe.whitelist(allow_guest=True, methods=["GET"])\ndef f():\n    return 1\n'),
    ("suppress: a second ignore stacks above the first",
     "FRP-API001", "suppress", "legacy clients send either verb",
     H + '# frappe-lint: ignore[FRP-SEC002] public health probe\n@frappe.whitelist(allow_guest=True)\ndef f():\n    return 1\n',
     H + '# frappe-lint: ignore[FRP-SEC002] public health probe\n# frappe-lint: ignore[FRP-API001] legacy clients send either verb\n@frappe.whitelist(allow_guest=True)\ndef f():\n    return 1\n'),
    ("META001: add the missing reason",
     "FRP-META001", "add_reason", "because",
     H + 'def f():\n    # frappe-lint: ignore[FRP-PERF02]\n    return frappe.get_all("ToDo", fields=["name"])\n',
     H + 'def f():\n    # frappe-lint: ignore[FRP-PERF02] because\n    return frappe.get_all("ToDo", fields=["name"])\n'),
    ("non-ASCII text before the finding on the same line",
     "FRP-PERF02", "add_limit", "5",
     H + 'def f():\n    return ["ñ🚫", frappe.get_all("ToDo")]\n',
     H + 'def f():\n    return ["ñ🚫", frappe.get_all("ToDo", limit_page_length=5)]\n'),
]

# fixes that must NOT be offered, and why
NOT_OFFERED = [
    ("suppress is not offered when the finding's line starts inside a multi-line string",
     "FRP-PERF02", "suppress",
     H + 'X = """abc\ndef""" + str(frappe.get_all("ToDo"))\n'),
    ("TXN002: a commit that is not directly in the loop body can't be moved",
     "FRP-TXN002", "move_commit_after_loop",
     H + "def f(rows):\n    for r in rows:\n        if r:\n            frappe.db.commit()\n"),
    ("SCH001: the closest DocType doesn't fit the fields used -> no guess offered",
     "FRP-SCH001", "did_you_mean",
     H + 'def f():\n    return frappe.get_all("ToDoo", fields=["no_such_column_anywhere"], limit_page_length=1)\n'),
    ("TXN002: a commit in an inner loop would still be inside the outer one",
     "FRP-TXN002", "move_commit_after_loop",
     H + "def f(groups):\n    for g in groups:\n        for r in g:\n            frappe.db.commit()\n"),
    ("PERF06: no rewrite for the variable spelling",
     "FRP-PERF06", "use_get_value",
     H + 'def f(n):\n    doc = frappe.get_doc("ToDo", n)\n    return doc.status\n'),
    ("OBS001: print with several arguments has no mechanical equivalent",
     "FRP-OBS001", "use_logger",
     H + "def f(a, b):\n    print(a, b)\n"),
    ("SEC004: a secret recognised by shape alone has no config name to suggest",
     "FRP-SEC004", "use_site_config",
     H + 'def f():\n    return ["ghp_abcdefghijklmnopqrstuvwxyz0123456789"]\n'),
]

# answers that must be refused (rule, fix_id, bad answer, source)
BAD_ANSWERS = [
    ("FRP-PERF02", "add_limit", "ten", H + 'def f():\n    return frappe.get_all("ToDo", fields=["name"])\n'),
    ("FRP-PERF02", "add_limit", "-5", H + 'def f():\n    return frappe.get_all("ToDo", fields=["name"])\n'),
    ("FRP-NET001", "add_timeout", "0", "import requests\n\n\ndef f(u):\n    return requests.get(u)\n"),
    ("FRP-ERR003", "log_error", "   ", H + "def f():\n    try:\n        g()\n    except ValueError:\n        pass\n"),
    ("FRP-ERR003", "log_error", "x" * 141, H + "def f():\n    try:\n        g()\n    except ValueError:\n        pass\n"),
    ("FRP-PERF05", "pick_fields", "name; drop table", H + "def f():\n    return frappe.get_all('ToDo', fields=['*'], limit_page_length=5)\n"),
    ("FRP-PERF05", "pick_fields", "no_such_field", H + "def f():\n    return frappe.get_all('ToDo', fields=['*'], limit_page_length=5)\n"),
    ("FRP-PERF05", "pick_fields", "", H + "def f():\n    return frappe.get_all('ToDo', fields=['*'], limit_page_length=5)\n"),
    ("FRP-PERF02", "suppress", "", H + 'def f():\n    return frappe.get_all("ToDo", fields=["name"])\n'),
]


def _golden(schema, workdir, failures):
    for label, rule_id, fix_id, answer, before, after in GOLDEN:
        diags = [d for d in lint_text(before, schema, workdir) if d.rule_id == rule_id]
        if len(diags) != 1:
            failures.append(f"[golden] {label}: expected exactly 1 {rule_id} finding in the input, got {len(diags)}")
            continue
        d = diags[0]
        specs = specs_for(before, d, schema)
        if fix_id.startswith("@first:"):
            want = fix_id.split(":", 1)[1]
            if not specs or specs[0].fix_id != want:
                failures.append(f"[golden] {label}: first offered fix should be {want}, got "
                                f"{[s.fix_id for s in specs]}")
                continue
            fix_id = want
        spec = next((s for s in specs if s.fix_id == fix_id), None)
        if spec is None:
            failures.append(f"[golden] {label}: fix '{fix_id}' not offered (got {[s.fix_id for s in specs]})")
            continue
        try:
            got = CF.apply_edits(before, spec.edits if spec.edits is not None else spec.build(answer))
        except CF.FixInputError as exc:
            failures.append(f"[golden] {label}: answer {answer!r} refused: {exc}")
            continue
        if got != after:
            failures.append(f"[golden] {label}\n--- expected\n{after}--- got\n{got}---")
        else:
            try:
                ast.parse(got)
            except SyntaxError as exc:
                failures.append(f"[golden] {label}: result doesn't parse: {exc}")
    return len(GOLDEN)


def _not_offered(schema, workdir, failures):
    for label, rule_id, fix_id, source in NOT_OFFERED:
        diags = [d for d in lint_text(source, schema, workdir) if d.rule_id == rule_id]
        if not diags:
            failures.append(f"[not offered] {label}: the input doesn't produce {rule_id}")
            continue
        for d in diags:
            if any(s.fix_id == fix_id for s in specs_for(source, d, schema)):
                failures.append(f"[not offered] {label}: '{fix_id}' was offered")
    return len(NOT_OFFERED)


def _bad_answers(schema, workdir, failures):
    for rule_id, fix_id, answer, source in BAD_ANSWERS:
        diags = [d for d in lint_text(source, schema, workdir) if d.rule_id == rule_id]
        if not diags:
            failures.append(f"[bad answer] input doesn't produce {rule_id}")
            continue
        d = diags[0]
        try:
            CF.resolve_input_fix(source, rule_id, fix_id, d.line, d.col, _end(d), answer,
                                 fix=d.fix, detail=d.detail, schema=schema)
        except CF.FixInputError:
            continue
        failures.append(f"[bad answer] {rule_id}/{fix_id}: {answer[:30]!r} was accepted")
    return len(BAD_ANSWERS)


def _positions(failures):
    cases = [("plain ascii", "x = foo(1)", 4), ("accent", "é = foo(1)", 4), ("emoji before", "s = '🚫'; foo(1)", 10),
             ("cjk", "名 = foo(1)", 4)]
    for label, text, utf16 in cases:
        b = CF.byte_col(text, utf16)
        if CF.utf16_col(text, b) != utf16:
            failures.append(f"[positions] {label}: utf16 {utf16} -> byte {b} -> utf16 {CF.utf16_col(text, b)}")
    src = "a = '🚫'\nb = foo(1)\n"
    a = src.index("foo")
    edit = CF.to_lsp_edits(src, [(a, a, "X")])[0]
    if edit["start"] != [1, 4]:
        failures.append(f"[positions] edit position {edit['start']} (expected [1, 4])")
    src2 = "s = '🚫'; foo(1)\n"
    edit = CF.to_lsp_edits(src2, [(src2.index("foo"), src2.index("foo"), "X")])[0]
    if edit["start"] != [0, 10]:       # 🚫 is two UTF-16 units but one code point (index 9)
        failures.append(f"[positions] astral char: got {edit['start']} (expected [0, 10])")
    return len(cases) + 2


# ------------------------------------------------------------------ 2/3. the property
def _check_property(label, source, d, spec, schema, workdir, failures, project=None, name="m.py") -> bool:
    try:
        after = apply_spec(source, d, spec, schema)
    except CF.FixInputError as exc:
        failures.append(f"{label}: canned answer refused: {exc}")
        return False
    try:
        ast.parse(after)
    except SyntaxError as exc:
        failures.append(f"{label}: result doesn't parse ({exc.msg} at line {exc.lineno})")
        return False
    before_counts = collections.Counter(x.rule_id for x in lint_text(source, schema, workdir, name, project))
    after_counts = collections.Counter(x.rule_id for x in lint_text(after, schema, workdir, name, project))
    if after_counts[d.rule_id] >= before_counts[d.rule_id]:
        failures.append(f"{label}: {d.rule_id} still reported after the fix "
                        f"({before_counts[d.rule_id]} -> {after_counts[d.rule_id]})")
        return False
    worse = {r: (before_counts[r], n) for r, n in after_counts.items() if n > before_counts[r]}
    if worse:
        failures.append(f"{label}: the fix introduced new findings {worse}")
        return False
    return True


def _bad_fixture_files(rule_dir: str) -> list[str]:
    base = os.path.join(_FIXTURES, rule_dir)
    flat = os.path.join(base, "bad.py")
    if os.path.exists(flat):
        return [flat]
    out = []
    for dp, dn, fn in os.walk(os.path.join(base, "bad")):
        dn[:] = [d for d in dn if d != "__pycache__"]
        out.extend(os.path.join(dp, f) for f in sorted(fn) if f.endswith(".py"))
    return out


def _fixture_sweep(schema, workdir, failures):
    applied = 0
    kinds = set()
    for rule_dir in sorted(os.listdir(_FIXTURES)):
        if not rule_dir.startswith("FRP-") or rule_dir.startswith("FRP-CFG"):
            continue
        for path in _bad_fixture_files(rule_dir):
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            name = os.path.basename(path)
            for d in lint_text(source, schema, workdir, name=name):
                if d.rule_id != rule_dir:
                    continue
                for spec in specs_for(source, d, schema):
                    kinds.add((d.rule_id, spec.fix_id))
                    if _check_property(f"[fixture {rule_dir}/{name}:{d.line}] {spec.fix_id}", source, d, spec,
                                       schema, workdir, failures, name=name):
                        applied += 1
    return applied, kinds


def _real_code_sweep(apps_root, schema, workdir, failures, per_fix: int = 6, max_files: int = 400):
    skip = {"frappe", "erpnext", "hrms", "payments", "doppio", "india_compliance", "frappe_types", "docs"}
    rng = random.Random(7)                      # same sample every run
    pool: dict[tuple, list] = collections.defaultdict(list)
    files = []
    for app in sorted(os.listdir(apps_root)):
        pkg = os.path.join(apps_root, app, app)
        if app in skip or not os.path.isdir(pkg):
            continue
        for dp, dn, fn in os.walk(pkg):
            dn[:] = [d for d in dn if d not in ("node_modules", "__pycache__", ".git", "frappe_lint")]
            files.extend(os.path.join(dp, f) for f in fn if f.endswith(".py"))
    rng.shuffle(files)
    for scanned, path in enumerate(files):
        if scanned > max_files:
            break
        try:
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            ast.parse(source)
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        if len(source) > 40_000:                 # ProjectIndex.build is superlinear; big files add minutes
            continue
        name = os.path.basename(path)
        pkg = tempfile.mkdtemp(prefix="idx", dir=workdir)
        try:
            with open(os.path.join(pkg, name), "w", encoding="utf-8") as fh:
                fh.write(source)
            project = ProjectIndex.build(pkg)
        finally:
            shutil.rmtree(pkg, ignore_errors=True)
        try:
            diags = lint_text(source, schema, workdir, name, project)
        except Exception:
            continue
        for d in diags:
            for spec in specs_for(source, d, schema):
                key = (d.rule_id, spec.fix_id)
                if len(pool[key]) < per_fix:
                    pool[key].append((path, source, d, spec, project))
    applied = 0
    for (rule_id, fix_id), items in sorted(pool.items()):
        for path, source, d, spec, project in items:
            rel = os.path.relpath(path, apps_root)
            if _check_property(f"[real {rel}:{d.line}] {rule_id}/{fix_id}", source, d, spec, schema, workdir,
                               failures, project, os.path.basename(path)):
                applied += 1
    return applied, sorted(pool)


def main(apps_root: str | None, schema: SchemaIndex | None = None) -> int:
    from doppio.frappe_lint.cli import require_apps_root
    apps_root = require_apps_root(apps_root)
    schema = schema or SchemaIndex.build(apps_root)
    failures: list[str] = []
    workdir = tempfile.mkdtemp(prefix="frappe_lint_codefix_")
    try:
        n_golden = _golden(schema, workdir, failures)
        n_not = _not_offered(schema, workdir, failures)
        n_bad = _bad_answers(schema, workdir, failures)
        n_pos = _positions(failures)
        n_fix, fixture_kinds = _fixture_sweep(schema, workdir, failures)
        n_real, kinds = _real_code_sweep(apps_root, schema, workdir, failures)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    if failures:
        print(f"code quick fixes: FAIL ({len(failures)} problem(s))")
        for f in failures:
            print("  -", f)
        return 1
    print(f"[ok] code quick fixes: {n_golden} exact before/after cases, {n_not} not-offered, {n_bad} refused "
          f"answers, {n_pos} position checks; {n_fix} fixes applied to the rule fixtures and {n_real} to real "
          f"bench code ({len(kinds)} kinds; {len(fixture_kinds | set(kinds))} kinds in all) -- each still parses, "
          f"clears its finding, adds none")
    return 0


if __name__ == "__main__":
    from doppio.frappe_lint.cli import get_bench_apps_root
    sys.exit(main(get_bench_apps_root()))
