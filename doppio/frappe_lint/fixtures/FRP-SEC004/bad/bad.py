import frappe


def hardcoded_key():
    api_key = "e5cb15721fd22dfe1844b0d75b198d48"  # expect: FRP-SEC004
    return api_key


DEFAULT_ADMIN_PASSWORD = "agnikul_1234"  # expect: FRP-SEC004


def password_in_a_dict_the_caller_sends():
    return {"new_password": "Agn!kul@2025", "user": "x"}  # expect: FRP-SEC004


def keyword_argument(user):
    frappe.get_doc("User", user).update_password(new_password="Sup3rSecret!")  # expect: FRP-SEC004


def parameter_default(user, password="hunter2hunter2"):  # expect: FRP-SEC004
    return user, password


def a_literal_fallback_is_still_hardcoded():
    token = frappe.conf.get("fleet_token") or "tok_8f3a91c2d0b7"  # expect: FRP-SEC004
    return token


def environment_default_is_hardcoded():
    import os
    secret = os.environ.get("APP_SECRET", "s3cr3t-value-123")  # expect: FRP-SEC004
    return secret


def authorization_header():
    return {"Authorization": "Bearer 8d7f6a5b4c3d2e1f0a9b8c7d"}  # expect: FRP-SEC004


def attribute_target(settings):
    settings.client_secret = "c1ientS3cretValue99"  # expect: FRP-SEC004


def camel_case_name():
    apiKey = "AbCdEf0123456789xyz"  # expect: FRP-SEC004
    return apiKey


def shape_of_a_known_credential_needs_no_name():
    return ["ghp_abcdefghijklmnopqrstuvwxyz0123456789"]  # expect: FRP-SEC004


PEM = ("-----BEGIN RSA PRIVATE KEY-----\n"  # expect: FRP-SEC004
       "MIIEowIBAAKCAQEA\n"
       "-----END RSA PRIVATE KEY-----")
