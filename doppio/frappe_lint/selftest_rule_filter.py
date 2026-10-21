"""
Tests for `--rule` (see cli.parse_rule_selectors / filter_by_rules).

The two failure modes that matter for a filter: it silently matches nothing
(an empty report that looks clean -- the user typed PERF004 and the real ID
is PERF04), or it silently matches too much. So this pins:
  - category vs. exact-rule matching
  - numbers compared as numbers (PERF004 == PERF04 == perf4), since the real
    IDs use mixed widths (PERF04 but SEC001)
  - the separators (comma, slash, whitespace, repeated flag) and case
  - that a selector matching nothing is an ERROR naming the problem, never
    an empty result
Run via `bench lint-selftest`, or: python3 -m doppio.frappe_lint.selftest_rule_filter
"""
from __future__ import annotations

import os
import sys

from doppio.frappe_lint.cli import (
    RuleSelectorError, all_rule_ids, filter_by_rules, parse_rule_selectors,
)
from doppio.frappe_lint.engine import Diagnostic

_RULES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules.d")


def _diag(rule_id: str) -> Diagnostic:
    return Diagnostic(rule_id=rule_id, message="m", file="f.py", line=1)


def _selected(values) -> set[str]:
    try:
        sels = parse_rule_selectors(values, _RULES_DIR)
    except RuleSelectorError as exc:   # report it as a failed expectation, not a traceback
        return {f"<rejected: {exc}>"}
    return {d.rule_id for d in filter_by_rules([_diag(i) for i in all_rule_ids(_RULES_DIR)], sels)}


def main() -> int:
    failures: list[str] = []

    def expect(label: str, got, want) -> None:
        if got != want:
            failures.append(f"{label}: expected {sorted(want) if isinstance(want, set) else want}, "
                            f"got {sorted(got) if isinstance(got, set) else got}")

    def expect_error(label: str, values, *must_contain: str) -> None:
        try:
            parse_rule_selectors(values, _RULES_DIR)
        except RuleSelectorError as exc:
            for needle in must_contain:
                if needle not in str(exc):
                    failures.append(f"{label}: error message lacks {needle!r}: {exc}")
        else:
            failures.append(f"{label}: expected an error, got none (would have printed an empty report)")

    # Derived from the registry by plain string prefix (an independent route from
    # the regex the matcher uses), not hardcoded: a literal list here would have
    # to be edited every time a rule joins the category. The size check stops it
    # silently degenerating into "the empty set equals the empty set".
    perf = {i for i in all_rule_ids(_RULES_DIR) if i.startswith("FRP-PERF")}
    if len(perf) < 3:
        failures.append(f"expected the PERF category to hold several rules, found {sorted(perf)}")

    expect("category", _selected(["PERF"]), perf)
    expect("category, lower case", _selected(["perf"]), perf)
    expect("exact rule", _selected(["PERF04"]), {"FRP-PERF04"})
    expect("full ID", _selected(["FRP-PERF04"]), {"FRP-PERF04"})
    expect("full ID, lower case", _selected(["frp-perf04"]), {"FRP-PERF04"})
    # the user-facing example: the typed 3-digit number is a different width than the real ID
    expect("zero-padded differently (PERF004 -> PERF04)", _selected(["PERF004"]), {"FRP-PERF04"})
    expect("unpadded (PERF4 -> PERF04)", _selected(["PERF4"]), {"FRP-PERF04"})
    expect("unpadded the other way (SEC1 -> SEC001)", _selected(["SEC1"]), {"FRP-SEC001"})
    expect("does not leak to the neighbour", "FRP-SEC002" in _selected(["SEC001"]), False)

    expect("slash separator", _selected(["PERF/SEC001"]), perf | {"FRP-SEC001"})
    expect("comma separator", _selected(["PERF04,SEC001"]), {"FRP-PERF04", "FRP-SEC001"})
    expect("whitespace separator", _selected(["PERF04 SEC001"]), {"FRP-PERF04", "FRP-SEC001"})
    expect("repeated flag", _selected(["PERF04", "SEC001"]), {"FRP-PERF04", "FRP-SEC001"})
    expect("the example from the request", _selected(["PERF/PERF004"]), perf)
    expect("engine-raised rule is selectable", _selected(["META"]), {"FRP-META001"})

    # no selectors = no filtering at all
    every = [_diag(i) for i in all_rule_ids(_RULES_DIR)]
    expect("no --rule shows everything", len(filter_by_rules(every, parse_rule_selectors(None, _RULES_DIR))), len(every))
    expect("empty --rule shows everything", len(filter_by_rules(every, parse_rule_selectors([""], _RULES_DIR))), len(every))

    expect_error("typo'd category suggests the right one", ["PERFF"], "PERFF", "did you mean PERF")
    expect_error("real category, nonexistent number lists the real ones", ["PERF09"], "PERF09", "PERF01", "PERF04")
    expect_error("the hint shows real ID widths, not a guessed one", ["SEC9"], "SEC001", "SEC002")
    expect_error("garbage", ["$$"], "'$$'")
    expect_error("every bad token is reported, not just the first", ["NOPE1,ALSONOPE"], "NOPE1", "ALSONOPE")
    expect_error("one bad token among good ones still fails the whole thing", ["PERF,NOPE"], "NOPE")

    if failures:
        print("--rule selectors: FAIL")
        for f in failures:
            print("  -", f)
        return 1
    print("[ok] --rule selectors: category/exact/zero-padding/separators/case all match as documented; "
          "unknown selectors error out instead of printing an empty report")
    return 0


if __name__ == "__main__":
    sys.exit(main())
