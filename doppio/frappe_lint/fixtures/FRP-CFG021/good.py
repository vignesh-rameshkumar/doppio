POST_CONFIGS = {
    "save_log": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["employee_id", "date"],
        "resolvers": {"employee_name": "myapp.utils.current_employee_name", "crew": "Alpha"},
    }
}
GET_CONFIGS = {
    # call syntax IS valid for GET `computed` (argument names are resolved): not flagged
    "efforts_list": {"doctype": "Efforts Log", "roles": ["Employee"], "fields": ["name", "date"],
                     "computed": {"late": "myapp.utils.is_late(date)"}},
}
