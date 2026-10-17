import frappe
from typing import Any


@frappe.whitelist()
def fully_annotated(name: str, limit: int = 20, *, flag: bool = False):
    return name


@frappe.whitelist()
def takes_nothing():
    # no parameters at all: nothing to annotate
    return 1


@frappe.whitelist()
def only_varargs(*args, **kwargs):
    # *args / **kwargs aren't counted -- no useful type beyond Any
    return kwargs


@frappe.whitelist()
def annotated_plus_varargs(name: str, **kwargs):
    return name


@frappe.whitelist()
def any_satisfies_it(payload: Any):
    # the rule asks for an annotation, not a good one
    return payload


def not_whitelisted_so_not_our_business(name, limit=20):
    # an internal helper: its signature isn't a public endpoint contract
    return name


class Controller:
    @frappe.whitelist()
    def method(self, doc: dict):
        return doc

    @frappe.whitelist()
    def only_self(self):
        return 1

    @classmethod
    @frappe.whitelist()
    def classmethod_endpoint(cls, name: str):
        return name
