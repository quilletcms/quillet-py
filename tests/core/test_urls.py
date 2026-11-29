import base64

import pytest

from quilletcms._core.urls import basic_auth, delivery_url, retry_delay


def test_url_skips_none_and_empty_and_encodes():
    assert (
        delivery_url(
            "https://cms.example.com/",
            "site",
            "prod",
            "/list",
            {"prefix": "docs/", "locale": None, "at": "", "depth": 2},
        )
        == "https://cms.example.com/d/v1/site/prod/list?prefix=docs%2F&depth=2"
    )


def test_booleans_are_written_lower_case():
    assert delivery_url("https://c", "p", "e", "/x", {"a": True}).endswith("?a=true")
    assert delivery_url("https://c", "p", "e", "/x", {"a": False}).endswith("?a=false")


def test_builds_the_delivery_route_and_keeps_zero() -> None:
    url = delivery_url(
        "https://cms.test/",
        "acme",
        "main",
        "/content/docs/intro",
        {"locale": "de-DE", "at": None, "refs": 0, "tags": ""},
    )
    assert url == "https://cms.test/d/v1/acme/main/content/docs/intro?locale=de-DE&refs=0"


def test_no_query_leaves_no_question_mark() -> None:
    assert delivery_url("https://c//", "p", "e", "/x") == "https://c/d/v1/p/e/x"
    assert delivery_url("https://c", "p", "e", "/x", {"a": None}) == "https://c/d/v1/p/e/x"


def test_query_encoding_matches_url_search_params() -> None:
    url = delivery_url("https://c", "p", "e", "/x", {"tags": "a,b c", "k": "x*y~z"})
    assert url == "https://c/d/v1/p/e/x?tags=a%2Cb+c&k=x*y%7Ez"


def test_basic_auth_encodes_id_and_secret() -> None:
    expected = base64.b64encode(b"app_x:s3").decode()
    assert basic_auth("app_x", "s3") == f"Basic {expected}"


@pytest.mark.parametrize(
    "header,attempt,seconds",
    [
        (None, 0, 0.25),
        (None, 1, 0.5),
        (None, 9, 5.0),
        ("2", 0, 2.0),
        ("60", 0, 5.0),
        ("soon", 2, 1.0),
        ("0", 0, 0.25),
    ],
)
def test_retry_delay(header, attempt, seconds):
    assert retry_delay(header, attempt) == seconds


@pytest.mark.parametrize("header", ["", "-1", "inf", "nan", "1_0"])
def test_retry_delay_ignores_headers_that_are_not_a_positive_number(header: str) -> None:
    assert retry_delay(header, 1) == 0.5


def test_retry_delay_does_not_overflow_for_a_huge_attempt() -> None:
    assert retry_delay(None, 5000) == 5.0


def test_retry_delay_treats_a_negative_attempt_as_the_first() -> None:
    assert retry_delay(None, -1) == 0.25
    assert retry_delay(None, -5000) == 0.25
