GET_CONFIGS = {
    "efforts_list": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["name", "employee_name"],
        "filters": {"optional": ["employee_id"]},
        "limit": 1,
    }
}
POST_CONFIGS = {
    "save_log": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["employee_id"],
        "bulk_mode": True,
    }
}
