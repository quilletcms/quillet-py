import httpx

from tests.helpers import Recorder, fixture, json_response


def test_fixture_parses_a_shared_fixture():
    assert isinstance(fixture("heading-slugs.json"), dict)


def test_json_response_sets_status_headers_and_body():
    res = json_response({"a": 1}, 201, {"etag": '"v1"'})
    assert (res.status_code, res.headers["etag"], res.json()) == (201, '"v1"', {"a": 1})
    assert res.headers["content-type"] == "application/json"


def test_recorder_keeps_every_request_and_answers_through_the_handler():
    recorder = Recorder(lambda request: json_response({"path": request.url.path}))
    with httpx.Client(transport=httpx.MockTransport(recorder)) as client:
        first = client.get("https://cms.example.com/one")
        client.get("https://cms.example.com/two")
    assert first.json() == {"path": "/one"}
    assert [r.url.path for r in recorder.calls] == ["/one", "/two"]
