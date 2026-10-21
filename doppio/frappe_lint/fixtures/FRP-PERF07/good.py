import frappe


def one_call_for_both_fields(project):
    return frappe.db.get_value("AGK_Projects", project, ["status", "owner"], as_dict=True)


def different_records(a, b):
    return (frappe.db.get_value("AGK_Projects", a, "status"),
            frappe.db.get_value("AGK_Projects", b, "status"))


def different_doctypes(project, emp):
    return (frappe.db.get_value("AGK_Projects", project, "status"),
            frappe.db.get_value("AGK_Employee", project, "status"))


def exclusive_branches(project, flag):
    if flag:
        return frappe.db.get_value("AGK_Projects", project, "status")
    else:
        return frappe.db.get_value("AGK_Projects", project, "owner")


def exclusive_elif_chain(project, kind):
    if kind == "a":
        return frappe.db.get_value("AGK_Projects", project, "status")
    elif kind == "b":
        return frappe.db.get_value("AGK_Projects", project, "owner")
    return frappe.db.get_value("AGK_Projects", project, "modified") if kind == "c" else None


def try_body_vs_handler(project):
    try:
        return frappe.db.get_value("AGK_Projects", project, "status")
    except Exception:
        return frappe.db.get_value("AGK_Projects", project, "owner")


def key_variable_reassigned_between(a, b):
    p = a
    first = frappe.db.get_value("AGK_Projects", p, "status")
    p = b
    second = frappe.db.get_value("AGK_Projects", p, "status")
    return first, second


def write_between_so_the_second_read_is_not_a_duplicate(project):
    before = frappe.db.get_value("AGK_Projects", project, "status")
    frappe.db.set_value("AGK_Projects", project, "status", "Closed")
    after = frappe.db.get_value("AGK_Projects", project, "status")
    return before, after


def save_between(project, doc):
    before = frappe.db.get_value("AGK_Projects", project, "status")
    doc.save()
    return before, frappe.db.get_value("AGK_Projects", project, "status")


def sql_update_between(project):
    before = frappe.db.get_value("AGK_Projects", project, "status")
    frappe.db.sql("update `tabAGK_Projects` set status='x' where name=%s", project)
    return before, frappe.db.get_value("AGK_Projects", project, "status")


def key_is_a_function_call(project):
    a = frappe.db.get_value("AGK_Projects", current_project(), "status")
    b = frappe.db.get_value("AGK_Projects", current_project(), "owner")
    return a, b


def in_different_functions(project):
    return frappe.db.get_value("AGK_Projects", project, "status")


def and_the_other_function(project):
    return frappe.db.get_value("AGK_Projects", project, "owner")


def nested_function_has_its_own_scope(project):
    status = frappe.db.get_value("AGK_Projects", project, "status")

    def inner():
        return frappe.db.get_value("AGK_Projects", project, "owner")

    return status, inner
