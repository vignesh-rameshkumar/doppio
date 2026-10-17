LIMIT = 50
GET_CONFIGS = {
    "efforts_list": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["name"],
        "flat_payload": True,
        "limit": LIMIT,                      # a variable: can't be judged, so it isn't
    }
}
