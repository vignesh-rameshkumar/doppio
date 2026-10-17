import frappe


@frappe.whitelist()
def positional_and_default(name, limit=20):
    # two unannotated params -> ONE finding for the function, naming both
    return name


@frappe.whitelist()
async def partially_annotated(x: int, y):
    # only y is missing -- being partly annotated doesn't satisfy it
    return x


@frappe.whitelist()
def keyword_only(*, flag=False):
    return flag


@frappe.whitelist
def bare_decorator_form(q):
    # `@frappe.whitelist` with no parentheses is still a whitelisted endpoint
    return q


class Controller:
    @frappe.whitelist()
    def method(self, doc):
        # `self` is skipped, but `doc` is a real parameter and is unannotated
        return doc
