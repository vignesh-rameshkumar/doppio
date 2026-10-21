import requests
import requests as rq
from requests import post, Session


def plain_get(url):
    return requests.get(url)  # expect: FRP-NET001


def post_with_payload(url, payload):
    return requests.post(url, json=payload, headers={"x": "y"})  # expect: FRP-NET001


def aliased_module(url):
    return rq.put(url, data="x")  # expect: FRP-NET001


def imported_function(url):
    return post(url)  # expect: FRP-NET001


def generic_request(url):
    return requests.request("GET", url)  # expect: FRP-NET001


def session_object(url):
    s = requests.Session()
    return s.get(url)  # expect: FRP-NET001


def session_context_manager(url):
    with requests.Session() as sess:
        return sess.delete(url)  # expect: FRP-NET001


def session_class_imported(url):
    client = Session()
    return client.patch(url)  # expect: FRP-NET001


def multi_line_call_reports_on_its_first_line(url):
    return requests.get(  # expect: FRP-NET001
        url,
        params={"a": 1},
    )
