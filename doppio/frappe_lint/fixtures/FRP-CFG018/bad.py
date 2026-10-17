GET_CONFIGS = {
    "efforts_list": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["name", "employee_name"],
        "search_fields": ["employee_nme"],    # typo
        "date_field": "dat",                   # typo
        "filters": {"mandatory": ["employe_id"]},
    }
}
POST_CONFIGS = {
    "save_log": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["employee_id"],
        "child_tables": {"logz": {"doctype": "Effort Entries", "fields": ["ticket_id"]}},   # not a field
    }
}
