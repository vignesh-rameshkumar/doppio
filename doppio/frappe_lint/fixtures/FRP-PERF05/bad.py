import frappe


def list_alone():
    return frappe.get_all("AGK_Projects", fields=["*"], limit_page_length=20)  # expect: FRP-PERF05


def star_alongside_other_fields():
    # still select-all: the explicit names add nothing once "*" is in the list
    return frappe.get_list("AGK_Projects", fields=["name", "*"], limit_page_length=20)  # expect: FRP-PERF05


def string_form():
    # Frappe's own docstring shows fields="*"; a real call in the reference bench
    return frappe.db.get_all("DocPerm", filters={"parent": "X"}, fields="*")  # expect: FRP-PERF05


def tuple_form():
    return frappe.db.get_list("AGK_Projects", fields=("*",), limit_page_length=20)  # expect: FRP-PERF05


def table_qualified_backticked():
    return frappe.get_all("AGK_Projects", fields=["`tabAGK_Projects`.*"], limit_page_length=20)  # expect: FRP-PERF05


def table_qualified_alias():
    return frappe.get_all("AGK_Projects", fields=["p.*", "p.name"], limit_page_length=20)  # expect: FRP-PERF05


def padded_with_whitespace():
    return frappe.get_all("AGK_Projects", fields=[" * "], limit_page_length=20)  # expect: FRP-PERF05


def two_stars_in_one_call_is_one_finding():
    # one finding per CALL, not per star -- the call is the unit worth fixing
    return frappe.get_all("AGK_Projects", fields=["*", "p.*"], limit_page_length=20)  # expect: FRP-PERF05
