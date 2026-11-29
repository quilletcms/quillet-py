import base64
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest

from quilletcms import (
    AsyncQuillet,
    MissingVariableError,
    NetworkError,
    NotFoundError,
    Quillet,
    QuilletError,
    RateLimitedError,
    ResponseCache,
    UnauthorizedError,
    load_config,
)
from tests.conftest import API, BASE, SECRET, Harness, MakeClient, close, collect, run, streamed
from tests.helpers import fixture, json_response

pytestmark = pytest.mark.anyio

DOCUMENT = fixture("document.json")
LISTING = fixture("listing.json")
LAKE = fixture("lake.json")
LAKE_NESTED = fixture("lake-nested.json")
RESULTS = {
    "hits": [
        {
            "key": "docs/cms/publishing",
            "title": "Publishing",
            "heading": "Promoting an environment",
            "anchor": "promoting-an-environment",
            "snippet": "…before a promotion…",
            "score": 3.75,
            "locale": "en-US",
        }
    ],
    "total": 1,
    "_meta": {"q": "promotion", "locale": "en-US", "limit": 10, "offset": 0},
}
ETAG = {"etag": 'W/"1"'}
PRIVATE_ID = DOCUMENT["content"]["brochure"]["id"]
PUBLIC_ID = DOCUMENT["content"]["image"]["id"]


def doc_for(key: str) -> dict[str, Any]:
    return {**DOCUMENT, "key": key}


def answer(request: httpx.Request) -> httpx.Response:
    """The fixture each route answers, with an ETag."""
    path = request.url.path
    if "/lake/" in path:
        return json_response(LAKE, headers=ETAG)
    if path.endswith("/list"):
        return json_response(LISTING, headers=ETAG)
    if path.endswith("/search"):
        return json_response(RESULTS, headers=ETAG)
    return json_response(doc_for(unquote(path.split("/content/")[1])), headers=ETAG)


def nested(request: httpx.Request) -> httpx.Response:
    return json_response(LAKE_NESTED, headers=ETAG)


def revalidating(request: httpx.Request) -> httpx.Response:
    """A 200 with an ETag for a first read, a 304 for any read that names it."""
    if request.headers.get("if-none-match") == ETAG["etag"]:
        return httpx.Response(304, headers=ETAG)
    return answer(request)


def sequence(*responses: httpx.Response):
    queue = list(responses)
    return lambda request: queue.pop(0)


# --- URLs and headers ---------------------------------------------------------------


async def test_get_requests_the_content_route_with_auth_accept_locale_and_refs(
    make_client: MakeClient,
):
    h = make_client(answer, locale="en-US")
    doc = await run(h.client.get, "landing/hero", locale="de-DE")
    request = h.calls[0]
    assert str(request.url) == f"{BASE}/content/landing/hero?locale=de-DE&refs=3"
    token = base64.b64encode(b"app_1:s3cr3t").decode()
    assert request.headers["authorization"] == f"Basic {token}"
    assert request.headers["accept"] == "application/json"
    assert doc.meta.version == 4
    assert doc.key == "landing/hero"


async def test_get_defaults_locale_and_refs_from_config(make_client: MakeClient):
    h = make_client(answer, locale="uk-UA", refs=1)
    await run(h.client.get, "landing/hero")
    await run(h.client.get, "landing/hero", refs=0)
    assert str(h.calls[0].url) == f"{BASE}/content/landing/hero?locale=uk-UA&refs=1"
    assert str(h.calls[1].url) == f"{BASE}/content/landing/hero?locale=uk-UA&refs=0"


async def test_get_sends_at_and_preview(make_client: MakeClient):
    h = make_client(answer)
    await run(h.client.get, "landing/hero", at="2026-03-15T00:00:00.000Z", preview="qp_abc.def")
    assert str(h.calls[0].url) == (
        f"{BASE}/content/landing/hero?at=2026-03-15T00%3A00%3A00.000Z&preview=qp_abc.def&refs=3"
    )


async def test_an_aware_at_is_sent_as_its_utc_instant(make_client: MakeClient):
    h = make_client(answer)
    plus_two = timezone(timedelta(hours=2))
    await run(h.client.get, "landing/hero", at=datetime(2026, 3, 15, 2, 0, tzinfo=plus_two))
    await run(h.client.list, "docs/", at=datetime(2026, 3, 15, 0, 0, tzinfo=UTC))
    assert "at=2026-03-15T00%3A00%3A00.000Z" in str(h.calls[0].url)
    assert "at=2026-03-15T00%3A00%3A00.000Z" in str(h.calls[1].url)


async def test_a_naive_at_is_refused_before_any_request(make_client: MakeClient):
    h = make_client(answer)
    with pytest.raises(QuilletError, match="at must be timezone-aware") as got:
        await run(h.client.get, "landing/hero", at=datetime(2026, 3, 15))
    assert (got.value.status, got.value.code) == (0, "invalid_at")
    with pytest.raises(QuilletError, match="at must be timezone-aware") as got:
        await run(h.client.list, "docs/", at=datetime(2026, 3, 15))
    assert (got.value.status, got.value.code) == (0, "invalid_at")
    assert h.calls == []


async def test_list_requests_prefix_locale_depth_and_tags(make_client: MakeClient):
    h = make_client(answer)
    got = await run(h.client.list, "docs/", depth=2, tags=["a", "b"], locale="en-US")
    assert str(h.calls[0].url) == f"{BASE}/list?prefix=docs%2F&locale=en-US&depth=2&tags=a%2Cb"
    assert len(got.items) == 3
    assert got.folders[0].path == "docs/guides/"


async def test_list_sends_at_and_preview(make_client: MakeClient):
    h = make_client(answer)
    await run(h.client.list, "docs/", at="2026-03-15T00:00:00.000Z", preview="qp_abc.def")
    assert str(h.calls[0].url) == (
        f"{BASE}/list?prefix=docs%2F&at=2026-03-15T00%3A00%3A00.000Z&preview=qp_abc.def"
    )


async def test_list_of_the_whole_environment_sends_no_prefix(make_client: MakeClient):
    h = make_client(answer)
    await run(h.client.list)
    assert str(h.calls[0].url) == f"{BASE}/list"


async def test_list_of_the_singletons_folder(make_client: MakeClient):
    h = make_client(answer)
    await run(h.client.list, "_singletons/")
    assert h.calls[0].url.params["prefix"] == "_singletons/"


async def test_search_sends_every_parameter_that_changes_the_answer(make_client: MakeClient):
    h = make_client(answer, locale="en-US")
    got = await run(
        h.client.search,
        "promotion",
        locale="de-DE",
        prefix="docs/",
        tags=["guide", "beta"],
        limit=5,
        offset=5,
    )
    assert str(h.calls[0].url) == (
        f"{BASE}/search?q=promotion&locale=de-DE&prefix=docs%2F&tags=guide%2Cbeta&limit=5&offset=5"
    )
    assert got.hits[0].anchor == "promoting-an-environment"
    assert got.meta.q == "promotion"


async def test_search_falls_back_to_the_configured_locale_and_sends_nothing_else(
    make_client: MakeClient,
):
    h = make_client(answer, locale="en-US")
    await run(h.client.search, "promotion")
    assert str(h.calls[0].url) == f"{BASE}/search?q=promotion&locale=en-US"


async def test_lake_requests_the_lake_route_with_the_locale_and_nothing_else(
    make_client: MakeClient,
):
    h = make_client(answer, locale="en-US")
    await run(h.client.lake, "checkout-errors", locale="uk-UA")
    await run(h.client.lake, "checkout-errors")
    assert str(h.calls[0].url) == f"{BASE}/lake/checkout-errors?locale=uk-UA"
    assert str(h.calls[1].url) == f"{BASE}/lake/checkout-errors?locale=en-US"
    assert h.calls[0].headers["authorization"].startswith("Basic ")
    plain = make_client(answer)
    await run(plain.client.lake, "checkout.v2")
    assert str(plain.calls[0].url) == f"{BASE}/lake/checkout.v2"


# --- grammar --------------------------------------------------------------------------


async def test_grammar_errors_are_raised_with_zero_requests(make_client: MakeClient):
    h = make_client(answer)
    with pytest.raises(QuilletError) as bad_key:
        await run(h.client.get, "Bad Key")
    with pytest.raises(QuilletError) as bad_list:
        await run(h.client.list, "docs")
    with pytest.raises(QuilletError) as bad_search:
        await run(h.client.search, "promotion", prefix="docs")
    with pytest.raises(QuilletError) as bad_lake:
        await run(h.client.lake, "checkout/errors")
    with pytest.raises(QuilletError) as lake_key:
        await run(h.client.lake, "_lakes/checkout-errors")
    with pytest.raises(QuilletError) as bad_tree:
        await run(h.client.tree, "docs")
    assert bad_key.value.code == "invalid_key"
    assert bad_list.value.code == "invalid_prefix"
    assert bad_search.value.code == "invalid_prefix"
    assert bad_lake.value.code == "invalid_lake_name"
    assert lake_key.value.code == "invalid_lake_name"
    assert bad_tree.value.code == "invalid_prefix"
    assert h.calls == []


# --- the store ------------------------------------------------------------------------


async def test_sends_if_none_match_on_the_second_read_and_answers_a_304_from_the_store(
    make_client: MakeClient,
):
    h = make_client(revalidating)
    first = await run(h.client.get, "landing/hero")
    second = await run(h.client.get, "landing/hero")
    assert "if-none-match" not in h.calls[0].headers
    assert h.calls[1].headers["if-none-match"] == 'W/"1"'
    assert second == first


async def test_a_lake_304_answers_from_the_store(make_client: MakeClient):
    h = make_client(revalidating)
    first = await run(h.client.lake, "checkout-errors")
    second = await run(h.client.lake, "checkout-errors")
    assert h.calls[1].headers["if-none-match"] == 'W/"1"'
    assert second == first


def invalidating_then_304(h: list[Harness], key: str | None):
    """A 200 with an ETag for a first read; for a read that names it, the store is
    emptied while the request is in flight, then a 304 answered."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("if-none-match") == ETAG["etag"]:
            h[0].client.invalidate(key)
            return httpx.Response(304, headers=ETAG)
        return answer(request)

    return handler


async def test_a_304_answers_the_entry_the_read_began_with_though_it_was_dropped_meanwhile(
    make_client: MakeClient,
):
    h: list[Harness] = []
    h.append(make_client(invalidating_then_304(h, None)))
    first = await run(h[0].client.get, "landing/hero")
    second = await run(h[0].client.get, "landing/hero")
    assert h[0].calls[1].headers["if-none-match"] == 'W/"1"'
    assert second == first
    # Answered and stored again, so the next read revalidates rather than starting over.
    await run(h[0].client.get, "landing/hero")
    assert h[0].calls[2].headers["if-none-match"] == 'W/"1"'


async def test_a_lake_304_answers_its_entry_though_a_key_dropped_every_lake_meanwhile(
    make_client: MakeClient,
):
    h: list[Harness] = []
    h.append(make_client(invalidating_then_304(h, "some/key")))
    first = await run(h[0].client.lake, "checkout-errors")
    second = await run(h[0].client.lake, "checkout-errors")
    assert h[0].calls[1].headers["if-none-match"] == 'W/"1"'
    assert second == first


async def test_a_304_restarts_the_entry_s_freshness(make_client: MakeClient):
    now = [0.0]
    h = make_client(revalidating, cache_ttl=60, cache=ResponseCache(1000, lambda: now[0]))
    await run(h.client.get, "landing/hero")
    now[0] = 61
    await run(h.client.get, "landing/hero")
    now[0] = 100
    await run(h.client.get, "landing/hero")
    assert len(h.calls) == 2


async def test_answers_from_the_store_without_a_request_inside_the_ttl(make_client: MakeClient):
    now = [0.0]
    h = make_client(answer, cache_ttl=60, cache=ResponseCache(1000, lambda: now[0]))
    await run(h.client.get, "landing/hero")
    await run(h.client.get, "landing/hero")
    await run(h.client.lake, "checkout-errors")
    await run(h.client.lake, "checkout-errors")
    assert len(h.calls) == 2
    now[0] = 61
    await run(h.client.get, "landing/hero")
    assert len(h.calls) == 3
    assert h.calls[2].headers["if-none-match"] == 'W/"1"'


async def test_search_is_stored_under_its_url(make_client: MakeClient):
    h = make_client(answer, cache_ttl=600)
    await run(h.client.search, "promotion")
    await run(h.client.search, "promotion")
    await run(h.client.search, "promotion", limit=2)
    assert len(h.calls) == 2


@pytest.mark.parametrize("option", [{"at": "2026-03-15T00:00:00.000Z"}, {"preview": "qp_abc.def"}])
async def test_at_and_preview_reads_are_never_stored(
    make_client: MakeClient, option: dict[str, str]
):
    h = make_client(answer, cache_ttl=60)
    await run(h.client.get, "landing/hero", **option)
    await run(h.client.get, "landing/hero", **option)
    await run(h.client.list, "docs/", **option)
    await run(h.client.list, "docs/", **option)
    assert len(h.calls) == 4
    assert all("if-none-match" not in c.headers for c in h.calls)
    # Nor did they leave anything behind for a plain read.
    await run(h.client.get, "landing/hero")
    assert "if-none-match" not in h.calls[4].headers


async def test_preview_is_carried_through_on_meta(make_client: MakeClient):
    preview = {**DOCUMENT, "_meta": {**DOCUMENT["_meta"], "preview": True}}
    h = make_client(lambda request: json_response(preview))
    doc = await run(h.client.get, "landing/hero", preview="qp_abc.def")
    assert doc.meta.preview is True


async def test_cache_none_turns_the_store_off(make_client: MakeClient):
    h = make_client(answer, cache=None, cache_ttl=60)
    await run(h.client.get, "landing/hero")
    await run(h.client.get, "landing/hero")
    assert len(h.calls) == 2
    assert "if-none-match" not in h.calls[1].headers
    h.client.invalidate("landing/hero")
    h.client.invalidate()


async def test_invalidate_a_key_drops_that_document_at_every_locale(make_client: MakeClient):
    h = make_client(answer, cache_ttl=600)
    await run(h.client.get, "landing/hero")
    await run(h.client.get, "landing/hero", locale="de-DE")
    await run(h.client.get, "landing/hero-2")
    h.client.invalidate("landing/hero")
    await run(h.client.get, "landing/hero")
    await run(h.client.get, "landing/hero", locale="de-DE")
    await run(h.client.get, "landing/hero-2")
    assert len(h.calls) == 5
    h.client.invalidate()
    await run(h.client.get, "landing/hero-2")
    assert len(h.calls) == 6


async def test_invalidate_any_key_drops_every_lake(make_client: MakeClient):
    h = make_client(answer, cache_ttl=600)
    await run(h.client.lake, "checkout-errors")
    await run(h.client.lake, "checkout-errors", locale="de-DE")
    await run(h.client.get, "landing/hero")
    h.client.invalidate("common/done")
    await run(h.client.lake, "checkout-errors")
    await run(h.client.lake, "checkout-errors", locale="de-DE")
    await run(h.client.get, "landing/hero")
    assert len(h.calls) == 5
    h.client.invalidate("_lakes/checkout-errors")
    await run(h.client.lake, "checkout-errors")
    assert len(h.calls) == 6
    h.client.invalidate()
    await run(h.client.lake, "checkout-errors")
    assert len(h.calls) == 7


# --- copies ---------------------------------------------------------------------------


async def test_a_returned_document_mutated_by_the_caller_does_not_change_the_next_read(
    make_client: MakeClient,
):
    h = make_client(answer, cache_ttl=600)
    first = await run(h.client.get, "landing/hero")
    first.meta.refs[0]["key"] = "mutated"
    first.meta.refs.append({"path": "extra", "key": "x", "missing": True})
    first.meta.fallbacks.append("mutated")
    first.content["title"] = "mutated"
    first.content["image"]["alt"] = "mutated"
    first.content["image"]["variants"]["widths"].append(1)
    first.content["blocks"][0]["body"] = "mutated"
    second = await run(h.client.get, "landing/hero")
    assert len(h.calls) == 1
    assert second.meta.refs == DOCUMENT["_meta"]["refs"]
    assert second.meta.fallbacks == DOCUMENT["_meta"]["fallbacks"]
    assert second.content["title"] == DOCUMENT["content"]["title"]
    assert second.content["image"]["alt"] == "A hero"
    assert second.content["image"]["variants"]["widths"] == [320, 640, 1200]
    assert second.content["blocks"][0]["body"] == DOCUMENT["content"]["blocks"][0]["body"]


async def test_a_document_is_not_shared_across_a_304_either(make_client: MakeClient):
    h = make_client(revalidating)
    first = await run(h.client.get, "landing/hero")
    first.meta.refs[0]["key"] = "mutated"
    first.content["blocks"][0]["body"] = "mutated"
    second = await run(h.client.get, "landing/hero")
    second.content["image"]["alt"] = "mutated again"
    third = await run(h.client.get, "landing/hero")
    assert len(h.calls) == 3
    assert third.meta.refs == DOCUMENT["_meta"]["refs"]
    assert third.content["blocks"][0]["body"] == DOCUMENT["content"]["blocks"][0]["body"]
    assert third.content["image"]["alt"] == "A hero"


async def test_a_returned_listing_search_and_lake_mutated_do_not_change_the_next_read(
    make_client: MakeClient,
):
    h = make_client(answer, cache_ttl=600)
    listing = await run(h.client.list, "docs/")
    listing.items[0].tags.append("mutated")
    listing.items.clear()
    (await run(h.client.search, "promotion")).hits.clear()
    lake = await run(h.client.lake, "checkout-errors")
    lake.fields["done"] = "mutated"
    lake.fields["banner"]["title"] = "mutated"
    del lake.meta.fields["done"]
    relisted = await run(h.client.list, "docs/")
    assert len(relisted.items) == 3
    assert relisted.items[0].tags == ["start"]
    assert len((await run(h.client.search, "promotion")).hits) == 1
    again = await run(h.client.lake, "checkout-errors")
    assert again.fields["done"] == LAKE["fields"]["done"]
    assert again.fields["banner"]["title"] == LAKE["fields"]["banner"]["title"]
    assert again.meta.fields["done"].key == "common/done"
    assert len(h.calls) == 3


async def test_a_returned_tree_mutated_does_not_change_the_next_read(make_client: MakeClient):
    h = make_client(answer, cache_ttl=600)
    tree = await run(h.client.tree, "docs/")
    tree.items[0].tags.append("mutated")
    tree.items.clear()
    after = await run(h.client.list, "docs/", depth=10)
    assert len(h.calls) == 1
    assert len(after.items) == 3
    assert after.items[0].tags == ["start"]


# --- retries --------------------------------------------------------------------------


async def test_a_429_then_200_is_retried_once_waiting_the_retry_after(make_client: MakeClient):
    h = make_client(
        sequence(
            json_response({"error": "rate_limited"}, 429, {"retry-after": "2"}),
            json_response(DOCUMENT),
        )
    )
    doc = await run(h.client.get, "landing/hero")
    assert doc.key == "landing/hero"
    assert len(h.calls) == 2
    assert h.sleeps == [2.0]


async def test_a_503_three_times_with_two_attempts_raises(make_client: MakeClient):
    h = make_client(lambda request: json_response({"error": "unavailable"}, 503), retry_attempts=2)
    with pytest.raises(QuilletError) as err:
        await run(h.client.get, "landing/hero")
    assert err.value.status == 503
    assert err.value.code == "unavailable"
    assert len(h.calls) == 3
    assert h.sleeps == [0.25, 0.5]


async def test_a_429_past_the_attempts_raises_rate_limited(make_client: MakeClient):
    h = make_client(
        lambda request: json_response({"error": "rate_limited"}, 429, {"retry-after": "0"}),
        retry_attempts=1,
    )
    with pytest.raises(RateLimitedError):
        await run(h.client.lake, "checkout-errors")
    assert len(h.calls) == 2


async def test_a_404_is_not_retried(make_client: MakeClient):
    h = make_client(lambda request: json_response({"error": "not_found", "message": "No."}, 404))
    with pytest.raises(NotFoundError):
        await run(h.client.get, "landing/hero")
    assert len(h.calls) == 1
    assert h.sleeps == []


# --- errors ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "cls"),
    [
        (404, NotFoundError),
        (401, UnauthorizedError),
        (403, UnauthorizedError),
        (429, RateLimitedError),
        (500, QuilletError),
        (422, QuilletError),
    ],
)
async def test_each_error_class_by_status_with_the_secret_redacted(
    make_client: MakeClient, status: int, cls: type[QuilletError]
):
    envelope = {"error": "oops", "message": f"Key {SECRET} bad", "hint": {"key": SECRET}}
    h = make_client(lambda request: json_response(envelope, status), retry_attempts=0)
    with pytest.raises(cls) as err:
        await run(h.client.get, "landing/hero")
    assert type(err.value) is cls
    assert err.value.status == status
    assert err.value.code == "oops"
    assert str(err.value) == "Key [redacted] bad"
    assert SECRET not in str(err.value)
    assert SECRET not in repr(err.value.details)


async def test_a_200_that_is_not_json_is_an_invalid_response(make_client: MakeClient):
    h = make_client(lambda request: httpx.Response(200, content=b"<html>"))
    with pytest.raises(QuilletError) as err:
        await run(h.client.get, "landing/hero")
    assert err.value.code == "invalid_response"
    assert err.value.status == 200


MALFORMED = [
    ("get", "landing/hero", {}),
    ("get", "landing/hero", {**DOCUMENT, "_meta": "not an object"}),
    ("list", "docs/", {}),
    ("list", "docs/", {**LISTING, "items": 5}),
    ("search", "promotion", {}),
    ("search", "promotion", {**RESULTS, "hits": None}),
    ("lake", "checkout-errors", {}),
    ("lake", "checkout-errors", {**LAKE, "_meta": {**LAKE["_meta"], "fields": []}}),
    ("tree", "docs/", {}),
    ("walk", "docs/", {"items": [{"key": "docs/intro"}]}),
]


async def read(client: Quillet | AsyncQuillet, method: str, arg: str) -> Any:
    if method == "walk":
        return await collect(client.walk(arg))
    return await run(getattr(client, method), arg)


@pytest.mark.parametrize(("method", "arg", "body"), MALFORMED)
async def test_a_200_of_the_wrong_shape_is_an_invalid_response(
    make_client: MakeClient, method: str, arg: str, body: dict[str, Any]
):
    h = make_client(lambda request: json_response(body, headers=ETAG))
    with pytest.raises(QuilletError) as err:
        await read(h.client, method, arg)
    assert type(err.value) is QuilletError
    assert (err.value.status, err.value.code) == (200, "invalid_response")
    assert "not an object" not in str(err.value)


@pytest.mark.parametrize(("method", "arg", "body"), MALFORMED)
async def test_a_wrongly_shaped_answer_is_not_stored(
    make_client: MakeClient, method: str, arg: str, body: dict[str, Any]
):
    answers = iter([json_response(body, headers=ETAG)])
    h = make_client(lambda request: next(answers, None) or answer(request), cache_ttl=60)
    with pytest.raises(QuilletError):
        await read(h.client, method, arg)
    first = len(h.calls)
    await read(h.client, method, arg)
    # Asked again, unconditionally: nothing of the bad answer was kept.
    assert len(h.calls) > first
    assert "if-none-match" not in h.calls[first].headers
    # The good answer is stored as usual.
    again = len(h.calls)
    await read(h.client, method, arg)
    assert len(h.calls) == again


async def test_an_error_that_is_not_json_keeps_its_status_code(make_client: MakeClient):
    h = make_client(lambda request: httpx.Response(502, content=b"<html>"))
    with pytest.raises(QuilletError) as err:
        await run(h.client.get, "landing/hero")
    assert err.value.code == "http_502"
    assert err.value.status == 502


async def test_a_304_with_nothing_stored_is_an_error(make_client: MakeClient):
    h = make_client(lambda request: httpx.Response(304), cache=None)
    with pytest.raises(QuilletError) as err:
        await run(h.client.get, "landing/hero")
    assert err.value.code == "http_304"


@pytest.mark.parametrize("exc", [httpx.ReadTimeout, httpx.ConnectError, httpx.DecodingError])
async def test_a_request_failure_is_a_network_error_naming_only_the_origin(
    make_client: MakeClient, exc: type[httpx.RequestError]
):
    def fail(request: httpx.Request) -> httpx.Response:
        raise exc(f"failed for {request.url}", request=request)

    h = make_client(fail)
    with pytest.raises(NetworkError) as err:
        await run(h.client.get, "landing/hero")
    assert str(err.value) == "Could not reach https://cms.example.com"
    assert err.value.code == "network"
    assert isinstance(err.value.__cause__, exc)
    assert len(h.calls) == 1


# --- shaping --------------------------------------------------------------------------


async def test_assets_in_content_are_converted(make_client: MakeClient):
    h = make_client(answer)
    doc = await run(h.client.get, "landing/hero")
    assert doc.content["brochure"]["url"] == f"/media/{PRIVATE_ID}"
    assert doc.content["brochure"]["originUrl"] == DOCUMENT["content"]["brochure"]["url"]
    assert doc.content["image"]["url"] == DOCUMENT["content"]["image"]["url"]
    assert doc.content["secret"]["url"] is None


async def test_assets_in_lake_fields_are_converted_and_meta_kept(make_client: MakeClient):
    h = make_client(answer, assets={"proxy_public": True})
    lake = await run(h.client.lake, "checkout-errors")
    assert lake.fields["banner"]["image"]["url"] == f"/media/{PUBLIC_ID}"
    assert lake.fields["banner"]["image"]["originUrl"] == LAKE["fields"]["banner"]["image"]["url"]
    assert lake.fields["expired"] is None
    assert list(lake.fields) == ["done", "cardDeclined", "banner", "expired"]
    assert lake.meta.version == 7
    assert lake.meta.fields["expired"].missing is True


async def test_a_nested_lake_converts_an_asset_under_groups(make_client: MakeClient):
    h = make_client(nested, assets={"proxy_public": True})
    lake = await run(h.client.lake, "site")
    image = lake.fields["page"]["home"]["hero"]["image"]
    assert image["url"] == f"/media/{PUBLIC_ID}"
    assert image["originUrl"] == LAKE_NESTED["fields"]["page"]["home"]["hero"]["image"]["url"]
    assert lake.fields["errors"]["expired"] is None
    assert lake.meta.fields["errors.expired"].missing is True


async def test_vars_are_applied_after_the_store(make_client: MakeClient):
    h = make_client(answer, cache_ttl=60)
    a = await run(h.client.get, "landing/hero", vars={"user": {"name": "Iegor"}})
    b = await run(h.client.get, "landing/hero", vars={"user": {"name": "Ada"}})
    c = await run(h.client.get, "landing/hero")
    assert len(h.calls) == 1
    assert a.content["title"] == "Hallo Iegor"
    assert b.content["title"] == "Hallo Ada"
    assert c.content["title"] == "Hallo {{ user.name }}"
    assert a.content["brochure"]["url"] == f"/media/{PRIVATE_ID}"


async def test_get_honours_missing(make_client: MakeClient):
    h = make_client(answer)
    with pytest.raises(MissingVariableError) as err:
        await run(h.client.get, "landing/hero", vars={}, missing="throw")
    assert err.value.key == "landing/hero"
    emptied = await run(h.client.get, "landing/hero", vars={}, missing="empty")
    assert emptied.content["title"] == "Hallo "


async def test_lake_vars_are_applied_after_the_store(make_client: MakeClient):
    h = make_client(answer, cache_ttl=60, assets={"proxy_public": True})
    a = await run(h.client.lake, "checkout-errors", vars={"user": {"name": "Iegor"}})
    b = await run(h.client.lake, "checkout-errors", vars={"user": {"name": "Ada"}})
    c = await run(h.client.lake, "checkout-errors")
    assert len(h.calls) == 1
    assert a.fields["done"] == "Готово, Iegor"
    assert a.fields["banner"]["title"] == "Hi Iegor"
    assert a.fields["banner"]["image"]["url"] == f"/media/{PUBLIC_ID}"
    assert a.fields["expired"] is None
    assert b.fields["done"] == "Готово, Ada"
    assert c.fields["done"] == "Готово, {{ user.name }}"


async def test_a_missing_lake_variable_names_the_lake_and_the_path(make_client: MakeClient):
    h = make_client(answer)
    with pytest.raises(MissingVariableError) as err:
        await run(h.client.lake, "checkout-errors", vars={}, missing="throw")
    assert (err.value.variable, err.value.key, err.value.path) == (
        "user.name",
        "_lakes/checkout-errors",
        "done",
    )
    emptied = await run(h.client.lake, "checkout-errors", vars={}, missing="empty")
    assert emptied.fields["done"] == "Готово, "


async def test_nested_lake_vars_reach_every_depth_after_the_store(make_client: MakeClient):
    h = make_client(nested, cache_ttl=60, assets={"proxy_public": True})
    a = await run(h.client.lake, "site", vars={"user": {"name": "Iegor"}})
    b = await run(h.client.lake, "site")
    assert len(h.calls) == 1
    assert a.fields["errors"]["card-declined"] == "Картку відхилено, Iegor"
    assert a.fields["page"]["home"]["hero"]["title"] == "Hi Iegor"
    assert a.fields["errors"]["expired"] is None
    assert a.fields["constructor"]["toString"] == "Готово"
    assert a.fields["page"]["home"]["hero"]["image"]["url"] == f"/media/{PUBLIC_ID}"
    assert b.fields["errors"]["card-declined"] == "Картку відхилено, {{ user.name }}"


async def test_a_missing_variable_in_a_nested_lake_names_its_full_path(make_client: MakeClient):
    h = make_client(nested)
    with pytest.raises(MissingVariableError) as err:
        await run(h.client.lake, "site", vars={}, missing="throw")
    assert (err.value.variable, err.value.key, err.value.path) == (
        "user.name",
        "_lakes/site",
        "errors.card-declined",
    )
    emptied = await run(h.client.lake, "site", vars={}, missing="empty")
    assert emptied.fields["page"]["home"]["hero"]["title"] == "Hi "


async def test_a_nested_branch_mutated_does_not_change_the_next_read(make_client: MakeClient):
    h = make_client(nested, cache_ttl=600)
    first = await run(h.client.lake, "site")
    first.fields["errors"]["card-declined"] = "mutated"
    first.fields["page"]["home"]["hero"]["title"] = "mutated"
    del first.meta.fields["errors.card-declined"]
    again = await run(h.client.lake, "site")
    assert len(h.calls) == 1
    assert (
        again.fields["errors"]["card-declined"] == LAKE_NESTED["fields"]["errors"]["card-declined"]
    )
    assert again.fields["page"]["home"]["hero"]["title"] == "Hi {{ user.name }}"
    assert again.meta.fields["errors.card-declined"].key == "errors/card-declined"


# --- tree -----------------------------------------------------------------------------


async def test_tree_nests_the_listing(make_client: MakeClient):
    h = make_client(answer)
    tree = await run(h.client.tree, "docs/")
    assert (tree.path, tree.title) == ("docs", "Docs")
    assert [c.path for c in tree.children] == ["docs/reference", "docs/guides"]


async def test_tree_asks_for_every_level_unless_told_a_depth(make_client: MakeClient):
    h = make_client(answer)
    await run(h.client.tree, "docs/")
    await run(h.client.tree, "docs/", depth=2, tags=["a"], locale="de-DE")
    assert h.calls[0].url.params["depth"] == "10"
    assert str(h.calls[1].url) == f"{BASE}/list?prefix=docs%2F&locale=de-DE&depth=2&tags=a"


DEEP = "docs/a/b/c/d/e/f/g/h/i/j/"


def deep_listing(request: httpx.Request) -> httpx.Response:
    if request.url.params.get("prefix") == DEEP:
        return json_response(
            {
                **LISTING,
                "prefix": DEEP,
                "folder": {"title": "J", "description": None, "order": None},
                "folders": [],
                "items": [{**LISTING["items"][0], "key": f"{DEEP}k"}],
            }
        )
    return json_response(
        {
            **LISTING,
            "folders": [{"title": None, "description": None, "order": None, "path": DEEP}],
            "items": [],
        }
    )


async def test_tree_lists_a_folder_ten_levels_down_in_turn(make_client: MakeClient):
    h = make_client(deep_listing)
    tree = await run(h.client.tree, "docs/")
    assert [c.url.params.get("prefix") for c in h.calls] == ["docs/", DEEP]
    node = tree
    for segment in "abcdefghij":
        node = node.children[0]
        assert node.path.endswith(f"/{segment}")
    assert node.title == "J"
    assert [i.key for i in node.items] == [f"{DEEP}k"]


async def test_tree_told_a_depth_lists_once(make_client: MakeClient):
    h = make_client(deep_listing)
    await run(h.client.tree, "docs/", depth=10)
    assert len(h.calls) == 1


# --- assets helpers, stream, lifecycle ------------------------------------------------


async def test_asset_helpers(make_client: MakeClient):
    h = make_client(answer)
    doc = await run(h.client.get, "landing/hero")
    image = doc.content["image"]
    assert h.client.assets.url(image, w=640, f="webp") == f"{image['url']}?w=640&f=webp"
    brochure = DOCUMENT["content"]["brochure"]
    assert h.client.assets.signed_url(doc.content["brochure"]) == brochure["url"]
    assert h.client.assets.srcset(image, [320]) == f"{image['url']}?w=320 320w"
    ref = {"id": PUBLIC_ID, "path": f"/d/v1/site-prod/assets/{PUBLIC_ID}"}
    assert h.client.assets.resolve_markdown_url(ref) == f"{API}{ref['path']}"
    proxied = make_client(answer, assets={"proxy_public": True})
    assert proxied.client.assets.resolve_markdown_url(ref) == f"/media/{PUBLIC_ID}"
    signed = make_client(answer, assets={"mode": "signed", "proxy_public": True})
    assert signed.client.assets.resolve_markdown_url(ref) == f"{API}{ref['path']}"


async def test_stream_adds_no_auth_and_follows_no_redirect(make_client: MakeClient):
    h = make_client(
        lambda request: httpx.Response(302, headers={"location": f"{API}/elsewhere"}),
    )
    url = f"{API}/d/v1/site/assets/{PUBLIC_ID}"
    async with streamed(h.client, "GET", url, {"range": "bytes=0-1"}) as response:
        assert response.status_code == 302
    assert len(h.calls) == 1
    assert h.calls[0].headers["range"] == "bytes=0-1"
    assert "authorization" not in h.calls[0].headers


async def test_reads_follow_no_redirect(make_client: MakeClient):
    h = make_client(lambda request: httpx.Response(301, headers={"location": f"{API}/x"}))
    with pytest.raises(QuilletError) as err:
        await run(h.client.get, "landing/hero")
    assert err.value.status == 301
    assert len(h.calls) == 1


async def test_config_is_exposed_without_the_secret_in_its_repr(make_client: MakeClient):
    h = make_client(answer)
    assert h.client.config.key_secret == SECRET
    assert SECRET not in repr(h.client.config)
    assert SECRET not in repr(h.client)


def settings(tmp_path: Path) -> dict[str, Any]:
    return {
        "api_url": API,
        "project": "site",
        "env": "prod",
        "key_id": "app_1",
        "key_secret": SECRET,
        "cwd": tmp_path,
        "environ": {},
    }


@asynccontextmanager
async def opened(flavour: str, **kwargs: Any) -> AsyncIterator[Quillet | AsyncQuillet]:
    """`with Quillet(...)` or `async with AsyncQuillet(...)`, whichever `flavour` names."""
    if flavour == "sync":
        with Quillet(**kwargs) as q:
            yield q
    else:
        async with AsyncQuillet(**kwargs) as aq:
            yield aq


async def test_a_client_closes_the_http_client_it_made(tmp_path: Path, flavour: str):
    async with opened(flavour, **settings(tmp_path), cache_ttl=5) as q:
        assert q.config.cache_ttl == 5
        http = q._http  # pyright: ignore[reportPrivateUsage]
        assert not http.is_closed
    assert http.is_closed


async def test_a_client_leaves_a_handed_in_http_client_open(tmp_path: Path, flavour: str):
    transport = httpx.MockTransport(answer)
    http = (
        httpx.Client(transport=transport)
        if flavour == "sync"
        else httpx.AsyncClient(transport=transport)
    )
    async with opened(flavour, **settings(tmp_path), http_client=http) as q:
        assert (await run(q.get, "landing/hero")).key == "landing/hero"
    assert not http.is_closed
    await close(http)


# --- threads (sync only) --------------------------------------------------------------


@pytest.mark.parametrize("flavour", ["sync"])
@pytest.mark.usefixtures("anyio_backend")  # `make_client` is an async fixture
def test_sync_one_client_read_from_many_threads(make_client: MakeClient):
    cache = ResponseCache()
    h = make_client(revalidating, cache=cache)
    keys = [f"docs/page-{i}" for i in range(5)]
    errors: list[BaseException] = []

    def reader(n: int) -> None:
        try:
            for i in range(50):
                key = keys[(n + i) % len(keys)]
                assert h.client.get(key).key == key
        except BaseException as exc:  # recorded for the main thread
            errors.append(exc)

    threads = [threading.Thread(target=reader, args=(n,)) for n in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(cache) == 5
    assert len(h.calls) == 16 * 50


@pytest.mark.parametrize(("method", "arg"), [("get", "landing/hero"), ("lake", "checkout-errors")])
async def test_a_missing_variable_still_stores_the_answer(
    make_client: MakeClient, method: str, arg: str
):
    h = make_client(answer, cache_ttl=60)
    with pytest.raises(MissingVariableError):
        await run(getattr(h.client, method), arg, vars={}, missing="throw")
    await run(getattr(h.client, method), arg)
    assert len(h.calls) == 1


def test_a_begun_read_s_repr_leaves_out_the_credentials(tmp_path: Path):
    from quilletcms._core.engine import Engine

    config = load_config(
        api_url=API,
        project="site",
        env="prod",
        key_id="app_1",
        key_secret=SECRET,
        cwd=tmp_path,
        environ={},
    )
    read = Engine(config).begin(f"{BASE}/content/landing/hero", True)
    assert read.headers["Authorization"].startswith("Basic ")
    shown = repr(read)
    token = base64.b64encode(f"app_1:{SECRET}".encode()).decode()
    for hidden in ("app_1", SECRET, token, "Authorization"):
        assert hidden not in shown


@pytest.mark.parametrize("method", ["list", "search", "walk", "tree"])
async def test_a_string_of_tags_is_one_tag(make_client: MakeClient, method: str):
    h = make_client(answer)
    arg = "promotion" if method == "search" else "docs/"
    if method == "walk":
        await collect(h.client.walk(arg, tags="guide", depth=1))
    else:
        await run(getattr(h.client, method), arg, tags="guide")
    tagged = [c.url.params.get("tags") for c in h.calls if "/content/" not in c.url.path]
    assert tagged and all(tag == "guide" for tag in tagged)
