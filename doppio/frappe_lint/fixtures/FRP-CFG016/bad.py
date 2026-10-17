GET_CONFIGS = {
    "efforts_with_employee": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["name", "date"],           # employee_id is the join key but is not selected
        "related_parents": [{
            "doctype": "AGK_Employee", "link_field": "employee_id", "rel_field": "name",
            "fields": ["full_name"],
        }],
    }
}
