import frappe


def make_user():
    # test data: a throwaway password in a test file is normal
    return {"new_password": "Test!Passw0rd123", "api_key": "e5cb15721fd22dfe1844b0d75b198d48"}
