import asyncio
import gc
import logging
import threading
import time
import warnings
from typing import Any
from urllib.parse import unquote

import httpx
import pytest

from quilletcms import AsyncQuillet, NotFoundError, QuilletError, WalkEntry
from tests.conftest import MakeClient, collect, take_one
from tests.helpers import fixture, json_response

pytestmark = pytest.mark.anyio

DOCUMENT = fixture("document.json")
LISTING = fixture("listing.json")
KEYS = ["docs/intro", "docs/guides/start", "docs/reference/api"]
DEEP = "docs/a/b/c/d/e/f/g/h/i/j/"


def key_of(request: httpx.Request) -> str:
    return unquote(request.url.path.split("/content/")[1])


def is_list(request: httpx.Request) -> bool:
    return request.url.path.endswith("/list")


def key_of_or_none(request: httpx.Request) -> str | None:
    return None if is_list(request) else key_of(request)


def doc_for(key: str) -> dict[str, Any]:
    return {**DOCUMENT, "key": key}


def listing_of(count: int) -> dict[str, Any]:
    item = LISTING["items"][0]
    return {**LISTING, "items": [{**item, "key": f"docs/page-{i}"} for i in range(count)]}


def plain(request: httpx.Request) -> httpx.Response:
    if is_list(request):
        return json_response(LISTING)
    return json_response(doc_for(key_of(request)))


def plain_of(count: int):
    """`plain`, over a listing of `count` pages."""

    def handler(request: httpx.Request) -> httpx.Response:
        if is_list(request):
            return json_response(listing_of(count))
        return json_response(doc_for(key_of(request)))

    return handler


def keys(entries: list[WalkEntry]) -> list[str]:
    return [e.item.key for e in entries]


async def test_yields_every_item_with_its_document_in_listing_order(make_client: MakeClient):
    # The first document answers last and the last answers first.
    delays = {"docs/intro": 0.06, "docs/guides/start": 0.03, "docs/reference/api": 0.0}
    h = make_client(
        plain, latency=lambda request: 0 if is_list(request) else delays[key_of(request)]
    )
    entries = await collect(h.client.walk("docs/", concurrency=3))
    assert keys(entries) == KEYS
    assert all(e.document.key == e.item.key for e in entries)


async def test_never_more_than_concurrency_requests_in_flight(make_client: MakeClient):
    def handler(request: httpx.Request) -> httpx.Response:
        if is_list(request):
            return json_response(listing_of(12))
        return json_response(doc_for(key_of(request)))

    h = make_client(handler, latency=lambda request: 0.01)
    entries = await collect(h.client.walk("docs/", concurrency=2))
    assert keys(entries) == [f"docs/page-{i}" for i in range(12)]
    assert h.peak <= 2


async def test_a_concurrency_below_one_still_walks(make_client: MakeClient):
    h = make_client(plain)
    assert keys(await collect(h.client.walk("docs/", concurrency=0))) == KEYS


async def test_an_error_surfaces_at_its_own_entry(make_client: MakeClient):
    def handler(request: httpx.Request) -> httpx.Response:
        if is_list(request):
            return json_response(LISTING)
        if "guides" in request.url.path:
            return json_response({"error": "not_found", "message": "gone"}, 404)
        return json_response(doc_for(key_of(request)))

    h = make_client(handler)
    seen: list[WalkEntry] = []
    with pytest.raises(NotFoundError):
        await collect(h.client.walk("docs/"), into=seen)
    assert keys(seen) == ["docs/intro"]


async def test_a_bad_prefix_is_refused_with_zero_requests(make_client: MakeClient):
    h = make_client(plain)
    with pytest.raises(QuilletError) as err:
        await collect(h.client.walk("docs"))
    assert err.value.code == "invalid_prefix"
    assert h.calls == []


def deep(request: httpx.Request) -> httpx.Response:
    if not is_list(request):
        return json_response(doc_for(key_of(request)))
    if request.url.params.get("prefix") == DEEP:
        return json_response(
            {
                **LISTING,
                "prefix": DEEP,
                "folders": [],
                "items": [{**LISTING["items"][0], "key": f"{DEEP}k"}],
            }
        )
    # The CMS reports a folder at the depth limit and drops the items under it.
    return json_response(
        {
            **LISTING,
            "folders": [{"title": None, "description": None, "order": None, "path": DEEP}],
            "items": [LISTING["items"][0]],
        }
    )


def listed(calls: list[httpx.Request]) -> list[str | None]:
    return [c.url.params.get("prefix") for c in calls if is_list(c)]


async def test_an_unbounded_walk_follows_a_folder_ten_levels_down(make_client: MakeClient):
    h = make_client(deep)
    entries = await collect(h.client.walk("docs/"))
    assert keys(entries) == ["docs/intro", f"{DEEP}k"]
    assert listed(h.calls) == ["docs/", DEEP]
    assert [c.url.params.get("depth") for c in h.calls if is_list(c)] == ["10", "10"]


async def test_a_walk_told_a_depth_lists_once(make_client: MakeClient):
    h = make_client(deep)
    entries = await collect(h.client.walk("docs/", depth=2))
    assert keys(entries) == ["docs/intro"]
    assert listed(h.calls) == ["docs/"]
    assert h.calls[0].url.params["depth"] == "2"


async def test_list_options_and_refs_reach_every_request(make_client: MakeClient):
    h = make_client(plain, cache_ttl=60)
    await collect(h.client.walk("docs/", preview="qp_abc.def", locale="de-DE", tags=["a"], refs=1))
    assert len(h.calls) == 4
    assert all(c.url.params["preview"] == "qp_abc.def" for c in h.calls)
    assert all(c.url.params["locale"] == "de-DE" for c in h.calls)
    assert h.calls[0].url.params["tags"] == "a"
    assert all(c.url.params["refs"] == "1" for c in h.calls if not is_list(c))


async def test_vars_are_applied_to_every_document(make_client: MakeClient):
    h = make_client(plain)
    entries = await collect(h.client.walk("docs/", vars={"user": {"name": "X"}}))
    assert [e.document.content["title"] for e in entries] == ["Hallo X"] * 3
    missing = await collect(h.client.walk("docs/", vars={}, missing="empty"))
    assert [e.document.content["title"] for e in missing] == ["Hallo "] * 3


async def test_breaking_out_of_a_walk_leaves_no_threads_or_tasks(make_client: MakeClient):
    h = make_client(plain_of(10), latency=lambda request: 0 if is_list(request) else 0.2)
    threads = threading.active_count()
    tasks = asyncio.all_tasks()
    walk = h.client.walk("docs/", concurrency=3)
    first = await take_one(walk)
    del walk
    gc.collect()
    # An async generator dropped unclosed is closed by a task the loop starts for it:
    # a few turns of the loop, far short of a document's latency, see it through.
    for _ in range(10):
        await asyncio.sleep(0)
    assert first.item.key == "docs/page-0"
    assert threading.active_count() == threads
    assert asyncio.all_tasks() == tasks


# --- abandoning a walk (sync only) ----------------------------------------------------


@pytest.mark.parametrize("flavour", ["sync"])
@pytest.mark.parametrize("fail_later", [False, True])
@pytest.mark.usefixtures("anyio_backend")  # `make_client` is an async fixture
def test_sync_closing_after_one_entry_leaves_no_threads_or_warnings(
    make_client: MakeClient, fail_later: bool
):
    def handler(request: httpx.Request) -> httpx.Response:
        if is_list(request):
            return json_response(listing_of(10))
        if fail_later and key_of(request) != "docs/page-0":
            return json_response({"error": "not_found"}, 404)
        time.sleep(0.01)
        return json_response(doc_for(key_of(request)))

    h = make_client(handler)
    before = threading.active_count()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        walk = h.client.walk("docs/", concurrency=3)
        first = next(walk)
        walk.close()
    assert first.item.key == "docs/page-0"
    assert threading.active_count() == before
    assert caught == []
    # Nothing past the first entry and the ones already started was fetched.
    assert len([c for c in h.calls if not is_list(c)]) <= 4


# --- abandoning a walk (async only) ---------------------------------------------------


@pytest.mark.parametrize("flavour", ["async"])
@pytest.mark.parametrize("fail_later", [False, True])
async def test_async_closing_after_one_entry_leaves_no_tasks_or_unretrieved_errors(
    make_client: MakeClient, fail_later: bool, caplog: pytest.LogCaptureFixture
):
    def handler(request: httpx.Request) -> httpx.Response:
        if is_list(request):
            return json_response(listing_of(10))
        if fail_later and key_of(request) != "docs/page-0":
            return json_response({"error": "not_found"}, 404)
        return json_response(doc_for(key_of(request)))

    # The first document answers last, so the failures are in before it is taken.
    h = make_client(
        handler, latency=lambda request: 0.01 if key_of_or_none(request) == "docs/page-0" else 0
    )
    assert isinstance(h.client, AsyncQuillet)
    # The test's own task, and the task anyio's runner holds it from.
    before = asyncio.all_tasks()
    assert asyncio.current_task() in before
    # anyio's runner keeps the loop's error reports to itself; asyncio's default
    # handler logs them, as it would in an application.
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda loop, context: loop.default_exception_handler(context))
    try:
        with caplog.at_level(logging.ERROR, logger="asyncio"):
            walk = h.client.walk("docs/", concurrency=3)
            first = await anext(walk)
            assert len(asyncio.all_tasks()) > len(before)
            await walk.aclose()
            assert asyncio.all_tasks() == before
            gc.collect()
            await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous)
    assert first.item.key == "docs/page-0"
    assert not [r for r in caplog.records if "never retrieved" in r.getMessage()]
    # The first three were answered; the fourth, started as the first was taken, was
    # cancelled before it could send.
    assert len([c for c in h.calls if not is_list(c)]) == 3


@pytest.mark.parametrize("flavour", ["async"])
async def test_async_a_document_failure_leaves_no_tasks(make_client: MakeClient):
    def handler(request: httpx.Request) -> httpx.Response:
        if is_list(request):
            return json_response(listing_of(10))
        if key_of(request) == "docs/page-1":
            return json_response({"error": "not_found"}, 404)
        return json_response(doc_for(key_of(request)))

    # Every other document is still in flight when the failure is taken.
    h = make_client(
        handler,
        latency=lambda request: (
            0 if key_of_or_none(request) in (None, "docs/page-0", "docs/page-1") else 0.05
        ),
    )
    before = asyncio.all_tasks()
    seen: list[WalkEntry] = []
    with pytest.raises(NotFoundError):
        await collect(h.client.walk("docs/", concurrency=4), into=seen)
    assert keys(seen) == ["docs/page-0"]
    assert asyncio.all_tasks() == before
