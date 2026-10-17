POST_CONFIGS = {
    "save_log": {
        "doctype": "Efforts Log",
        "roles": ["Employee"],
        "fields": ["employee_id", "date"],
        "resolvers": {"employee_name": "frappe.session.user.title()"},
        "child_tables": {"logs": {"doctype": "Effort Entries", "fields": ["ticket_id"],
                                  "resolvers": {"notes": "frappe.defaults.get_user_default('note')"}}},
    }
}
