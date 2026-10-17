GET_CONFIGS = {
    "efforts_list": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["name", "employee_name"],
        "filters": {
            "optional": ["employee_id"],
            "limit": 1,                       # top-level key nested in `filters`: ignored there
        },
    }
}
POST_CONFIGS = {
    "save_log": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["employee_id"],
        "search_fields": ["employee_name"],   # GET-only key in a POST config
    }
}
