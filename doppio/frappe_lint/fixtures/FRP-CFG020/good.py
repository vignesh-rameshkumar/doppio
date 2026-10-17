POST_CONFIGS = {
    "save_log": {
        "doctype": "Efforts Log", "roles": ["Employee"], "fields": ["employee_id", "date"],
        "filters": {"optional": ["name"]},
    },
    # update-only: nothing is ever created, so the static lookup can't swallow a create
    "fix_log": {
        "doctype": "Efforts Log", "roles": ["Employee"], "fields": ["crew"],
        "filters": {"static": {"crew": "Alpha"}, "optional": ["name"]}, "allow_create": False,
    },
}
GET_CONFIGS = {
    # static filters on a GET config are plain filters: fine
    "efforts_list": {"doctype": "Efforts Log", "roles": ["Employee"], "fields": ["name"],
                     "filters": {"static": {"crew": "Alpha"}}},
}
