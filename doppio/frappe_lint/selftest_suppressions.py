"""
Regression test for where an inline `# frappe-lint: ignore[...]` may sit.

The bug this guards against: the ignore only worked at the END of the
finding's own line. A developer who wrote it on the comment line above --
the placement most other linters use -- still got the warning, and the
only hint was a sentence in a guide. Comments on the line(s) directly
above now count too.

Half of this test is the cases that must NOT suppress, because the
dangerous failure for a suppression feature is silencing too much: a
trailing comment on an earlier line of code carrying down onto the next
statement, a comment separated from the code by a blank line or by other
code, or an ignore for one rule hiding a different rule.

Every case runs the real rules on real source via run_check, then compares
the remaining findings. Expected results name the *text of the line* a
finding must land on, not a line number, so the cases stay readable.

Run via `bench lint-selftest`, or: python3 -m doppio.frappe_lint.selftest_suppressions
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

from doppio.frappe_lint.cli import run_check
from doppio.frappe_lint.config import LintConfig

_RULES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules.d")
_WATCHED = {"FRP-PERF05", "FRP-SEC002", "FRP-API001", "FRP-META001"}

STAR = 'parent_docs = frappe.get_all(doctype, fields=["*"])'
PERF05 = "FRP-PERF05"
ON_STAR = 'fields=["*"]'
DECORATOR = "@frappe.whitelist(allow_guest=True)"

# (label, source body, expected remaining findings as {(rule, text of the line it lands on)})
CASES: list[tuple[str, str, set[tuple[str, str]]]] = [
    ("control: no ignore -> reported",
     f"def f(doctype):\n    {STAR}\n",
     {(PERF05, ON_STAR)}),

    ("ignore at the end of the same line",
     f"def f(doctype):\n    {STAR}  # frappe-lint: ignore[FRP-PERF05] backup needs every column\n",
     set()),

    ("ignore on the line above  [the reported case, incl. the leading '--']",
     "def f(doctype):\n"
     "    # Normal (non-single) Doctype\n"
     "    # frappe-lint: ignore[FRP-PERF05] -- Backup must preserve every column.\n"
     f"    {STAR}\n",
     set()),

    ("reason wraps onto a second comment line (ignore is the first of the block)",
     "def f(doctype):\n"
     "    # frappe-lint: ignore[FRP-PERF05] backup needs every column\n"
     "    # (see the restore command for why)\n"
     f"    {STAR}\n",
     set()),

    ("explanation first, ignore directly above the code",
     "def f(doctype):\n"
     "    # Backups copy whole rows.\n"
     "    # frappe-lint: ignore[FRP-PERF05] backup needs every column\n"
     f"    {STAR}\n",
     set()),

    ("two ignores stacked above a line that triggers two rules -> both silenced",
     "import frappe\n\n"
     "# frappe-lint: ignore[FRP-SEC002] public health probe\n"
     "# frappe-lint: ignore[FRP-API001] legacy client sends either verb\n"
     f"{DECORATOR}\n"
     "def probe():\n    return 1\n",
     set()),

    ("stacked, but only one rule ignored -> the other still reports",
     "import frappe\n\n"
     "# frappe-lint: ignore[FRP-SEC002] public health probe\n"
     f"{DECORATOR}\n"
     "def probe():\n    return 1\n",
     {("FRP-API001", DECORATOR)}),

    ("ignore above the finding inside a multi-line call (the star's own line)",
     "def f(doctype):\n"
     "    return frappe.get_all(\n"
     "        doctype,\n"
     "        # frappe-lint: ignore[FRP-PERF05] backup needs every column\n"
     '        fields=["*"],\n'
     "    )\n",
     set()),

    # ---- must NOT suppress -------------------------------------------------
    ("a blank line between the comment and the code -> not adjacent, reported",
     "def f(doctype):\n"
     "    # frappe-lint: ignore[FRP-PERF05] backup needs every column\n"
     "\n"
     f"    {STAR}\n",
     {(PERF05, ON_STAR)}),

    ("trailing ignore on the previous line of CODE must not carry down",
     "def f(doctype):\n"
     "    x = 1  # frappe-lint: ignore[FRP-PERF05] this belongs to `x = 1`, not the next line\n"
     f"    {STAR}\n",
     {(PERF05, ON_STAR)}),

    ("code between the comment and the finding -> reported",
     "def f(doctype):\n"
     "    # frappe-lint: ignore[FRP-PERF05] backup needs every column\n"
     "    x = 1\n"
     f"    {STAR}\n",
     {(PERF05, ON_STAR)}),

    ("an ignore for a DIFFERENT rule never hides this one",
     "def f(doctype):\n"
     "    # frappe-lint: ignore[FRP-PERF02] unrelated rule\n"
     f"    {STAR}\n",
     {(PERF05, ON_STAR)}),

    ("comment above the START of a multi-line call, finding on a later line -> reported",
     "def f(doctype):\n"
     "    # frappe-lint: ignore[FRP-PERF05] sits above the call, not the star's line\n"
     "    return frappe.get_all(\n"
     "        doctype,\n"
     '        fields=["*"],\n'
     "    )\n",
     {(PERF05, ON_STAR)}),

    ("finding on the very first line of the file: nothing above it, no crash",
     f"{STAR}\n",
     {(PERF05, ON_STAR)}),

    # ---- the reason is still mandatory, wherever the comment sits ----------
    ("ignore above with no reason: finding dropped, META001 lands on the COMMENT's line",
     "def f(doctype):\n"
     "    # frappe-lint: ignore[FRP-PERF05]\n"
     f"    {STAR}\n",
     {("FRP-META001", "ignore[FRP-PERF05]")}),

    ("ignore on the same line with no reason: META001 on that line",
     f"def f(doctype):\n    {STAR}  # frappe-lint: ignore[FRP-PERF05]\n",
     {("FRP-META001", "ignore[FRP-PERF05]")}),
]


def _scan(path: str, cache: str) -> set[tuple[str, int]]:
    diags = run_check([path], None, LintConfig.load(None), _RULES_DIR, cache)
    return {(d.rule_id, d.line) for d in diags if d.rule_id in _WATCHED}


def main() -> int:
    failures: list[str] = []
    workdir = tempfile.mkdtemp(prefix="frappe_lint_suppress_")
    try:
        cache = os.path.join(workdir, "schema.json")
        with open(cache, "w") as fh:
            json.dump({}, fh)
        path = os.path.join(workdir, "m.py")

        for label, body, expected in CASES:
            src = body if body.startswith("import frappe") else "import frappe\n\n" + body
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(src)
            lines = src.splitlines()

            want: set[tuple[str, int]] = set()
            for rule_id, needle in expected:
                hits = [i for i, text in enumerate(lines, 1) if needle in text]
                if len(hits) != 1:      # keep the test's own expectations unambiguous
                    failures.append(f"[test bug] {label}: {needle!r} matches {len(hits)} lines, need exactly 1")
                    break
                want.add((rule_id, hits[0]))
            else:
                got = _scan(path, cache)
                if got != want:
                    show = lambda s: sorted((r.replace("FRP-", ""), lines[n - 1].strip()[:44]) for r, n in s)  # noqa: E731
                    failures.append(f"{label}\n      expected {show(want)}\n      got      {show(got)}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    if failures:
        print(f"inline suppression placement: FAIL ({len(failures)} of {len(CASES)} cases)")
        for f in failures:
            print("  -", f)
        return 1
    print(f"[ok] inline suppression placement: {len(CASES)} cases -- same line, comment block above, "
          f"stacked ignores and wrapped reasons suppress; blank lines, earlier code, other rules and a "
          f"comment above a multi-line call's first line do not")
    return 0


if __name__ == "__main__":
    sys.exit(main())
