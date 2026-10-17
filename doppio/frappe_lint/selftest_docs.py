"""
Keeps GUIDE.md's rule catalog honest.

A hand-written list of rules drifts: someone adds a rule and forgets the
docs, or changes a severity in code and the guide keeps promising the old
one. This compares the catalog tables in GUIDE.md section 6 against the
live registry and fails on any disagreement:

  - a registered rule missing from the catalog (undocumented)
  - a catalog row for a rule that doesn't exist (stale)
  - a severity or tier that differs from the code
  - an ID listed twice
  - a row with an empty "what it flags" or "suggested fix"
  - a rule that is built but still listed under "Reserved IDs"

FRP-META001 is raised by the engine (suppressions.py), not registered as a
rule, so it's allowed in the catalog with tier "engine".

Run via `bench lint-selftest`, or: python3 -m doppio.frappe_lint.selftest_docs
"""
from __future__ import annotations

import os
import re
import sys

import doppio.frappe_lint.rules  # noqa: F401  (import registers all Tier-B rules)
from doppio.frappe_lint.engine import registered_rules
from doppio.frappe_lint.rule_catalog import GUIDE_PATH as _GUIDE, parse_catalog
from doppio.frappe_lint.yaml_engine import load_yaml_rules

_HERE = os.path.dirname(os.path.abspath(__file__))
_RULES_DIR = os.path.join(_HERE, "rules.d")

_ID = re.compile(r"FRP-[A-Z]+[0-9]+")
_ENGINE_EMITTED = {"FRP-META001": ("warn", "engine")}


def _registry() -> dict[str, tuple[str, str]]:
    reg = {c.rule_id: (c.default_severity, "B") for c in registered_rules()}
    reg.update({r.id: (r.severity, "A") for r in load_yaml_rules(_RULES_DIR)})
    return reg


def check(guide_text: str) -> list[str]:
    problems: list[str] = []
    expected = {**_registry(), **_ENGINE_EMITTED}

    documented: dict[str, tuple[str, str]] = {}
    for row in parse_catalog(guide_text):
        if row.rule_id in documented:
            problems.append(f"{row.rule_id} appears more than once in the catalog")
        documented[row.rule_id] = (row.severity, row.tier)
        if not row.flags:
            problems.append(f"{row.rule_id}: the 'What it flags' cell is empty")
        if not row.fix:
            problems.append(f"{row.rule_id}: the 'Suggested fix' cell is empty -- say how to fix it")

    for rule_id in sorted(expected.keys() - documented.keys()):
        problems.append(f"{rule_id} exists in the code but is missing from GUIDE.md's catalog "
                        f"(section 6) -- add its row under the right category")
    for rule_id in sorted(documented.keys() - expected.keys()):
        problems.append(f"{rule_id} is in GUIDE.md's catalog but no such rule exists -- stale row, "
                        f"or the rule was renamed (IDs are permanent: don't rename, deprecate)")
    for rule_id in sorted(documented.keys() & expected.keys()):
        doc_sev, doc_tier = documented[rule_id]
        code_sev, code_tier = expected[rule_id]
        if doc_sev != code_sev:
            problems.append(f"{rule_id}: GUIDE.md says '{doc_sev}' but the code's default severity "
                            f"is '{code_sev}'")
        if doc_tier != code_tier:
            problems.append(f"{rule_id}: GUIDE.md says tier {doc_tier} but it is tier {code_tier}")

    reserved = guide_text.split("### Reserved IDs", 1)
    if len(reserved) == 2:
        reserved_block = reserved[1].split("\n## ", 1)[0]
        for rule_id in sorted(set(_ID.findall(reserved_block)) & expected.keys()):
            problems.append(f"{rule_id} is built but still listed under 'Reserved IDs' -- move it "
                            f"out of that list into the catalog")
    else:
        problems.append("GUIDE.md has no '### Reserved IDs' section")
    return problems


def main() -> int:
    with open(_GUIDE, encoding="utf-8") as fh:
        problems = check(fh.read())
    if problems:
        print("rule catalog (GUIDE.md): FAIL")
        for p in problems:
            print("  -", p)
        return 1
    print(f"[ok] rule catalog: GUIDE.md matches the registry ({len(_registry())} rules + "
          f"{len(_ENGINE_EMITTED)} engine-raised; severities, tiers, no stale or reserved-but-built IDs)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
