GET_CONFIGS = {
    "efforts_list": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["name", "employee_name"],
        "search_fields": ["employee_name"],
        "order_by": "modified desc",          # legacy, but still supported -> not flagged
        "etag": False,
    }
}
# Not a config entry (no GET_CONFIGS / POST_CONFIGS anchor): never judged.
SOMETHING_ELSE = {"doctype": "Efforts Log", "fields": ["name"], "whatever": 1}
