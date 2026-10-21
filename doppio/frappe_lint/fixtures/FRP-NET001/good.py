import requests
from requests import post


def with_timeout(url):
    return requests.get(url, timeout=30)


def timeout_tuple(url):
    return requests.post(url, timeout=(3.05, 27))


def timeout_none_is_still_a_decision(url):
    return requests.get(url, timeout=None)


def timeout_travels_in_kwargs(url, **kwargs):
    return requests.get(url, **kwargs)


def imported_function_with_timeout(url):
    return post(url, timeout=10)


def session_with_timeout(url):
    s = requests.Session()
    return s.get(url, timeout=15)


def not_the_requests_library(client, url, cache):
    cache.get(url)               # an unrelated .get
    return client.post(url)      # `client` is not a requests.Session


def a_dict_get(d):
    return d.get("k")
