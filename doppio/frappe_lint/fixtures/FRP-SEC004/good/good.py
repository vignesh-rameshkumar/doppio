import os

import frappe


def read_from_site_config():
    return frappe.conf.get("fleet_api_key")


def read_from_a_password_field():
    return frappe.get_doc("Fleet Settings").get_password("api_key")


def read_from_the_environment():
    return os.environ["APP_SECRET"]


def conf_with_a_none_or_empty_fallback():
    return frappe.conf.get("fleet_token") or ""


# the NAME mentions a credential but the value is about it, not it -------------
password_field = "password"
token_type = "Bearer"
api_key_header = "X-Api-Key"
reset_password_url = "/update-password?key=abc123"
auth_label = "Enter your password (min 8 chars)"


def values_that_are_field_names(doc):
    token = "reset_password_key"            # a lowercase identifier: a field name
    secret = doc.get("secret")              # not a literal
    return {"password": "password", "token": token, "secret": secret}


def placeholders_and_messages():
    password = "<your-password-here>"       # placeholder
    api_key = "your_api_key_here"           # placeholder
    secret = "changeme123"                  # placeholder
    token = "Token expired, please log in again"   # a message (spaces)
    return password, api_key, secret, token


def names_that_only_contain_a_secret_word_as_a_substring():
    author = "automationbot@agnikul.in"     # "auth" is not a word here
    tokenizer = "en_core_web_sm_v3"
    authenticated = "yes1234"
    return author, tokenizer, authenticated


def urls_with_query_tokens_are_not_values():
    return {"password": "https://app.agnikul.in/reset?token=abc123def456"}


def positional_arguments_are_not_checked(user):
    frappe.utils.password.update_password(user, "hunter2hunter2")


def empty_and_short_values():
    return {"password": "", "token": "abc", "secret": None}


def doctype_names_as_dict_keys_are_not_variables():
    return {"Authorization Rule": "HR-ARU-.#####", "Token Cache": "TC-2024-####"}
