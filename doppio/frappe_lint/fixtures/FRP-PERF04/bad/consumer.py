import frappe
from bad.helpers import fetch_name                   # absolute import into this app
from bad.helpers import fetch_status as get_status   # aliased
from .helpers import fetch_name as relative_fetch    # relative


def local_query_helper(i):
    return frappe.get_doc("AGK_Projects", i)


def one_hop(ids):
    for i in ids:
        local_query_helper(i)            # expect: FRP-PERF04 -- helper runs a query


def wraps_the_helper(i):
    return local_query_helper(i).status


def two_hops(ids):
    for i in ids:
        wraps_the_helper(i)              # expect: FRP-PERF04 -- reaches a query two calls down


def cross_file_absolute(ids):
    for i in ids:
        fetch_name(i)                    # expect: FRP-PERF04 -- queries in another file of this app


def cross_file_aliased(ids):
    for i in ids:
        get_status(i)                    # expect: FRP-PERF04 -- same, through an `as` alias


def cross_file_relative(ids):
    for i in ids:
        relative_fetch(i)                # expect: FRP-PERF04 -- same, through a relative import


def nested_loops_reported_once(groups):
    for g in groups:
        for i in g:
            local_query_helper(i)        # expect: FRP-PERF04 -- exactly once despite two enclosing loops


def while_loop(ids):
    while ids:
        local_query_helper(ids.pop())    # expect: FRP-PERF04 -- a while body is per-iteration too


def list_comprehension(ids):
    return [local_query_helper(i) for i in ids]          # expect: FRP-PERF04 -- same N+1 as the for-loop


def dict_comprehension(ids):
    return {i: fetch_name(i) for i in ids}               # expect: FRP-PERF04 -- cross-file helper


def generator_expression(ids):
    return list(wraps_the_helper(i) for i in ids)        # expect: FRP-PERF04 -- two hops down


def helper_in_the_filter(ids):
    return [i for i in ids if get_status(i)]             # expect: FRP-PERF04 -- the `if` runs per item
