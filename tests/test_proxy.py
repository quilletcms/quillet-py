import base64
import logging
import threading
from collections.abc import Iterator

import pytest

from quilletcms import AssetsConfig, Config
from quilletcms.proxy import (
    BAD_GATEWAY,
    Answer,
    Upstream,
    _reset_reported,
    plan_request,
    plan_response,
)

ID = "prv7bbbbbbbbbbbbbbbbbbbbbb"
PUBLIC_CACHE = "public, max-age=31536000, immutable"
CONFIG = Config(
    api_url="https://cms.test",
    project="acme",
    env="prod",
    key_id="app_test",
    key_secret="s3cret",
)

SERVING = {
    "content-type": "image/png",
    "content-length": "9",
    "etag": '"sha"',
    "accept-ranges": "bytes",
    "content-disposition": 'inline; filename="hero.png"',
    "x-content-type-options": "nosniff",
    "cache-control": "private, max-age=3600",
    "x-upstream-only": "never forwarded",
}


@pytest.fixture(autouse=True)
def fresh_reports() -> Iterator[None]:
    """Each test starts with no status reported yet."""
    _reset_reported()
    yield
    _reset_reported()


def upstream(
    method: str = "GET",
    query: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    asset_id: str = ID,
) -> Upstream:
    plan = plan_request(CONFIG, method, asset_id, query or {}, headers or {})
    assert isinstance(plan, Upstream)
    return plan


def test_fetches_the_bytes_route_with_the_key_forwarding_w_f_range_and_if_none_match() -> None:
    plan = upstream(
        query={"w": "640", "f": "webp", "other": "1"},
        headers={"range": "bytes=0-1", "if-none-match": '"sha"', "cookie": "session=1"},
    )
    assert plan.method == "GET"
    assert plan.url == f"https://cms.test/d/v1/acme/assets/{ID}?w=640&f=webp"
    token = base64.b64encode(b"app_test:s3cret").decode()
    assert plan.headers == {
        "authorization": f"Basic {token}",
        "accept-encoding": "identity",
        "range": "bytes=0-1",
        "if-none-match": '"sha"',
    }


def test_the_upstream_request_never_shows_the_key_in_its_repr() -> None:
    plan = plan_request(CONFIG, "GET", ID, {}, {})
    assert isinstance(plan, Upstream)
    text = repr(plan)
    token = base64.b64encode(b"app_test:s3cret").decode()
    for secret in ("app_test", "s3cret", token, "authorization"):
        assert secret not in text
    assert plan.headers["authorization"] == f"Basic {token}"


def test_forwards_if_range_which_a_resumed_download_sends_with_its_range() -> None:
    plan = upstream(headers={"Range": "bytes=1-2", "If-Range": '"sha"'})
    assert plan.headers["range"] == "bytes=1-2"
    assert plan.headers["if-range"] == '"sha"'


def test_asks_for_the_bare_route_when_no_w_or_f_is_given() -> None:
    assert upstream(query={"other": "1"}).url == f"https://cms.test/d/v1/acme/assets/{ID}"


def test_encodes_a_passed_through_query_value() -> None:
    assert upstream(query={"f": "a b&c"}).url.endswith("?f=a+b%26c")


def test_sends_head_upstream_as_head() -> None:
    assert upstream("HEAD").method == "HEAD"


def test_refuses_another_method_without_an_upstream() -> None:
    assert plan_request(CONFIG, "POST", ID, {}, {}) == Answer(
        405, {"cache-control": "no-store", "allow": "GET, HEAD"}, False
    )


@pytest.mark.parametrize(
    "asset_id", ["not-an-id", f"{ID}/extra", f"{ID}\n", "", ID.upper(), ID[:-1]]
)
def test_refuses_a_malformed_id_without_an_upstream(asset_id: str) -> None:
    assert plan_request(CONFIG, "GET", asset_id, {}, {}) == Answer(
        404, {"cache-control": "no-store"}, False
    )


def test_forwards_the_serving_headers_and_rewrites_cache_control_to_private() -> None:
    answer = plan_response(CONFIG, "GET", ID, 200, SERVING)
    assert answer == Answer(
        200,
        {
            "content-type": "image/png",
            "content-length": "9",
            "etag": '"sha"',
            "accept-ranges": "bytes",
            "content-disposition": 'inline; filename="hero.png"',
            "x-content-type-options": "nosniff",
            "cache-control": "private, max-age=300",
        },
        True,
    )


def test_reads_upstream_headers_whatever_their_case() -> None:
    answer = plan_response(CONFIG, "GET", ID, 200, {"Content-Type": "image/png", "ETag": '"x"'})
    assert answer.headers["content-type"] == "image/png"
    assert answer.headers["etag"] == '"x"'


def test_forwards_the_content_security_policy_the_cms_puts_on_an_svg() -> None:
    csp = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    answer = plan_response(
        CONFIG, "GET", ID, 200, {"content-type": "image/svg+xml", "content-security-policy": csp}
    )
    assert answer.headers["content-security-policy"] == csp


def test_uses_the_configured_max_age_and_keeps_a_public_upstream_cache_control() -> None:
    short = Config(
        api_url="https://cms.test",
        project="acme",
        env="prod",
        key_id="app_test",
        key_secret="s3cret",
        assets=AssetsConfig(proxy_public=True, max_age=60),
    )
    assert plan_response(short, "GET", ID, 200, SERVING).headers["cache-control"] == (
        "private, max-age=60"
    )
    public = {**SERVING, "cache-control": PUBLIC_CACHE}
    assert plan_response(CONFIG, "GET", ID, 200, public).headers["cache-control"] == PUBLIC_CACHE
    # Only a directive named `public` counts, not a word that starts with it.
    publicity = {**SERVING, "cache-control": "publicity, max-age=1"}
    assert plan_response(CONFIG, "GET", ID, 200, publicity).headers["cache-control"] == (
        "private, max-age=300"
    )


@pytest.mark.parametrize("status", [200, 206, 304, 416])
def test_passes_each_serving_status_through_with_only_allow_listed_headers(status: int) -> None:
    headers = {**SERVING, "content-range": "bytes 0-1/9", "set-cookie": "a=1", "server": "x"}
    answer = plan_response(CONFIG, "GET", ID, status, headers)
    assert answer.status == status
    allowed = {
        "content-type",
        "content-length",
        "content-range",
        "accept-ranges",
        "etag",
        "content-disposition",
        "x-content-type-options",
        "content-security-policy",
        "cache-control",
    }
    assert set(answer.headers) <= allowed
    assert answer.headers["content-range"] == "bytes 0-1/9"
    assert answer.headers["etag"] == '"sha"'


def test_answers_a_304_without_a_content_length_or_a_body() -> None:
    answer = plan_response(CONFIG, "GET", ID, 304, SERVING)
    assert answer.status == 304
    assert answer.headers["etag"] == '"sha"'
    assert "content-length" not in answer.headers
    assert answer.send_body is False


def test_sends_the_body_of_a_get_but_not_of_a_head() -> None:
    assert plan_response(CONFIG, "GET", ID, 200, SERVING).send_body is True
    assert plan_response(CONFIG, "GET", ID, 416, {}).send_body is True
    head = plan_response(CONFIG, "HEAD", ID, 200, SERVING)
    assert head.send_body is False
    assert head.headers["content-type"] == "image/png"
    assert head.headers["content-length"] == "9"


@pytest.mark.parametrize("status", [401, 403, 404])
def test_hides_401_403_and_404_behind_a_bare_404(status: int) -> None:
    assert plan_response(CONFIG, "GET", ID, status, SERVING) == Answer(
        404, {"cache-control": "no-store"}, False
    )


def test_bad_gateway_is_a_bare_502() -> None:
    assert Answer(502, {"cache-control": "no-store"}, False) == BAD_GATEWAY


def test_an_answers_headers_cannot_be_changed() -> None:
    with pytest.raises(TypeError):
        BAD_GATEWAY.headers["cache-control"] = "public"  # type: ignore[index]
    assert BAD_GATEWAY.headers["cache-control"] == "no-store"
    answer = plan_response(CONFIG, "GET", ID, 200, SERVING)
    with pytest.raises(TypeError):
        answer.headers["x-extra"] = "1"  # type: ignore[index]


def test_answers_502_for_any_other_status_and_logs_each_status_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="quilletcms"):
        assert plan_response(CONFIG, "GET", ID, 500, {}) == BAD_GATEWAY
        assert plan_response(CONFIG, "GET", ID, 500, {}) == BAD_GATEWAY
        assert plan_response(CONFIG, "GET", ID, 302, {"location": "/x"}) == BAD_GATEWAY
    assert [(r.name, r.levelname, r.getMessage()) for r in caplog.records] == [
        ("quilletcms", "WARNING", f"quillet asset proxy: upstream answered 500 for {ID}"),
        ("quilletcms", "WARNING", f"quillet asset proxy: upstream answered 302 for {ID}"),
    ]
    assert "s3cret" not in caplog.text


def test_logs_a_status_once_when_many_threads_meet_it_at_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    start = threading.Barrier(8)

    def answer() -> None:
        start.wait()
        plan_response(CONFIG, "GET", ID, 503, {})

    with caplog.at_level(logging.WARNING, logger="quilletcms"):
        threads = [threading.Thread(target=answer) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert len(caplog.records) == 1


@pytest.mark.parametrize(
    "upstream",
    [
        "public, max-age=31536000",
        "max-age=31536000, public",
        "max-age=31536000,public",
        "immutable, PUBLIC , max-age=60",
    ],
)
def test_a_public_directive_anywhere_keeps_the_upstream_cache_control(upstream: str) -> None:
    headers = {**SERVING, "cache-control": upstream}
    assert plan_response(CONFIG, "GET", ID, 200, headers).headers["cache-control"] == upstream


@pytest.mark.parametrize(
    "upstream",
    [
        "private, max-age=60",
        "no-store",
        "max-age=60, publicity",
        'no-cache="public"',
        'no-cache="a, public"',
    ],
)
def test_without_a_public_directive_the_answer_is_private(upstream: str) -> None:
    headers = {**SERVING, "cache-control": upstream}
    assert plan_response(CONFIG, "GET", ID, 200, headers).headers["cache-control"] == (
        "private, max-age=300"
    )
