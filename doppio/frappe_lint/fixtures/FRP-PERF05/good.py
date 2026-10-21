import frappe


def explicit_fields():
    return frappe.get_all("AGK_Projects", fields=["name", "status"], limit_page_length=20)


def aggregate_with_star_inside(field):
    # the exact shape from a real dashboard query: contains a "*" but is an
    # aggregate, not select-all. Matching "any string containing *" would
    # wrongly fire here.
    return frappe.db.get_all("Employee", filters={"status": "Active"},
                             fields=[field, "count(*) as count"], group_by=field, limit = 1000)


def other_expressions_with_a_star():
    return frappe.get_all("AGK_Projects", fields=["sum(amount*rate) as total", "max(modified)"],
                          limit_page_length=20)


def no_fields_argument():
    # Frappe defaults to just `name` -- narrow, nothing to flag
    return frappe.get_all("AGK_Projects", limit_page_length=20)


def fields_from_a_variable(wanted):
    # can't be resolved statically, so it is skipped rather than guessed at
    return frappe.get_all("AGK_Projects", fields=wanted, limit_page_length=20)


def star_in_filters_is_not_a_field_list():
    # a "*" in filters/like patterns is unrelated to column selection
    return frappe.get_all("AGK_Projects", fields=["name"], limit_page_length=20,
                          filters=[["project_name", "like", "*"]])


def not_a_frappe_query_api(session):
    # same keyword on a different callable: not ours to judge
    return session.get_all("AGK_Projects", fields=["*"])


def a_helper_that_happens_to_take_fields():
    return build_report(fields=["*"])
