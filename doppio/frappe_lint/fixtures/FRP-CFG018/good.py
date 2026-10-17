GET_CONFIGS = {
    "efforts_list": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["name", "employee_name"],
        "search_fields": ["employee_name"],
        "date_field": "date",
        "filters": {"mandatory": ["employee_id"]},
    }
}
POST_CONFIGS = {
    "save_log": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["employee_id"],
        "child_tables": {"logs": {"doctype": "Effort Entries", "fields": ["ticket_id"]}},
        "return": {"Efforts Log": ["name"], "Effort Entries": ["ticket_id"]},
    }
}
