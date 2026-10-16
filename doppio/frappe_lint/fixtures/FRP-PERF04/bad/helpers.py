import frappe


def fetch_name(emp_id):
    return frappe.db.get_value("AGK_Employee", emp_id, "employee_name")


def fetch_status(project):
    return frappe.db.get_value("AGK_Projects", project, "status")
