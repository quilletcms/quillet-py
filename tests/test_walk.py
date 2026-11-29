import threading
import time
import warnings
from typing import Any
from urllib.parse import unquote

import httpx
import pytest

from quilletcms import NotFoundError, QuilletError, WalkEntry
from tests.conftest import MakeClient, collect
from tests.helpers import fixture, json_response

DOCUMENT = fixture("document.json")
LISTING = fixture("listing.json")
KEYS = ["docs/intro", "docs/guides/start", "docs/reference/api"]
DEEP = "docs/a/b/c/d/e/f/g/h/i/j/"


def key_of(request: httpx.Request) -> str:
    return unquote(request.url.path.split("/content/")[1])


def is_list(request: httpx.Request) -> bool:
    return request.url.path.endswith("/list")


def doc_for(key: str) -> dict[str, Any]:
    return {**DOCUMENT, "key": key}


def listing_of(count: int) -> dict[str, Any]:
    item = LISTING["items"][0]
    return {**LISTING, "items": [{**item, "key": f"docs/page-{i}"} for i in range(count)]}


def plain(request: httpx.Request) -> httpx.Response:
    if is_list(request):
        return json_response(LISTING)
    return json_response(doc_for(key_of(request)))


def keys(entries: list[WalkEntry]) -> list[str]:
    return [e.item.key for e in entries]


def test_yields_every_item_with_its_document_in_listing_order(make_client: MakeClient):
    # The first document answers last and the last answers first.
    delays = {"docs/intro": 0.06, "docs/guides/start": 0.03, "docs/reference/api": 0.0}

    def handler(request: httpx.Request) -> httpx.Response:
        if is_list(request):
            return json_response(LISTING)
        time.sleep(delays[key_of(request)])
        return json_response(doc_for(key_of(request)))

    h = make_client(handler)
    entries = collect(h.client.walk("docs/", concurrency=3))
    assert keys(entries) == KEYS
    assert all(e.document.key == e.item.key for e in entries)


def test_never_more_than_concurrency_requests_in_flight(make_client: MakeClient):
    lock = threading.Lock()
    state = {"in_flight": 0, "peak": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if is_list(request):
            return json_response(listing_of(12))
        with lock:
            state["in_flight"] += 1
            state["peak"] = max(state["peak"], state["in_flight"])
        time.sleep(0.01)
        with lock:
            state["in_flight"] -= 1
        return json_response(doc_for(key_of(request)))

    h = make_client(handler)
    entries = collect(h.client.walk("docs/", concurrency=2))
    assert keys(entries) == [f"docs/page-{i}" for i in range(12)]
    assert state["peak"] <= 2


def test_a_concurrency_below_one_still_walks(make_client: MakeClient):
    h = make_client(plain)
    assert keys(collect(h.client.walk("docs/", concurrency=0))) == KEYS


def test_an_error_surfaces_at_its_own_entry(make_client: MakeClient):
    def handler(request: httpx.Request) -> httpx.Response:
        if is_list(request):
            return json_response(LISTING)
        if "guides" in request.url.path:
            return json_response({"error": "not_found", "message": "gone"}, 404)
        return json_response(doc_for(key_of(request)))

    h = make_client(handler)
    seen: list[WalkEntry] = []
    with pytest.raises(NotFoundError):
        collect(h.client.walk("docs/"), into=seen)
    assert keys(seen) == ["docs/intro"]


def test_a_bad_prefix_is_refused_with_zero_requests(make_client: MakeClient):
    h = make_client(plain)
    with pytest.raises(QuilletError) as err:
        collect(h.client.walk("docs"))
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


def test_an_unbounded_walk_follows_a_folder_ten_levels_down(make_client: MakeClient):
    h = make_client(deep)
    entries = collect(h.client.walk("docs/"))
    assert keys(entries) == ["docs/intro", f"{DEEP}k"]
    assert listed(h.calls) == ["docs/", DEEP]
    assert [c.url.params.get("depth") for c in h.calls if is_list(c)] == ["10", "10"]


def test_a_walk_told_a_depth_lists_once(make_client: MakeClient):
    h = make_client(deep)
    entries = collect(h.client.walk("docs/", depth=2))
    assert keys(entries) == ["docs/intro"]
    assert listed(h.calls) == ["docs/"]
    assert h.calls[0].url.params["depth"] == "2"


def test_list_options_and_refs_reach_every_request(make_client: MakeClient):
    h = make_client(plain, cache_ttl=60)
    collect(h.client.walk("docs/", preview="qp_abc.def", locale="de-DE", tags=["a"], refs=1))
    assert len(h.calls) == 4
    assert all(c.url.params["preview"] == "qp_abc.def" for c in h.calls)
    assert all(c.url.params["locale"] == "de-DE" for c in h.calls)
    assert h.calls[0].url.params["tags"] == "a"
    assert all(c.url.params["refs"] == "1" for c in h.calls if not is_list(c))


def test_vars_are_applied_to_every_document(make_client: MakeClient):
    h = make_client(plain)
    entries = collect(h.client.walk("docs/", vars={"user": {"name": "X"}}))
    assert [e.document.content["title"] for e in entries] == ["Hallo X"] * 3
    missing = collect(h.client.walk("docs/", vars={}, missing="empty"))
    assert [e.document.content["title"] for e in missing] == ["Hallo "] * 3


# --- abandoning a walk (sync only) ----------------------------------------------------


@pytest.mark.parametrize("fail_later", [False, True])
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
        walk.close()  # pyright: ignore[reportAttributeAccessIssue]
    assert first.item.key == "docs/page-0"
    assert threading.active_count() == before
    assert caught == []
    # Nothing past the first entry and the ones already started was fetched.
    assert len([c for c in h.calls if not is_list(c)]) <= 4
