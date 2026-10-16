import functools

import frappe


def pure(x):
    return x * 2


@functools.lru_cache(maxsize=None)
def cached_by_decorator(i):
    return frappe.db.get_value("AGK_Employee", i, "employee_name")


def cached_by_frappe_cache(i):
    cache = frappe.cache()
    hit = cache.get_value(f"name:{i}")
    if hit is None:
        hit = frappe.db.get_value("AGK_Employee", i, "employee_name")
        cache.set_value(f"name:{i}", hit, expires_in_sec=60)
    return hit


def lookup_with_caller_memo(i, memo_cache):
    # the caller hands in a memo dict (typically pre-filled) and this checks
    # it before querying -- treated as cached, like a decorator or frappe.cache()
    if i in memo_cache:
        return memo_cache[i]
    return frappe.db.get_value("AGK_Employee", i, "employee_name")


def cint(value):
    # shadows frappe.utils.cint, and queries -- consumer.py imports the
    # frappe one, so a loop calling cint() there must NOT resolve to this.
    return frappe.db.get_value("AGK_Employee", value, "idx")


def ping(n):
    return pong(n - 1) if n else 0     # mutual recursion with no query:
                                       # must terminate and stay silent


def pong(n):
    return ping(n - 1) if n else 0


def with_nested_def():
    def inner(i):
        return frappe.db.get_value("AGK_Employee", i, "idx")
    return inner                       # merely defining inner() runs no query
