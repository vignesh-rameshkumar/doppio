import frappe


def n_plus_one_read(names):
    for name in names:
        doc = frappe.get_doc("AGK_Projects", name)  # DB query every iteration
        process(doc)


def n_plus_one_in_nested_loop(groups):
    # also proves the dedup logic: this call is reachable via BOTH the
    # outer loop's walk and the inner loop's own walk -- must be reported
    # exactly once, not twice
    for group in groups:
        for name in group:
            frappe.db.get_value("AGK_Projects", name, "status")


def inner_iterable_runs_once_per_outer_iteration(groups):
    # the inner loop's iterable is evaluated once per OUTER iteration, so
    # this is an N+1 relative to the outer loop and must fire
    for g in groups:
        for row in frappe.get_all("AGK_Projects", filters={"name": g}, limit_page_length=0):
            process(row)


def while_test_is_reevaluated_every_iteration():
    while frappe.db.exists("AGK_Projects", "PROJ-0001"):
        break
