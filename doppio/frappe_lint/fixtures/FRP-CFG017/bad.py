GET_CONFIGS = {
    "efforts_list": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["name", "employee_name"],
        "alias": {"employee_name": "name", "crew": "team"},   # collides with a real field; key not in fields
    }
}
