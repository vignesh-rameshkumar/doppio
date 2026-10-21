import frappe


def two_fields_is_a_different_conversation(name):
    doc = frappe.get_doc("AGK_Projects", name)
    return doc.status, doc.modified


def child_table_needs_the_full_document(name):
    return frappe.get_doc("AGK_Projects", name).project_members        # a Table field


def child_table_through_a_variable(name):
    doc = frappe.get_doc("AGK_Projects", name)
    return doc.details


def calls_a_method(name):
    return frappe.get_doc("AGK_Projects", name).get_title()             # needs the controller


def variable_calls_a_method(name):
    doc = frappe.get_doc("AGK_Projects", name)
    doc.save()
    return doc.status


def variable_is_passed_on(name):
    doc = frappe.get_doc("AGK_Projects", name)
    notify(doc)
    return doc.status


def variable_is_returned(name):
    doc = frappe.get_doc("AGK_Projects", name)
    print(doc.status)
    return doc


def variable_is_written(name):
    doc = frappe.get_doc("AGK_Projects", name)
    doc.status = "Closed"
    return doc.status


def variable_is_truth_tested(name):
    doc = frappe.get_doc("AGK_Projects", name)
    if doc:
        return doc.status


def variable_is_rebound(name, other):
    doc = frappe.get_doc("AGK_Projects", name)
    doc = frappe.get_doc("AGK_Projects", other)
    return doc.status


def used_by_a_closure(name):
    doc = frappe.get_doc("AGK_Projects", name)

    def later():
        return doc

    return later, doc.status


def creates_a_new_document():
    return frappe.get_doc({"doctype": "ToDo", "description": "x"}).name


def cached_doc_is_already_cheap(name):
    return frappe.get_cached_doc("AGK_Projects", name).status


def a_single_doctype_has_no_name():
    return frappe.get_doc("System Settings").country


def relies_on_the_exception(name):
    try:
        return frappe.get_doc("AGK_Projects", name).status
    except frappe.DoesNotExistError:
        return None


def not_a_field_you_fetched(name):
    doc = frappe.get_doc("AGK_Projects", name)
    return doc.name


def an_unknown_attribute_may_be_a_controller_property(name):
    return frappe.get_doc("AGK_Projects", name).full_title


def already_the_cheap_way(name):
    return frappe.db.get_value("AGK_Projects", name, "status")


def argument_is_not_a_fresh_get_doc(doc):
    return doc.status


def runtime_doctype_but_the_name_is_a_child_table_somewhere(doctype, name):
    # `project_members` is a Table field of AGK_Projects, so on an unknown DocType it may be one too
    return frappe.get_doc(doctype, name).project_members
