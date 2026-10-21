import frappe


def read_straight_off_the_call(name):
    return frappe.get_doc("AGK_Projects", name).status  # expect: FRP-PERF06


def keyword_spelling(name):
    return frappe.get_doc(doctype="AGK_Projects", name=name).status  # expect: FRP-PERF06


def kept_in_a_variable_and_only_one_field_read(name):
    doc = frappe.get_doc("AGK_Projects", name)  # expect: FRP-PERF06
    if doc.status == "Open":
        return doc.status
    return None


def field_read_inside_an_f_string(name):
    doc = frappe.get_doc("AGK_Projects", name)  # expect: FRP-PERF06
    return f"status is {doc.status}"


def doctype_only_known_at_runtime(doctype, name):
    return frappe.get_doc(doctype, name).owner  # expect: FRP-PERF06


def inside_a_try_that_does_not_catch_does_not_exist(name):
    try:
        return frappe.get_doc("AGK_Projects", name).status  # expect: FRP-PERF06
    except ValueError:
        return None


def multi_line_call(name):
    return frappe.get_doc(  # expect: FRP-PERF06
        "AGK_Projects",
        name,
    ).status
