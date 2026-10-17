"""
The vendored config contract (frappe_lint/data/config_schema.json) must equal the
live one in the `core` app whenever both are on disk, or CI (which only has the
vendored copy) would validate against a different contract than the engine uses.
Fix with `bench lint-contract-sync`.

Run via `bench lint-selftest`, or: python3 -m doppio.frappe_lint.selftest_contract
"""
from __future__ import annotations

import json
import sys

from doppio.frappe_lint import contract as C


def main(apps_root: str | None = None) -> int:
    from doppio.frappe_lint.cli import get_bench_apps_root
    apps_root = apps_root or get_bench_apps_root()
    live = C.live_path(apps_root)
    with open(C.VENDORED_PATH, encoding="utf-8") as fh:
        vendored = json.load(fh)
    problems = []
    for key in ("root", "factory_keywords"):
        if key not in vendored:
            problems.append(f"vendored contract has no '{key}'")
    if live is None:
        print("[skip] contract sync: core's config_schema.json isn't on disk here; vendored copy is valid JSON "
              f"(contract_version {vendored.get('contract_version')})")
        return 1 if problems else 0
    with open(live, encoding="utf-8") as fh:
        live_data = json.load(fh)
    if live_data != vendored:
        problems.append("the vendored contract differs from core/api_engine/config_schema.json "
                        "-- run `bench lint-contract-sync`")
    if problems:
        print("[FAIL] contract sync:")
        for p in problems:
            print(f"   - {p}")
        return 1
    print(f"[ok] contract sync: vendored == live (contract_version {live_data.get('contract_version')}, "
          f"engine {live_data.get('engine_version')})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
