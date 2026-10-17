"""
Reads the rule catalog tables in GUIDE.md (section 6) -- the single place
that says what each rule means and how to fix it.

Used by `bench lint-rules` (to print that text) and by selftest_docs.py (to
check it against the live registry), so the CLI and the check can't disagree
about the table format.

A catalog row is exactly:
  | `FRP-XXX001` | error | B | what it flags | suggested fix |
under a `### <Category>` heading. The category is the heading text before
any parenthesis: "### Schema (names that must exist)" -> "Schema".
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

GUIDE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "GUIDE.md")

_ROW = re.compile(
    r"^\| `(FRP-[A-Z]+[0-9]+)` \| (error|warn|info) \| (A|B|engine) \| (.+?) \| (.+?) \|\s*$"
)


@dataclass
class CatalogRow:
    rule_id: str
    severity: str
    tier: str
    flags: str       # what it flags
    fix: str         # suggested fix
    category: str


def parse_catalog(text: str) -> list[CatalogRow]:
    rows: list[CatalogRow] = []
    category = ""
    for line in text.splitlines():
        if line.startswith("### "):
            category = line[4:].split(" (")[0].strip()
            continue
        m = _ROW.match(line)
        if m:
            rule_id, severity, tier, flags, fix = m.groups()
            rows.append(CatalogRow(rule_id, severity, tier, flags.strip(), fix.strip(), category))
    return rows


def load_catalog(path: str = GUIDE_PATH) -> list[CatalogRow]:
    with open(path, encoding="utf-8") as fh:
        return parse_catalog(fh.read())
