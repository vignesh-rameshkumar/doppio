"""
Inline suppression: `# frappe-lint: ignore[FRP-XXX] reason text`.

Where the comment may sit, for a finding reported on line N:

  1. at the end of line N itself, or
  2. on comment-only lines in the block directly above line N -- no blank
     line and no code between the comment and N.

    # frappe-lint: ignore[FRP-PERF05] -- the backup must keep every column
    parent_docs = frappe.get_all(doctype, fields=["*"])

A block, not just the one line above, so a reason can wrap onto a second
comment line, and so two ignores can be stacked above a line that triggers
two rules (a decorator that is both allow_guest and method-less, say).

What deliberately does NOT count: a comment above a blank line; a trailing
comment on an earlier line of *code* (it belongs to that code and must not
silently carry down to the next statement); and a comment above a
multi-line statement when the finding is reported on a later line of it
(the finding line is the one the editor squiggles -- put the comment
there). An ignore always names a rule ID and only silences that rule.

The reason is mandatory -- an ignore with no justification is itself a
finding (FRP-META001), because an unexplained suppression is invisible
debt: nobody reviewing the diff later can tell if it's still valid. That
finding is reported on the comment's own line.
"""
from __future__ import annotations

import re

from doppio.frappe_lint.engine import Diagnostic

_PATTERN = re.compile(r"#\s*frappe-lint:\s*ignore\[([A-Z0-9\-]+)\]\s*(.*)")
_COMMENT_ONLY = re.compile(r"^\s*#")


def _find_ignore(rule_id: str, lines: list[str], line_no: int) -> tuple[int, str] | None:
    """(line number of the matching ignore comment, its reason) or None."""
    if not 0 < line_no <= len(lines):
        return None
    candidates = [line_no]                       # the finding's own line
    n = line_no - 1
    while n >= 1 and _COMMENT_ONLY.match(lines[n - 1]):   # the comment-only block directly above
        candidates.append(n)
        n -= 1
    for ln in candidates:
        m = _PATTERN.search(lines[ln - 1])
        if m and m.group(1) == rule_id:
            return ln, m.group(2).strip()
    return None


def apply_suppressions(diagnostics: list[Diagnostic], lines_by_file: dict[str, list[str]]) -> list[Diagnostic]:
    out = []
    for d in diagnostics:
        found = _find_ignore(d.rule_id, lines_by_file.get(d.file, []), d.line)
        if found is None:
            out.append(d)
            continue
        comment_line, reason = found
        if not reason:
            out.append(Diagnostic(
                rule_id="FRP-META001",
                message=f"suppression of {d.rule_id} has no reason -- "
                        f"add '# frappe-lint: ignore[{d.rule_id}] because ...'",
                file=d.file, line=comment_line, severity="warn", origin="meta",
            ))
        # suppressed (with or without a reason) -- the underlying finding is dropped
    return out
