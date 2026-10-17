"""
The API Engine config contract: what a GET_CONFIGS / POST_CONFIGS entry may
contain. One declarative JSON file (core/api_engine/config_schema.json), read
by every config feature here -- the structure rules, completion, hover -- so
none of them hard-codes a key list that can drift from the engine.

Where it comes from (same live-first / snapshot-for-CI pattern as the DocType
schema, see schema.py and README "Why cache the schema at all?"):

  1. the live file in the bench: <apps>/core/core/api_engine/config_schema.json
     -- always the engine's own current contract when a bench is present;
  2. the vendored snapshot shipped in doppio (data/config_schema.json) --
     used by CI / a solo app checkout where the `core` app isn't on disk.

`bench lint-contract-sync` refreshes the snapshot; `bench lint-selftest`
fails if the two disagree on a bench that has both.

This module never imports frappe (CI has none).
"""
from __future__ import annotations

import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
VENDORED_PATH = os.path.join(_HERE, "data", "config_schema.json")
_LIVE_RELATIVE = os.path.join("core", "core", "api_engine", "config_schema.json")

_cache: dict | None = None
_cache_source: str = ""


def live_path(apps_root: str | None) -> str | None:
    if not apps_root:
        return None
    path = os.path.join(apps_root, _LIVE_RELATIVE)
    return path if os.path.exists(path) else None


def load_contract(apps_root: str | None = None, force: bool = False) -> dict:
    """Cached for the process (the contract changes with a code deploy, not
    between keystrokes). Pass force=True after `bench lint-contract-sync`."""
    global _cache, _cache_source
    if _cache is not None and not force:
        return _cache
    if apps_root is None:
        try:  # lazy: cli imports the engine; keep this module import-light
            from doppio.frappe_lint.cli import get_bench_apps_root
            apps_root = get_bench_apps_root()
        except Exception:
            apps_root = None
    path = live_path(apps_root) or VENDORED_PATH
    with open(path, encoding="utf-8") as fh:
        _cache = json.load(fh)
    _cache_source = path
    return _cache


def contract_source() -> str:
    return _cache_source


# --- node helpers --------------------------------------------------------
# A node is a plain dict from the JSON. `variants` lets one key mean slightly
# different things for GET and POST (filters, custom_messages).

def resolve(node: dict, kind: str) -> dict:
    """The node as seen by a config of `kind` ('get' | 'post')."""
    variant = (node.get("variants") or {}).get(kind)
    if not variant:
        return node
    merged = {k: v for k, v in node.items() if k != "variants"}
    merged.update(variant)
    return merged


def object_keys(node: dict, kind: str) -> dict:
    return resolve(node, kind).get("keys") or {}


def applies_to(key_node: dict, kind: str) -> bool:
    applies = key_node.get("applies")
    return True if applies is None else kind in applies


def child_for_key(node: dict, kind: str, key: str) -> dict | None:
    """Schema node for `node[key]`, or None when the key isn't declared."""
    node = resolve(node, kind)
    t = node.get("type")
    if t == "object":
        return (node.get("keys") or {}).get(key)
    if t == "map":
        return node.get("value")
    return None


def item_node(node: dict, kind: str) -> dict | None:
    """Schema node for the elements of a list (or list-valued str_or_list)."""
    node = resolve(node, kind)
    if node.get("type") in ("list", "str_or_list"):
        return node.get("item")
    return None


def nearest_known_key(key: str, candidates, cutoff: float = 0.6) -> str | None:
    from difflib import get_close_matches
    m = get_close_matches(key, list(candidates), n=1, cutoff=cutoff)
    return m[0] if m else None


def factory_keyword(contract: dict, key: str) -> dict | None:
    return (contract.get("factory_keywords") or {}).get(key)
