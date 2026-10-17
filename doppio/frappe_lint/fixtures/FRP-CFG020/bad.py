POST_CONFIGS = {
    "save_log": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["employee_id", "date"],
        "filters": {"static": {"crew": "Alpha"}, "optional": ["name"]},
    }
}
