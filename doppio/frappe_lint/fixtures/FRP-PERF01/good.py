import frappe


def fetch_before_loop():
    docs = frappe.get_all("AGK_Projects", fields=["name", "status"], limit_page_length=0)
    for d in docs:
        process(d.status)  # no DB call per iteration -- must not fire


def save_each_doc_in_bulk_update(records):
    # .save() per iteration on already-fetched docs is a normal ORM
    # bulk-update pattern, not the raw-read-per-iteration this rule
    # targets -- .save()/.insert() are deliberately not in scope.
    for doc in records:
        doc.status = "Reviewed"
        doc.save()


def db_call_after_the_loop_is_fine():
    total = 0
    for i in range(10):
        total += i
    return frappe.db.get_value("AGK_Projects", None, "count(name)")


def query_in_loop_iterable_runs_once():
    # `for r in frappe.get_all(...)`: the iterable is evaluated ONCE, before
    # the first iteration -- not an N+1, must not fire. (An earlier version
    # flagged this; 3 of the reference app's 80 hits were exactly this.)
    for r in frappe.get_all("AGK_Projects", fields=["name"], limit_page_length=0):
        process(r.name)


def query_in_for_else_runs_once(ids):
    for i in ids:
        pass
    else:
        frappe.get_all("AGK_Projects", limit_page_length=0)   # else runs once, after the loop


def comprehension_first_iterable_runs_once():
    # the first `for ... in` of a comprehension is evaluated ONCE, like a for-loop's iterable
    return [r.name for r in frappe.get_all("AGK_Projects", fields=["name"], limit_page_length=0)]


def dict_comprehension_over_one_query():
    rows = frappe.get_all("AGK_Projects", fields=["name", "status"], limit_page_length=0)
    return {r.name: r.status for r in rows}


def generator_over_one_query():
    return any(r.status == "Open" for r in frappe.get_all("AGK_Projects", fields=["status"], limit_page_length=0))


def comprehension_without_any_query(names):
    return [n.upper() for n in names if n]


def comprehension_in_a_function_that_queries_elsewhere(names):
    status = frappe.db.get_value("AGK_Projects", "PROJ-0001", "status")   # not in the comprehension
    return [status for _ in names]


def query_in_a_lambda_default_is_not_modelled(names):
    return sorted(names, key=lambda n: n)
