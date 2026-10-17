GET_CONFIGS = {
    "efforts_list": {
        "doctype": "Efforts Log", "roles": ["Employee"], "fields": ["name", "date"],
        "date_field": "date",
    },
    "efforts_created": {
        "doctype": "Efforts Log", "roles": ["Employee"], "fields": ["name"],
        "date_field": "creation",              # implicit Datetime field
    },
}
