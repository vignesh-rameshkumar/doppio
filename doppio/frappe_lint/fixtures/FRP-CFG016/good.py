GET_CONFIGS = {
    "efforts_with_employee": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["name", "date", "employee_id"],
        "related_parents": [{
            "doctype": "AGK_Employee", "link_field": "employee_id", "rel_field": "name",
            "fields": ["full_name"],
        }],
    },
    # `fields` built dynamically: membership can't be decided, so nothing is flagged
    "dynamic": {
        "doctype": "Efforts Log", "roles": ["Employee"], "fields": list(["name"]),
        "related_parents": [{"doctype": "AGK_Employee", "link_field": "employee_id",
                             "rel_field": "name", "fields": ["full_name"]}],
    },
}
