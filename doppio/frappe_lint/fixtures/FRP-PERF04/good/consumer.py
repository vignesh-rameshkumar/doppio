import frappe
from frappe.utils import cint                         # ANOTHER app's cint, not helpers.cint
from good import helpers as helpers_module
from good.helpers import (
    cached_by_decorator, cached_by_frappe_cache, lookup_with_caller_memo, ping, pure,
    with_nested_def,
)


def local_querier(i):
    return frappe.get_doc("AGK_Projects", i)


def called_outside_any_loop(i):
    return local_querier(i)              # queries, but not in a loop: nothing to flag


def loops(ids):
    for i in ids:
        pure(i)                          # helper doesn't query
        cached_by_decorator(i)           # cached: decorator
        cached_by_frappe_cache(i)        # cached: frappe.cache()
        lookup_with_caller_memo(i, {})   # cached: a memo dict passed in by the caller
        ping(3)                          # recursive, no query
        with_nested_def()                # a query in a nested def isn't run by calling the outer one
        cint(i)                          # imported from frappe.utils -- NOT this project's cint
        len(ids)                         # builtin
        unknown_global(i)                # unresolvable name
        helpers_module.pure(i)           # attribute call: not resolved, by design


def direct_query_is_perf01s_job(ids):
    for i in ids:
        frappe.db.get_value("AGK_Employee", i, "idx")   # a direct query; PERF04 must stay silent


def comprehensions(ids):
    first_iterable_runs_once = [x for x in local_querier(0)]   # first `for ... in` is evaluated once
    return first_iterable_runs_once, [pure(i) for i in ids], [cached_by_decorator(i) for i in ids]
