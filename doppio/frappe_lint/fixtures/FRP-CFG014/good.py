POST_CONFIGS = {
    # hook-only: no doctype / fields needed
    "recalculate": {"roles": ["Accounts Manager"], "before_save": "myapp.jobs.recalculate"},
}
GET_CONFIGS = {
    # computed-only: no doctype / fields needed
    "server_info": {"roles": ["System Manager"], "computed": {"build": "v2"}},
    "efforts_list": {"doctype": "Efforts Log", "roles": ["Employee"], "fields": ["name"]},
}
