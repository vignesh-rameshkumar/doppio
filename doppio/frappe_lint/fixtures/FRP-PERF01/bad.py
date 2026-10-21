import frappe


def n_plus_one_read(names):
    for name in names:
        doc = frappe.get_doc("AGK_Projects", name)  # expect: FRP-PERF01
        process(doc)


def n_plus_one_in_nested_loop(groups):
    # also proves the dedup logic: this call is reachable via BOTH the
    # outer loop's walk and the inner loop's own walk -- must be reported
    # exactly once, not twice
    for group in groups:
        for name in group:
            frappe.db.get_value("AGK_Projects", name, "status")  # expect: FRP-PERF01


def inner_iterable_runs_once_per_outer_iteration(groups):
    # the inner loop's iterable is evaluated once per OUTER iteration, so
    # this is an N+1 relative to the outer loop and must fire
    for g in groups:
        for row in frappe.get_all("AGK_Projects", filters={"name": g}, limit_page_length=0):  # expect: FRP-PERF01
            process(row)


def while_test_is_reevaluated_every_iteration():
    while frappe.db.exists("AGK_Projects", "PROJ-0001"):  # expect: FRP-PERF01
        break


def list_comprehension(names):
    return [frappe.db.get_value("AGK_Projects", n, "status") for n in names]  # expect: FRP-PERF01


def dict_comprehension_value(names):
    return {n: frappe.get_doc("AGK_Projects", n) for n in names}  # expect: FRP-PERF01


def dict_comprehension_key(names):
    return {frappe.db.get_value("AGK_Projects", n, "title"): n for n in names}  # expect: FRP-PERF01


def set_comprehension(names):
    return {frappe.db.get_value("AGK_Projects", n, "status") for n in names}  # expect: FRP-PERF01


def generator_expression(names):
    return any(frappe.db.exists("AGK_Projects", n) for n in names)  # expect: FRP-PERF01


def query_in_the_if_filter(names):
    return [n for n in names if frappe.db.exists("AGK_Projects", n)]  # expect: FRP-PERF01


def second_generator_iterable_runs_per_outer_item(groups):
    # the 2nd `for ... in` is evaluated once per item of the 1st
    return [r for g in groups for r in frappe.get_all("AGK_Projects", filters={"group": g}, limit_page_length=0)]  # expect: FRP-PERF01


def comprehension_nested_in_comprehension(groups):
    # reachable through both comprehensions' walks -- must be reported once
    return [[frappe.db.get_value("AGK_Projects", n, "status") for n in g] for g in groups]  # expect: FRP-PERF01


def comprehension_inside_a_for_loop(groups):
    # reachable through the for loop and the comprehension -- exactly once
    for g in groups:
        process([frappe.db.get_value("AGK_Projects", n, "status") for n in g])  # expect: FRP-PERF01
