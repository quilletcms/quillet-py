"""The request timeout and the outage fallback: the last good copy, the snapshot, the
back-off window and `status()`, for both clients."""

import copy
import json
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from quilletcms import (
    AsyncQuillet,
    ConfigError,
    FallbackEvent,
    NetworkError,
    NotFoundError,
    Quillet,
    QuilletError,
    QuilletTimeoutError,
    Status,
    UnauthorizedError,
    load_config,
    snapshot_key,
)
from quilletcms._core.fallback import Fallback, read_snapshot
from tests.conftest import API, BASE, MakeClient, close, run
from tests.helpers import fixture

pytestmark = pytest.mark.anyio

DOC = fixture("document.json")
DOC2 = {**DOC, "content": {**DOC["content"], "title": "Newer"}}
LAKE = fixture("lake.json")
KEY = "guides/intro"
URL = f"{BASE}/content/{KEY}?refs=3"

Step = Callable[[httpx.Request], httpx.Response]


def ok(body: Any, status: int = 200) -> Step:
    """An answer of `body` as JSON."""
    return lambda request: httpx.Response(status, json=body)


def down(request: httpx.Request) -> httpx.Response:
    """Quillet cannot be reached."""
    raise httpx.ConnectError("down", request=request)


def sequence(*steps: Step) -> Step:
    """Each request takes the next step; the last one repeats."""
    queue = list(steps)

    def handler(request: httpx.Request) -> httpx.Response:
        step = queue.pop(0) if len(queue) > 1 else queue[0]
        return step(request)

    return handler


def stale(**settings: Any) -> dict[str, Any]:
    return {"fallback_stale": True, "fallback_backoff": 30, **settings}


def write_snapshot(
    root: Path, entries: Any, *, project: str = "site", env: str = "prod", **extra: Any
) -> Path:
    path = root / "snapshot.json"
    body = {
        "format": 1,
        "project": project,
        "env": env,
        "createdAt": "2026-12-26T00:00:00.000Z",
        "entries": entries,
        **extra,
    }
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


class Clock:
    """A clock the test moves by hand, in seconds."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Cut(httpx.SyncByteStream, httpx.AsyncByteStream):
    """A body the network cuts off after its first bytes, with `error`."""

    def __init__(self, error: type[httpx.TransportError] = httpx.ReadError) -> None:
        self.error = error

    def __iter__(self) -> Iterator[bytes]:
        yield b'{"error": "not_fo'
        raise self.error("cut off")

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'{"error": "not_fo'
        raise self.error("cut off")


def cut(status: int, error: type[httpx.TransportError] = httpx.ReadError) -> Step:
    return lambda request: httpx.Response(status, stream=Cut(error))


# --- an outage answered from the last good copy or the snapshot -----------------------


async def test_answers_the_last_good_copy_when_quillet_is_down(make_client: MakeClient):
    events: list[FallbackEvent] = []
    h = make_client(sequence(ok(DOC), down), **stale(on_fallback=events.append))
    first = await run(h.client.get, KEY)
    second = await run(h.client.get, KEY)
    assert second == first
    assert second.key == DOC["key"]
    assert [e.source for e in events] == ["stale"]
    assert h.client.status().degraded is True


async def test_stays_off_the_network_inside_the_back_off_window(make_client: MakeClient):
    clock = Clock()
    h = make_client(sequence(ok(DOC), down, ok(DOC)), now=clock, **stale())
    await run(h.client.get, KEY)
    await run(h.client.get, KEY)
    clock.now = 29
    await run(h.client.get, KEY)
    assert len(h.calls) == 2
    clock.now = 31
    await run(h.client.get, KEY)
    assert len(h.calls) == 3
    assert h.client.status().degraded is False


async def test_keeps_the_last_good_copy_through_invalidate(make_client: MakeClient):
    h = make_client(sequence(ok(DOC), down), **stale())
    await run(h.client.get, KEY)
    h.client.invalidate()
    assert (await run(h.client.get, KEY)).key == DOC["key"]


async def test_throws_when_there_is_nothing_to_fall_back_to(make_client: MakeClient):
    h = make_client(down, **stale())
    with pytest.raises(NetworkError):
        await run(h.client.get, KEY)


async def test_a_500_is_an_outage_and_a_404_an_answer(make_client: MakeClient):
    h = make_client(
        sequence(ok(DOC), ok({"error": "boom"}, 500), ok({"error": "not_found"}, 404)),
        retry_attempts=0,
        fallback_stale=True,
        fallback_backoff=0,
    )
    await run(h.client.get, KEY)
    assert (await run(h.client.get, KEY)).key == DOC["key"]
    with pytest.raises(NotFoundError):
        await run(h.client.get, KEY)


async def test_answers_from_the_snapshot_whatever_the_origin(
    make_client: MakeClient, tmp_path: Path
):
    other = "http://quillet.internal"
    snapshot = write_snapshot(tmp_path, {"/content/guides/intro?refs=3": DOC})
    events: list[FallbackEvent] = []
    h = make_client(down, api_url=other, snapshot=snapshot, on_fallback=events.append)
    expected = await run(make_client(ok(DOC), api_url=other).client.get, KEY)
    assert await run(h.client.get, KEY) == expected
    assert events[0].source == "snapshot"
    assert events[0].url == f"{other}/d/v1/site/prod/content/guides/intro?refs=3"


async def test_prefers_the_network_to_the_snapshot(make_client: MakeClient, tmp_path: Path):
    snapshot = write_snapshot(tmp_path, {"/content/guides/intro?refs=3": DOC})
    h = make_client(ok(DOC2), snapshot=snapshot)
    assert (await run(h.client.get, KEY)).content["title"] == "Newer"


async def test_a_read_timeout_is_a_timeout_error(make_client: MakeClient):
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    h = make_client(slow)
    with pytest.raises(QuilletTimeoutError) as err:
        await run(h.client.get, KEY)
    assert err.value.code == "timeout"
    assert err.value.status == 0
    assert isinstance(err.value, NetworkError)
    assert isinstance(err.value.__cause__, httpx.ReadTimeout)
    # No `timeout` is set, so the handed-in client's own applies: httpx's default of 5 s.
    assert str(err.value) == f"{API} did not answer within 5 s"
    assert len(h.calls) == 1


# --- the timeout ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("timeout", "shown"), [(2.5, "2.5"), (2, "2"), (0.05, "0.05"), (1e12, "1000000000000")]
)
async def test_the_timeout_is_named_as_configured(
    make_client: MakeClient, timeout: float, shown: str
):
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    h = make_client(slow, timeout=timeout)
    with pytest.raises(QuilletTimeoutError, match=rf"^{API} did not answer within {shown} s$"):
        await run(h.client.get, KEY)


async def test_a_timeout_while_reading_the_body_is_a_timeout_error(make_client: MakeClient):
    h = make_client(cut(200, httpx.ReadTimeout))
    with pytest.raises(QuilletTimeoutError):
        await run(h.client.get, KEY)


async def test_a_body_cut_off_by_the_network_is_a_network_error(make_client: MakeClient):
    h = make_client(cut(200))
    with pytest.raises(NetworkError) as err:
        await run(h.client.get, KEY)
    assert err.value.code == "network"


async def test_a_timeout_is_not_retried(make_client: MakeClient):
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    h = make_client(slow, retry_attempts=3)
    with pytest.raises(QuilletTimeoutError):
        await run(h.client.get, KEY)
    assert len(h.calls) == 1


@pytest.mark.parametrize(
    ("timeout", "expected"),
    [(2.5, httpx.Timeout(2.5)), (0, httpx.Timeout(None))],
)
async def test_a_handed_in_http_client_is_given_the_timeout_on_each_request(
    make_client: MakeClient, timeout: float, expected: httpx.Timeout
):
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=LAKE if "/lake/" in request.url.path else DOC)

    h = make_client(answer, timeout=timeout)
    await run(h.client.get, KEY)
    await run(h.client.lake, "site")
    for call in h.calls:
        assert call.extensions["timeout"] == expected.as_dict()


def _handed_in(
    flavour_class: type[Quillet] | type[AsyncQuillet],
    timeout: httpx.Timeout,
    seen: list[httpx.Request],
) -> httpx.Client | httpx.AsyncClient:
    """An `httpx` client of `timeout` whose transport records each request."""

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=DOC)

    transport = httpx.MockTransport(answer)
    if flavour_class is Quillet:
        return httpx.Client(transport=transport, timeout=timeout)
    return httpx.AsyncClient(transport=transport, timeout=timeout)


@pytest.mark.parametrize("flavour_class", [Quillet, AsyncQuillet])
@pytest.mark.parametrize(
    ("settings", "expected"),
    [({}, httpx.Timeout(2.0)), ({"timeout": 4}, httpx.Timeout(4.0))],
)
async def test_a_handed_in_http_client_keeps_its_own_timeout_unless_one_is_set(
    tmp_path: Path,
    flavour_class: type[Quillet] | type[AsyncQuillet],
    settings: dict[str, Any],
    expected: httpx.Timeout,
):
    seen: list[httpx.Request] = []
    http = _handed_in(flavour_class, httpx.Timeout(2.0), seen)
    client = flavour_class(
        http_client=http,  # pyright: ignore[reportArgumentType]
        api_url=API,
        project="site",
        env="prod",
        key_id="app_1",
        key_secret="s3cr3t",
        cwd=tmp_path,
        environ={},
        **settings,
    )
    try:
        await run(client.get, KEY)
        assert [request.extensions["timeout"] for request in seen] == [expected.as_dict()]
    finally:
        await close(client)
        await close(http)


@pytest.mark.parametrize("flavour_class", [Quillet, AsyncQuillet])
@pytest.mark.parametrize(("settings", "shown"), [({}, "2"), ({"timeout": 4}, "4")])
async def test_a_timeout_names_the_timeout_that_applied(
    tmp_path: Path,
    flavour_class: type[Quillet] | type[AsyncQuillet],
    settings: dict[str, Any],
    shown: str,
):
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    transport = httpx.MockTransport(slow)
    http: httpx.Client | httpx.AsyncClient = (
        httpx.Client(transport=transport, timeout=httpx.Timeout(9.0, read=2.0))
        if flavour_class is Quillet
        else httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(9.0, read=2.0))
    )
    client = flavour_class(
        http_client=http,  # pyright: ignore[reportArgumentType]
        api_url=API,
        project="site",
        env="prod",
        key_id="app_1",
        key_secret="s3cr3t",
        cwd=tmp_path,
        environ={},
        **settings,
    )
    try:
        with pytest.raises(QuilletTimeoutError, match=rf"^{API} did not answer within {shown} s$"):
            await run(client.get, KEY)
    finally:
        await close(client)
        await close(http)


@pytest.mark.parametrize("flavour_class", [Quillet, AsyncQuillet])
@pytest.mark.parametrize(
    ("timeout", "expected"),
    [(None, httpx.Timeout(10.0)), (3, httpx.Timeout(3.0)), (0, httpx.Timeout(None))],
)
async def test_the_client_the_sdk_builds_has_the_timeout(
    tmp_path: Path,
    flavour_class: type[Quillet] | type[AsyncQuillet],
    timeout: float | None,
    expected: httpx.Timeout,
):
    settings: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
    client = flavour_class(
        api_url=API,
        project="site",
        env="prod",
        key_id="app_1",
        key_secret="s3cr3t",
        cwd=tmp_path,
        environ={},
        **settings,
    )
    try:
        assert client._http.timeout == expected  # pyright: ignore[reportPrivateUsage]
    finally:
        await close(client)


# --- what counts as an outage ---------------------------------------------------------


async def test_a_502_with_an_html_body_is_an_outage(make_client: MakeClient):
    def html(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="<html>Bad gateway</html>")

    h = make_client(sequence(ok(DOC), html), **stale())
    assert (await run(h.client.get, KEY)).key == DOC["key"]
    assert (await run(h.client.get, KEY)).key == DOC["key"]
    assert h.client.status().degraded is True


async def test_a_good_status_with_a_body_that_is_not_json_changes_nothing(
    make_client: MakeClient,
):
    def html(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>hello</html>")

    h = make_client(sequence(ok(DOC), down, html, down), fallback_stale=True, fallback_backoff=0)
    await run(h.client.get, KEY)
    await run(h.client.get, KEY)
    before = h.client.status()
    with pytest.raises(QuilletError) as err:
        await run(h.client.get, KEY)
    assert err.value.code == "invalid_response"
    assert h.client.status() == before
    assert (await run(h.client.get, KEY)).key == DOC["key"]


async def test_a_404_with_a_body_cut_off_does_not_withdraw_the_read(make_client: MakeClient):
    # The envelope cannot be read, so the answer is not known to be Quillet's own.
    h = make_client(sequence(ok(DOC), cut(404), down), fallback_stale=True, fallback_backoff=0)
    await run(h.client.get, KEY)
    with pytest.raises(NotFoundError):
        await run(h.client.get, KEY)
    assert (await run(h.client.get, KEY)).key == DOC["key"]


async def test_a_timeout_on_an_error_body_is_an_outage(make_client: MakeClient):
    h = make_client(sequence(ok(DOC), cut(404, httpx.ReadTimeout)), **stale())
    await run(h.client.get, KEY)
    assert (await run(h.client.get, KEY)).key == DOC["key"]
    assert isinstance(h.client.status().last_error, QuilletTimeoutError)


async def test_a_503_is_an_outage_once_the_retries_are_spent(make_client: MakeClient):
    h = make_client(sequence(ok(DOC), ok({"error": "busy"}, 503)), retry_attempts=2, **stale())
    await run(h.client.get, KEY)
    assert (await run(h.client.get, KEY)).key == DOC["key"]
    assert len(h.calls) == 4
    assert h.client.status().degraded is True


# --- the ladder -----------------------------------------------------------------------


async def test_prefers_the_last_good_copy_to_the_snapshot(make_client: MakeClient, tmp_path: Path):
    snapshot = write_snapshot(tmp_path, {"/content/guides/intro?refs=3": DOC})
    events: list[FallbackEvent] = []
    h = make_client(sequence(ok(DOC2), down), snapshot=snapshot, **stale(on_fallback=events.append))
    await run(h.client.get, KEY)
    assert (await run(h.client.get, KEY)).content["title"] == "Newer"
    assert [e.source for e in events] == ["stale"]


async def test_holds_no_last_good_copy_unless_fallback_stale_is_set(make_client: MakeClient):
    h = make_client(sequence(ok(DOC), down))
    await run(h.client.get, KEY)
    with pytest.raises(NetworkError):
        await run(h.client.get, KEY)
    assert h.client._engine._fallback._last_good is None  # pyright: ignore[reportPrivateUsage]


async def test_works_with_the_response_cache_off(make_client: MakeClient):
    h = make_client(sequence(ok(LAKE), down), cache=None, **stale())
    first = await run(h.client.lake, "checkout-errors", locale="uk-UA")
    assert await run(h.client.lake, "checkout-errors", locale="uk-UA") == first


async def test_invalidate_during_an_outage_keeps_the_last_good_answer(make_client: MakeClient):
    h = make_client(sequence(ok(DOC), down), fallback_stale=True, fallback_backoff=0)
    first = await run(h.client.get, KEY)
    assert await run(h.client.get, KEY) == first
    h.client.invalidate()
    assert await run(h.client.get, KEY) == first
    h.client.invalidate(KEY)
    assert await run(h.client.get, KEY) == first
    assert len(h.calls) == 4


async def test_hands_every_fallback_the_url_and_the_error(make_client: MakeClient):
    events: list[FallbackEvent] = []
    h = make_client(sequence(ok(DOC), down), **stale(on_fallback=events.append))
    for _ in range(3):
        await run(h.client.get, KEY)
    assert len(events) == 2
    for event in events:
        assert event.url == URL
        assert isinstance(event.error, NetworkError)


async def test_still_answers_when_on_fallback_raises(make_client: MakeClient):
    def broken(event: FallbackEvent) -> None:
        raise RuntimeError("listener broke")

    h = make_client(sequence(ok(DOC), down), **stale(on_fallback=broken))
    await run(h.client.get, KEY)
    assert (await run(h.client.get, KEY)).key == DOC["key"]


async def test_never_falls_back_on_a_preview_read(make_client: MakeClient):
    h = make_client(sequence(ok(DOC), down), **stale())
    await run(h.client.get, KEY, preview="qp_abc.def")
    with pytest.raises(NetworkError):
        await run(h.client.get, KEY, preview="qp_abc.def")
    assert h.client.status().degraded is True


async def test_never_falls_back_on_an_at_read(make_client: MakeClient, tmp_path: Path):
    at = "2026-01-01T00:00:00.000Z"
    entry = "/content/guides/intro?at=2026-01-01T00%3A00%3A00.000Z&refs=3"
    snapshot = write_snapshot(tmp_path, {entry: DOC})
    h = make_client(sequence(ok(DOC), down), snapshot=snapshot, **stale())
    await run(h.client.get, KEY, at=at)
    with pytest.raises(NetworkError):
        await run(h.client.get, KEY, at=at)


async def test_inside_the_window_a_read_without_a_fallback_still_tries(make_client: MakeClient):
    clock = Clock()
    h = make_client(sequence(ok(DOC), down), now=clock, **stale())
    await run(h.client.get, KEY)
    await run(h.client.get, KEY)
    clock.now = 10
    with pytest.raises(NetworkError):
        await run(h.client.get, "guides/other")
    assert len(h.calls) == 3
    # That failure extended the window from its own time.
    clock.now = 35
    await run(h.client.get, KEY)
    assert len(h.calls) == 3


async def test_a_fresh_cache_hit_keeps_the_last_good_copy_from_eviction(make_client: MakeClient):
    reachable = [True]

    def handler(request: httpx.Request) -> httpx.Response:
        if not reachable[0]:
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(200, json=DOC)

    h = make_client(handler, cache_ttl=3600, **stale())
    for i in range(1000):
        await run(h.client.get, f"k{i}")
    await run(h.client.get, "k0")  # a fresh hit: k0 becomes the most recently used
    assert len(h.calls) == 1000
    await run(h.client.get, "k1000")  # the 1001st: the least recently used goes
    h.client.invalidate()
    reachable[0] = False
    assert (await run(h.client.get, "k0")).key == DOC["key"]
    with pytest.raises(NetworkError):
        await run(h.client.get, "k1")


async def test_status_before_during_and_after_an_outage(make_client: MakeClient):
    clock = Clock()
    clock.now = 100
    h = make_client(
        sequence(ok(DOC), down, ok({"error": "boom"}, 500), ok(DOC)),
        now=clock,
        retry_attempts=0,
        fallback_stale=True,
        fallback_backoff=0,
    )
    assert h.client.status() == Status(degraded=False, since=None, last_error=None)
    await run(h.client.get, KEY)
    clock.now = 110
    await run(h.client.get, KEY)
    first = h.client.status()
    assert first.degraded is True
    assert first.since == 110
    assert isinstance(first.last_error, NetworkError)
    clock.now = 120
    await run(h.client.get, KEY)
    second = h.client.status()
    assert second.since == 110
    assert second.last_error is not None
    assert second.last_error.status == 500
    await run(h.client.get, KEY)
    assert h.client.status() == Status(degraded=False, since=None, last_error=None)


async def test_degraded_with_nothing_to_fall_back_to(make_client: MakeClient):
    h = make_client(down)
    with pytest.raises(NetworkError):
        await run(h.client.get, KEY)
    assert h.client.status().degraded is True


async def test_a_backoff_of_zero_tries_the_network_every_time(make_client: MakeClient):
    h = make_client(sequence(ok(DOC), down), fallback_stale=True, fallback_backoff=0)
    for _ in range(3):
        await run(h.client.get, KEY)
    assert len(h.calls) == 3


async def test_each_answer_served_is_a_copy(make_client: MakeClient, tmp_path: Path):
    snapshot = write_snapshot(tmp_path, {"/lake/checkout-errors": LAKE})
    h = make_client(down, snapshot=snapshot)
    first = await run(h.client.lake, "checkout-errors")
    first.fields["done"] = "changed"
    assert (await run(h.client.lake, "checkout-errors")).fields["done"] == LAKE["fields"]["done"]


# --- withdrawn reads and answers below 500 --------------------------------------------


@pytest.mark.parametrize("status", [401, 403, 404, 410])
async def test_a_withdrawing_answer_drops_the_last_good_copy(make_client: MakeClient, status: int):
    events: list[FallbackEvent] = []
    h = make_client(
        sequence(ok(DOC), ok({"error": "gone"}, status), down),
        fallback_stale=True,
        fallback_backoff=0,
        on_fallback=events.append,
    )
    await run(h.client.get, KEY)
    with pytest.raises(QuilletError):
        await run(h.client.get, KEY)
    with pytest.raises(NetworkError):
        await run(h.client.get, KEY)
    assert events == []


@pytest.mark.parametrize("status", [401, 403, 404, 410])
async def test_a_withdrawing_answer_sets_the_snapshot_entry_aside(
    make_client: MakeClient, tmp_path: Path, status: int
):
    snapshot = write_snapshot(tmp_path, {"/content/guides/intro?refs=3": DOC})
    h = make_client(
        sequence(down, ok({"error": "gone"}, status), down, ok(DOC2), down),
        snapshot=snapshot,
        fallback_backoff=0,
    )
    assert (await run(h.client.get, KEY)).key == DOC["key"]
    with pytest.raises(QuilletError):
        await run(h.client.get, KEY)
    with pytest.raises(NetworkError):
        await run(h.client.get, KEY)
    # A good answer brings the snapshot entry back.
    await run(h.client.get, KEY)
    assert (await run(h.client.get, KEY)).content["title"] == DOC["content"]["title"]


def answer(status: int, **body: Any) -> Step:
    """An answer of `status` with the raw body `body` (httpx's `text`, `content` or `json`)."""
    return lambda request: httpx.Response(status, **body)


# Bodies that are not Quillet's error envelope, a JSON object with a string `error`: what a
# proxy or an ingress in front of Quillet answers with.
NOT_QUILLET = [
    pytest.param({"text": "<html><body>404 Not Found</body></html>"}, id="html"),
    pytest.param({"content": b""}, id="empty"),
    pytest.param({"json": {"error": 404}}, id="error-not-a-string"),
    pytest.param({"json": {"message": "Not Found"}}, id="no-error"),
    pytest.param({"json": ["not_found"]}, id="array"),
]


@pytest.mark.parametrize("body", NOT_QUILLET)
async def test_a_404_that_is_not_quillet_s_own_keeps_the_last_good_copy(
    make_client: MakeClient, body: dict[str, Any]
):
    h = make_client(
        sequence(ok(DOC), down, answer(404, **body), down),
        fallback_stale=True,
        fallback_backoff=0,
    )
    await run(h.client.get, KEY)
    await run(h.client.get, KEY)
    assert h.client.status().degraded is True
    with pytest.raises(NotFoundError):
        await run(h.client.get, KEY)
    # It still closes the outage, as any answer below 500 does.
    assert h.client.status() == Status(degraded=False, since=None, last_error=None)
    assert (await run(h.client.get, KEY)).key == DOC["key"]


@pytest.mark.parametrize("status", [401, 403, 410])
async def test_any_withdrawing_status_that_is_not_quillet_s_own_keeps_the_last_good_copy(
    make_client: MakeClient, status: int
):
    h = make_client(
        sequence(ok(DOC), answer(status, text="<html>Forbidden</html>"), down),
        fallback_stale=True,
        fallback_backoff=0,
    )
    await run(h.client.get, KEY)
    with pytest.raises(QuilletError):
        await run(h.client.get, KEY)
    assert (await run(h.client.get, KEY)).key == DOC["key"]


async def test_a_404_that_is_not_quillet_s_own_keeps_the_snapshot_entry(
    make_client: MakeClient, tmp_path: Path
):
    snapshot = write_snapshot(tmp_path, {"/content/guides/intro?refs=3": DOC})
    events: list[FallbackEvent] = []
    h = make_client(
        sequence(down, answer(404, text="<html>404 Not Found</html>"), down),
        snapshot=snapshot,
        fallback_backoff=0,
        on_fallback=events.append,
    )
    assert (await run(h.client.get, KEY)).key == DOC["key"]
    with pytest.raises(NotFoundError):
        await run(h.client.get, KEY)
    assert (await run(h.client.get, KEY)).key == DOC["key"]
    assert [e.source for e in events] == ["snapshot", "snapshot"]


@pytest.mark.parametrize("status", [400, 422, 429])
async def test_other_answers_below_500_leave_the_fallbacks(make_client: MakeClient, status: int):
    h = make_client(
        sequence(ok(DOC), ok({"error": "no"}, status), down),
        retry_attempts=0,
        fallback_stale=True,
        fallback_backoff=0,
    )
    await run(h.client.get, KEY)
    with pytest.raises(QuilletError):
        await run(h.client.get, KEY)
    assert (await run(h.client.get, KEY)).key == DOC["key"]


async def test_a_last_good_copy_comes_back_after_a_good_answer(make_client: MakeClient):
    h = make_client(
        sequence(ok(DOC), ok({"error": "not_found"}, 404), ok(DOC2), down),
        fallback_stale=True,
        fallback_backoff=0,
    )
    await run(h.client.get, KEY)
    with pytest.raises(NotFoundError):
        await run(h.client.get, KEY)
    await run(h.client.get, KEY)
    assert (await run(h.client.get, KEY)).content["title"] == "Newer"


@pytest.mark.parametrize(
    ("status", "error"), [(400, QuilletError), (404, NotFoundError), (401, UnauthorizedError)]
)
async def test_an_answer_below_500_ends_the_outage(
    make_client: MakeClient, status: int, error: type[QuilletError]
):
    clock = Clock()
    h = make_client(
        sequence(ok(DOC), down, ok({"error": "no"}, status), ok(DOC2)), now=clock, **stale()
    )
    await run(h.client.get, KEY)
    await run(h.client.get, KEY)
    assert h.client.status().degraded is True
    with pytest.raises(error):
        await run(h.client.get, "guides/other")
    assert h.client.status() == Status(degraded=False, since=None, last_error=None)
    # The window is shut: the next read goes to the network.
    clock.now = 1
    assert (await run(h.client.get, KEY)).content["title"] == "Newer"
    assert len(h.calls) == 4


# --- snapshot_key ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "key"),
    [
        (f"{BASE}/content/guides/intro?refs=3", "/content/guides/intro?refs=3"),
        (f"{BASE}/lake/web?locale=uk-UA", "/lake/web?locale=uk-UA"),
        (
            f"{BASE}/list?tags=a%2Cb&prefix=docs%2F&depth=10",
            "/list?depth=10&prefix=docs%2F&tags=a%2Cb",
        ),
        (
            f"{BASE}/content/guides/intro?refs=3&at=2026-01-01T00%3A00%3A00.000Z",
            "/content/guides/intro?at=2026-01-01T00%3A00%3A00.000Z&refs=3",
        ),
        (f"{BASE}/list", "/list"),
        (f"{BASE}/list?", "/list"),
        ("http://other:8080/d/v1/acme/main/list?b=2&a=&&c", "/list?a=&b=2&c"),
        ("https://cms.test/d/v1/x/y/content/d/v1/p/q/r?z=1&z=0", "/content/d/v1/p/q/r?z=0&z=1"),
        ("https://cms.test/health?b=1&a=1", "/health?a=1&b=1"),
    ],
)
def test_snapshot_key(url: str, key: str):
    assert snapshot_key(url) == key


async def test_the_keys_a_get_and_a_lake_read_are_filed_under(make_client: MakeClient):
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=LAKE if "/lake/" in request.url.path else DOC)

    h = make_client(answer)
    await run(h.client.get, KEY, locale="en-US")
    await run(h.client.lake, "site", locale="en-US")
    assert [snapshot_key(str(call.url)) for call in h.calls] == [
        "/content/guides/intro?locale=en-US&refs=3",
        "/lake/site?locale=en-US",
    ]


async def test_a_value_is_encoded_as_the_javascript_client_encodes_it(
    make_client: MakeClient, tmp_path: Path
):
    meta = {"q": "a b~c*", "locale": "uk-UA", "limit": 10, "offset": 0}
    results = {"hits": [], "total": 0, "_meta": meta}
    snapshot = write_snapshot(tmp_path, {"/search?locale=uk-UA&q=a+b%7Ec*": results})
    h = make_client(down, snapshot=snapshot)
    assert (await run(h.client.search, "a b~c*", locale="uk-UA")).total == 0


# --- the snapshot file ----------------------------------------------------------------


def test_a_snapshot_for_another_project_or_env_is_refused(tmp_path: Path):
    path = write_snapshot(tmp_path, {}, project="handbook", env="prod")
    with pytest.raises(ConfigError) as err:
        read_snapshot(path, project="other", env="prod")
    assert str(err.value) == f"The snapshot at {path} is for handbook/prod, not other/prod."
    with pytest.raises(ConfigError, match=r"is for handbook/prod, not handbook/main\.$"):
        read_snapshot(path, project="handbook", env="main")


def _snapshot_body(**fields: Any) -> str:
    return json.dumps({"format": 1, "project": "site", "env": "prod", "entries": {}, **fields})


@pytest.mark.parametrize(
    ("body", "sentence"),
    [
        ("not json", "is not valid JSON."),
        ("[]", "is not format 1."),
        ("1", "is not format 1."),
        (_snapshot_body(format=2), "is not format 1."),
        (_snapshot_body(format=True), "is not format 1."),
        (_snapshot_body(format="1"), "is not format 1."),
        (json.dumps({"project": "site", "env": "prod", "entries": {}}), "is not format 1."),
        (json.dumps({"format": 1, "project": "site", "env": "prod"}), "has no entries object."),
        (_snapshot_body(entries=[]), "has no entries object."),
        (_snapshot_body(entries=None), "has no entries object."),
        # The project and the environment are checked before `entries`.
        (
            json.dumps({"format": 1, "project": "handbook", "env": "prod"}),
            "is for handbook/prod, not site/prod.",
        ),
    ],
)
def test_a_snapshot_that_is_not_one_is_refused(tmp_path: Path, body: str, sentence: str):
    path = tmp_path / "snapshot.json"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError) as err:
        read_snapshot(path, project="site", env="prod")
    assert str(err.value) == f"The snapshot at {path} {sentence}"
    assert err.value.details == {"file": str(path), "problems": [str(err.value)]}


def test_a_snapshot_of_format_1_0_is_accepted(tmp_path: Path):
    path = tmp_path / "snapshot.json"
    path.write_text(_snapshot_body(format=1.0), encoding="utf-8")
    assert read_snapshot(path, project="site", env="prod")["entries"] == {}


def test_a_missing_snapshot_is_refused(tmp_path: Path):
    path = tmp_path / "missing.json"
    with pytest.raises(ConfigError) as err:
        read_snapshot(path, project="site", env="prod")
    assert str(err.value) == f"The snapshot at {path} does not exist."


def test_a_snapshot_that_cannot_be_read_is_refused(tmp_path: Path):
    path = tmp_path / "snapshot.json"
    path.mkdir()  # exists, but reading it fails
    with pytest.raises(ConfigError) as err:
        read_snapshot(path, project="site", env="prod")
    assert str(err.value) == f"The snapshot at {path} could not be read."


@pytest.mark.parametrize("flavour_class", [Quillet, AsyncQuillet])
async def test_a_client_reads_its_snapshot_when_it_is_built(
    tmp_path: Path, flavour_class: type[Quillet] | type[AsyncQuillet]
):
    write_snapshot(tmp_path, {}, project="handbook")
    settings = {
        "api_url": API,
        "project": "site",
        "env": "prod",
        "key_id": "app_1",
        "key_secret": "s3cr3t",
        "cwd": tmp_path,
        "environ": {},
    }
    with pytest.raises(ConfigError, match=r"is for handbook/prod, not site/prod\.$"):
        flavour_class(**settings, snapshot="snapshot.json")
    with pytest.raises(ConfigError, match=r"does not exist\.$"):
        flavour_class(**settings, snapshot="missing.json")
    config = load_config(**settings, snapshot="snapshot.json")
    assert config.snapshot == tmp_path / "snapshot.json"


@pytest.mark.parametrize("flavour_class", [Quillet, AsyncQuillet])
async def test_a_snapshot_named_in_a_parent_s_quilletrc_is_found_from_a_child_directory(
    tmp_path: Path, flavour_class: type[Quillet] | type[AsyncQuillet]
):
    (tmp_path / ".quilletrc").write_text(
        json.dumps({"fallback": {"snapshot": "snapshot.json"}}), encoding="utf-8"
    )
    write_snapshot(tmp_path, {"/content/guides/intro?refs=3": DOC})
    child = tmp_path / "app" / "web"
    child.mkdir(parents=True)
    transport = httpx.MockTransport(down)
    http: httpx.Client | httpx.AsyncClient = (
        httpx.Client(transport=transport)
        if flavour_class is Quillet
        else httpx.AsyncClient(transport=transport)
    )
    client = flavour_class(
        http_client=http,  # pyright: ignore[reportArgumentType]
        api_url=API,
        project="site",
        env="prod",
        key_id="app_1",
        key_secret="s3cr3t",
        cwd=child,
        environ={},
    )
    try:
        assert client.config.snapshot == tmp_path / "snapshot.json"
        assert (await run(client.get, KEY)).key == DOC["key"]
    finally:
        await close(client)
        await close(http)


def test_a_snapshot_without_entries_holds_nothing():
    error = NetworkError("Could not reach https://cms.test")
    for snapshot in ({"format": 1}, {"format": 1, "entries": []}, {"format": 1, "entries": None}):
        ladder = Fallback(stale=False, backoff=30, snapshot=snapshot, now=lambda: 0.0)
        assert ladder.failed(URL, error, True) is None
        gone = NotFoundError("gone", status=404, code="not_found")
        assert ladder.failed(URL, gone, True, own=True) is None


def test_a_snapshot_entry_is_answered_as_a_copy():
    snapshot = {"format": 1, "entries": {"/content/guides/intro?refs=3": copy.deepcopy(DOC)}}
    ladder = Fallback(stale=False, backoff=30, snapshot=snapshot, now=lambda: 0.0)
    served = ladder.failed(URL, NetworkError("Could not reach https://cms.test"), True)
    assert served is not None
    assert served.body == DOC
    assert served.body is not snapshot["entries"]["/content/guides/intro?refs=3"]
