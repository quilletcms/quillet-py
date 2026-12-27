import copy
import json
import pickle
from typing import Any

import pytest

from quilletcms._core.errors import (
    ConfigError,
    MissingVariableError,
    NetworkError,
    NotFoundError,
    QuilletError,
    QuilletTimeoutError,
    RateLimitedError,
    UnauthorizedError,
    error_from_response,
    redact,
)


def body(value: Any) -> bytes:
    return json.dumps(value).encode()


def test_envelope_supplies_code_message_and_details():
    err = error_from_response(
        404, {}, b'{"error":"not_found","message":"No such document","key":"a/b"}'
    )
    assert isinstance(err, NotFoundError)
    assert (err.status, err.code, str(err), err.details) == (
        404,
        "not_found",
        "No such document",
        {"key": "a/b"},
    )


def test_401_and_403_are_unauthorized():
    for status, code in ((401, "unauthorized"), (403, "forbidden")):
        err = error_from_response(status, {}, body({"error": code, "message": "x"}))
        assert isinstance(err, UnauthorizedError)
        assert (err.status, err.code) == (status, code)


def test_429_carries_retry_after():
    err = error_from_response(429, {"retry-after": "7"}, b"")
    assert isinstance(err, RateLimitedError)
    assert err.retry_after == 7


def test_429_with_envelope_keeps_its_message():
    err = error_from_response(
        429,
        {"retry-after": "7"},
        body({"error": "rate_limited", "message": "Slow down."}),
    )
    assert isinstance(err, RateLimitedError)
    assert (err.code, str(err), err.retry_after) == ("rate_limited", "Slow down.", 7)


def test_429_without_a_usable_retry_after_is_zero():
    assert isinstance(missing := error_from_response(429, {}, b""), RateLimitedError)
    assert missing.retry_after == 0
    garbled = error_from_response(429, {"retry-after": "soon"}, b"")
    assert isinstance(garbled, RateLimitedError)
    assert garbled.retry_after == 0


def test_extra_envelope_fields_stay_in_details():
    err = error_from_response(
        422,
        {},
        body(
            {
                "error": "validation_failed",
                "message": "Bad.",
                "fields": {"locale": "Unknown locale."},
            }
        ),
    )
    assert type(err) is QuilletError
    assert err.code == "validation_failed"
    assert err.details == {"fields": {"locale": "Unknown locale."}}


def test_non_json_body_keeps_the_fallback():
    err = error_from_response(502, {}, b"<html>Bad gateway</html>")
    assert (type(err), err.code, str(err)) == (QuilletError, "http_502", "Quillet answered 502")
    assert (err.status, err.details) == (502, {})


def test_json_without_an_error_string_keeps_the_fallback():
    for raw in (b'{"message":"hi"}', b'{"error":42}', b"[1,2]", b'"text"'):
        err = error_from_response(500, {}, raw)
        assert (err.code, str(err), err.details) == ("http_500", "Quillet answered 500", {})


def test_envelope_without_a_message_keeps_the_fallback_message():
    err = error_from_response(400, {}, body({"error": "bad"}))
    assert (err.code, str(err)) == ("bad", "Quillet answered 400")


def test_secret_is_redacted_from_message_and_details():
    err = error_from_response(
        400, {}, b'{"error":"bad","message":"key s3cr3t refused","hint":["s3cr3t"]}', "s3cr3t"
    )
    assert "s3cr3t" not in str(err) and err.details == {"hint": ["[redacted]"]}


def test_secret_is_redacted_wherever_the_api_echoed_it():
    err = error_from_response(
        401,
        {},
        body(
            {
                "error": "unauthorized",
                "message": "Key s3cret is wrong",
                "echo": "s3cret",
                "nested": {"deep": ["a s3cret b", 3, None]},
            }
        ),
        "s3cret",
    )
    assert str(err) == "Key [redacted] is wrong"
    assert "s3cret" not in json.dumps(err.details)
    assert "s3cret" not in repr(err)
    assert err.details["nested"] == {"deep": ["a [redacted] b", 3, None]}


def test_redact_replaces_every_occurrence_and_tolerates_no_secret():
    assert redact("a s b s", "s") == "a [redacted] b [redacted]"
    assert redact("a s b", None) == "a s b"
    assert redact("a s b", "") == "a s b"


def test_classes_carry_status_and_code_and_are_quillet_errors():
    network = NetworkError("down")
    assert (network.status, network.code, str(network), network.details) == (
        0,
        "network",
        "down",
        {},
    )
    config = ConfigError("bad")
    assert (config.status, config.code, config.details) == (0, "config", {})
    assert isinstance(config, QuilletError)
    assert ConfigError("bad", {"problems": ["x"]}).details == {"problems": ["x"]}
    for cls in (NotFoundError, UnauthorizedError, RateLimitedError, NetworkError):
        assert issubclass(cls, QuilletError)
    timeout = QuilletTimeoutError("slow")
    assert (timeout.status, timeout.code, str(timeout)) == (0, "timeout", "slow")
    assert isinstance(timeout, NetworkError)


def test_quillet_error_defaults_details_to_an_empty_dict():
    err = QuilletError("m", status=500, code="c")
    assert (str(err), err.status, err.code, err.details) == ("m", 500, "c", {})


def test_missing_variable_names_the_variable_and_where():
    err = MissingVariableError("x", key="a", path="b")
    assert str(err) == "Variable {{ x }} is not set (a at b)"
    assert (err.status, err.code, err.variable, err.key, err.path) == (
        0,
        "missing_variable",
        "x",
        "a",
        "b",
    )
    assert isinstance(err, QuilletError)


def test_missing_variable_without_where():
    assert str(MissingVariableError("x")) == "Variable {{ x }} is not set"
    assert str(MissingVariableError("x", key="a")) == "Variable {{ x }} is not set (a)"
    only_path = MissingVariableError("x", path="b")
    assert str(only_path) == "Variable {{ x }} is not set (b)"
    assert (only_path.key, only_path.path) == (None, "b")


ERRORS = [
    QuilletError("Quillet answered 500", status=500, code="http_500", details={"a": [1]}),
    NotFoundError("No such document", status=404, code="not_found", details={"key": "a/b"}),
    UnauthorizedError("Denied", status=403, code="forbidden"),
    RateLimitedError("Slow down", status=429, code="rate_limited", details={}, retry_after=2.5),
    NetworkError("Could not reach https://cms.test"),
    QuilletTimeoutError("https://cms.test did not answer within 10 s"),
    ConfigError("bad", {"file": None, "problems": ["bad"]}),
    MissingVariableError("user.name", key="landing/hero", path="title"),
]


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
@pytest.mark.parametrize(
    "clone", [lambda e: pickle.loads(pickle.dumps(e)), copy.copy, copy.deepcopy]
)
def test_every_error_survives_pickle_and_copy(error: QuilletError, clone: Any) -> None:
    again = clone(error)
    assert type(again) is type(error)
    assert str(again) == str(error)
    assert again.args == error.args
    assert vars(again) == vars(error)


def test_secret_is_redacted_from_details_keys():
    err = error_from_response(400, {}, body({"error": "bad", "s3cr3t": {"x-s3cr3t": 1}}), "s3cr3t")
    assert err.details == {"[redacted]": {"x-[redacted]": 1}}
