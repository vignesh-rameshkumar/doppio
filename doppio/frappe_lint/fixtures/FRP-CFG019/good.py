GET_CONFIGS = {
    "efforts_list": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["name", "employee_name", "date"],
    }
}
POST_CONFIGS = {
    # a POST config may name the Table field: child_tables, not `fields`, carries its rows
    "save_log": {"doctype": "Efforts Log", "roles": ["Employee"], "fields": ["employee_id"],
                 "child_tables": {"logs": {"doctype": "Effort Entries", "fields": ["ticket_id"]}}},
}
