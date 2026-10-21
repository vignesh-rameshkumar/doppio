import frappe


def two_fields_two_queries(project):
    status = frappe.db.get_value("AGK_Projects", project, "status")
    owner = frappe.db.get_value("AGK_Projects", project, "owner")  # expect: FRP-PERF07
    return status, owner


def three_reads_report_the_second_and_third(project):
    a = frappe.db.get_value("AGK_Projects", project, "status")
    b = frappe.db.get_value("AGK_Projects", project, "owner")  # expect: FRP-PERF07
    c = frappe.db.get_value("AGK_Projects", project, "modified")  # expect: FRP-PERF07
    return a, b, c


def the_exact_same_read_twice(project):
    if frappe.db.get_value("AGK_Projects", project, "status") == "Open":
        return frappe.db.get_value("AGK_Projects", project, "status")  # expect: FRP-PERF07


def filters_dict_is_part_of_the_key(email):
    first = frappe.db.get_value("AGK_Employee", {"user_id": email}, "name")
    second = frappe.db.get_value("AGK_Employee", {"user_id": email}, "department")  # expect: FRP-PERF07
    return first, second


def attribute_expressions_match_by_text(row):
    status = frappe.db.get_value("AGK_Projects", row.project, "status")
    owner = frappe.db.get_value("AGK_Projects", row.project, "owner")  # expect: FRP-PERF07
    return status, owner


def other_functions_calls_in_between_are_fine(project):
    status = frappe.db.get_value("AGK_Projects", project, "status")
    log(status)
    return frappe.db.get_value("AGK_Projects", project, "owner")  # expect: FRP-PERF07


def different_doctypes_are_tracked_separately(project, emp):
    a = frappe.db.get_value("AGK_Projects", project, "status")
    b = frappe.db.get_value("AGK_Employee", emp, "department")
    c = frappe.db.get_value("AGK_Projects", project, "owner")  # expect: FRP-PERF07
    return a, b, c


def frappe_get_value_spelling(project):
    a = frappe.get_value("AGK_Projects", project, "status")
    b = frappe.get_value("AGK_Projects", project, "owner")  # expect: FRP-PERF07
    return a, b


class Controller:
    def validate(self):
        a = frappe.db.get_value("AGK_Projects", self.project, "status")
        b = frappe.db.get_value("AGK_Projects", self.project, "owner")  # expect: FRP-PERF07
        return a, b
