import asyncio
import logging
import sys
import threading
import warnings
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import anyio
import httpx
import pytest
from asgiref.sync import iscoroutinefunction
from django.conf import settings
from django.core.handlers.asgi import ASGIHandler
from django.http import HttpResponseForbidden
from django.test import AsyncClient, Client, override_settings

import quilletcms.django
from quilletcms import AsyncQuillet, Config, Quillet
from quilletcms.django import asset_view
from tests.helpers import Broken, Chunks, Recorder, SyncBroken, SyncChunks

ID = "prv7bbbbbbbbbbbbbbbbbbbbbb"
CONFIG = Config(
    api_url="https://cms.test",
    project="acme",
    env="prod",
    key_id="app_test",
    key_secret="s3cret",
)

pytestmark = pytest.mark.anyio

Handler = Callable[[httpx.Request], httpx.Response]
Route = Callable[[Callable[..., Any]], None]


@dataclass
class Fetched:
    status: int
    headers: Any
    body: bytes
    streaming: bool
    is_async: bool


PAIRINGS = ["async-asgi", "sync-wsgi", "async-wsgi"]
"""The view and the server: the async view through `AsyncClient` (ASGI), the sync view
through `Client` (WSGI), and the async view through `Client`, where it buffers."""


class Site:
    """The asset view served to a test client, its upstream answered by a handler."""

    def __init__(self, pairing: str, route: Route) -> None:
        self.pairing = pairing
        self.flavour = pairing.split("-")[0]
        self.buffered = pairing == "async-wsgi"
        self.recorder = Recorder(lambda _: httpx.Response(500))
        self._route = route
        self._opened: list[httpx.Client | httpx.AsyncClient] = []

    def stream(self, *chunks: bytes) -> Chunks | SyncChunks:
        """An upstream body for this flavour's client."""
        return Chunks(*chunks) if self.flavour == "async" else SyncChunks(*chunks)

    def broken(self, chunk: bytes) -> Chunks | SyncChunks:
        """An upstream body that fails after `chunk`."""
        return Broken(chunk) if self.flavour == "async" else SyncBroken(chunk)

    def view(self, handler: Handler) -> Callable[..., Any]:
        """The asset view over a client whose upstream is answered by `handler`."""
        self.recorder = Recorder(handler)
        if self.flavour == "async":
            http = httpx.AsyncClient(transport=httpx.MockTransport(self.recorder))
            self._opened.append(http)
            return asset_view(AsyncQuillet.from_config(CONFIG, http_client=http, cache=None))
        sync = httpx.Client(transport=httpx.MockTransport(self.recorder))
        self._opened.append(sync)
        return asset_view(Quillet.from_config(CONFIG, http_client=sync, cache=None))

    def serve(self, handler: Handler) -> None:
        """Serves the asset view at `/media/<asset_id>`; the async one is the default view
        of `urls.py`, reading the process client."""
        if self.flavour == "async":
            self.recorder = Recorder(handler)
            http = httpx.AsyncClient(transport=httpx.MockTransport(self.recorder))
            self._opened.append(http)
            quilletcms.django._reset(
                async_client=AsyncQuillet.from_config(CONFIG, http_client=http, cache=None)
            )
        else:
            self._route(self.view(handler))

    async def request(self, method: str, path: str, headers: dict[str, str] | None = None) -> Any:
        if self.pairing == "async-asgi":
            return await AsyncClient().generic(method, path, headers=headers)
        # Off the test's event loop, as a WSGI server runs a view.
        return await asyncio.to_thread(Client().generic, method, path, headers=headers)

    async def fetch(self, method: str, path: str, headers: dict[str, str] | None = None) -> Fetched:
        """The response with its body read, failing on any warning while it is read."""
        res = await self.request(method, path, headers)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            body = await read(res)
        return Fetched(
            res.status_code,
            res.headers,
            body,
            res.streaming,
            getattr(res, "is_async", False),
        )

    async def close(self) -> None:
        for http in self._opened:
            if isinstance(http, httpx.AsyncClient):
                await http.aclose()
            else:
                http.close()


async def read(res: Any) -> bytes:
    """A response's whole body, read the way it was made to be read."""
    if not res.streaming:
        return res.content
    if res.is_async:
        return b"".join([chunk async for chunk in res.streaming_content])
    return b"".join(res.streaming_content)


@pytest.fixture(params=PAIRINGS)
async def site(request: pytest.FixtureRequest, route: Route) -> AsyncIterator[Site]:
    built = Site(request.param, route)
    yield built
    await built.close()


def png(site: Site, *chunks: bytes, status: int = 200, **headers: str) -> Handler:
    body = site.stream(*chunks)
    return lambda _: httpx.Response(status, stream=body, headers=headers)


async def test_answers_the_bytes_and_the_forwarded_headers(site: Site) -> None:
    site.serve(
        png(
            site,
            b"png-",
            b"bytes",
            **{
                "content-type": "image/png",
                "content-length": "9",
                "etag": '"sha"',
                "x-upstream-only": "no",
            },
        )
    )
    res = await site.fetch("GET", f"/media/{ID}?w=640&f=webp")
    assert res.status == 200
    assert res.body == b"png-bytes"
    assert res.headers["content-type"] == "image/png"
    assert res.headers["content-length"] == "9"
    assert res.headers["etag"] == '"sha"'
    assert res.headers["cache-control"] == "private, max-age=300"
    assert "x-upstream-only" not in res.headers
    [call] = site.recorder.calls
    assert str(call.url) == f"https://cms.test/d/v1/acme/assets/{ID}?w=640&f=webp"
    assert call.headers["authorization"].startswith("Basic ")
    assert call.headers["accept-encoding"] == "identity"


async def test_a_range_request_answers_206(site: Site) -> None:
    site.serve(
        png(
            site,
            b"ng",
            status=206,
            **{"content-type": "image/png", "content-range": "bytes 1-2/3"},
        )
    )
    res = await site.fetch("GET", f"/media/{ID}", {"range": "bytes=1-2", "if-range": '"sha"'})
    assert res.status == 206
    assert res.body == b"ng"
    assert res.headers["content-range"] == "bytes 1-2/3"
    [call] = site.recorder.calls
    assert call.headers["range"] == "bytes=1-2"
    assert call.headers["if-range"] == '"sha"'


async def test_a_private_files_upstream_403_answers_404(site: Site) -> None:
    site.serve(lambda _: httpx.Response(403, json={"error": "forbidden"}))
    res = await site.fetch("GET", f"/media/{ID}")
    assert res.status == 404
    assert res.headers["cache-control"] == "no-store"
    assert res.body == b""


async def test_post_answers_405_without_an_upstream(site: Site) -> None:
    site.serve(png(site, b"x"))
    res = await site.fetch("POST", f"/media/{ID}")
    assert res.status == 405
    assert res.headers["allow"] == "GET, HEAD"
    assert site.recorder.calls == []


async def test_a_malformed_id_answers_404_without_an_upstream(site: Site) -> None:
    site.serve(png(site, b"x"))
    res = await site.fetch("GET", "/media/not-an-id")
    assert res.status == 404
    assert site.recorder.calls == []


async def test_a_transport_error_answers_502(site: Site) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    site.serve(fail)
    res = await site.fetch("GET", f"/media/{ID}")
    assert res.status == 502
    assert res.headers["cache-control"] == "no-store"


async def test_an_upstream_without_a_content_type_is_not_labelled_html(site: Site) -> None:
    site.serve(png(site, b"<svg/>"))
    res = await site.fetch("GET", f"/media/{ID}")
    assert res.status == 200
    assert "content-type" not in res.headers


async def test_head_answers_headers_and_no_body_and_closes_the_upstream(site: Site) -> None:
    body = site.stream(b"abc")
    site.serve(
        lambda _: httpx.Response(
            200, stream=body, headers={"content-type": "image/png", "content-length": "3"}
        )
    )
    res = await site.fetch("HEAD", f"/media/{ID}")
    assert site.recorder.calls[0].method == "HEAD"
    assert res.status == 200
    assert res.headers["content-length"] == "3"
    assert res.body == b""
    assert body.closed.is_set()


async def test_streams_the_body_matching_the_server_and_closes_the_upstream_at_the_end(
    site: Site,
) -> None:
    body = site.stream(b"one-", b"two-", b"three")
    site.serve(lambda _: httpx.Response(200, stream=body))
    res = await site.request("GET", f"/media/{ID}")
    if site.buffered:
        # The async view under WSGI reads the file before it answers: Django could not
        # stream it from a second event loop.
        assert not res.streaming
        assert res.content == b"one-two-three"
        assert body.closed.is_set()
        return
    # The async view streams under ASGI, the sync view under WSGI: Django buffers neither.
    assert res.streaming
    assert res.is_async == (site.flavour == "async")
    assert body.pulled == 0
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert await read(res) == b"one-two-three"
    assert body.exhausted
    assert body.closed.is_set()


async def test_closes_the_upstream_when_it_fails_mid_body(site: Site) -> None:
    body = site.broken(b"one-")
    site.serve(lambda _: httpx.Response(200, stream=body))
    res = await site.request("GET", f"/media/{ID}")
    if site.buffered:
        # Nothing has been sent yet, so the reader can be told.
        assert res.status_code == 502
    else:
        with pytest.raises(httpx.ReadError):
            await read(res)
    assert body.closed.is_set()


async def test_a_guarding_decorator_keeps_the_reader_from_the_upstream(
    site: Site, route: Route
) -> None:
    def members_only(view: Callable[..., Any]) -> Callable[..., Any]:
        if iscoroutinefunction(view):

            async def guarded(request: Any, asset_id: str) -> Any:
                if "x-member" not in request.headers:
                    return HttpResponseForbidden()
                return await view(request, asset_id)

            return guarded

        def guarded_sync(request: Any, asset_id: str) -> Any:
            if "x-member" not in request.headers:
                return HttpResponseForbidden()
            return view(request, asset_id)

        return guarded_sync

    route(members_only(site.view(png(site, b"x"))))
    assert (await site.fetch("GET", f"/media/{ID}")).status == 403
    assert site.recorder.calls == []
    assert (await site.fetch("GET", f"/media/{ID}", {"x-member": "1"})).status == 200
    assert len(site.recorder.calls) == 1


def test_the_sync_view_closes_the_upstream_when_the_reader_goes_away_early(
    route: Route,
) -> None:
    body = SyncChunks(b"one-", b"two-", b"three")
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=body))
    ) as http:
        route(asset_view(Quillet.from_config(CONFIG, http_client=http, cache=None)))
        res: Any = Client().get(f"/media/{ID}")
        assert next(iter(res.streaming_content)) == b"one-"
        # What a WSGI server does when the reader goes away.
        res.close()
    assert body.closed.is_set()
    assert not body.exhausted


def test_the_sync_view_closes_the_upstream_when_its_body_is_never_read(route: Route) -> None:
    body = SyncChunks(b"one-")
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=body))
    ) as http:
        route(asset_view(Quillet.from_config(CONFIG, http_client=http, cache=None)))
        Client().get(f"/media/{ID}").close()
    assert body.closed.is_set()
    assert body.pulled == 0


async def test_the_async_view_closes_the_upstream_when_its_body_is_never_read(
    route: Route,
) -> None:
    body = Chunks(b"one-")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=body))
    ) as http:
        route(asset_view(AsyncQuillet.from_config(CONFIG, http_client=http, cache=None)))
        res: Any = await AsyncClient().get(f"/media/{ID}")
        # Django closes a response from synchronous code, on this thread or another.
        await asyncio.to_thread(res.close)
        with anyio.fail_after(2):
            while not body.closed.is_set():
                await asyncio.sleep(0)
    assert body.pulled == 0


class FailsToClose(Chunks):
    """An upstream body whose connection fails as it is closed."""

    async def aclose(self) -> None:
        self.closed.set()
        raise OSError("connection reset")


async def test_a_failure_closing_an_unread_upstream_is_logged_without_the_query(
    route: Route, caplog: pytest.LogCaptureFixture
) -> None:
    body = FailsToClose(b"one-")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=body))
    ) as http:
        route(asset_view(AsyncQuillet.from_config(CONFIG, http_client=http, cache=None)))
        res: Any = await AsyncClient().get(f"/media/{ID}?w=640", headers={"range": "bytes=0-1"})
        with caplog.at_level(logging.WARNING, logger="quilletcms"):
            await asyncio.to_thread(res.close)
            with anyio.fail_after(2):
                while not caplog.records:
                    await asyncio.sleep(0)
    [record] = caplog.records
    assert record.name == "quilletcms"
    assert record.levelno == logging.WARNING
    message = record.getMessage()
    assert ID in message
    assert "OSError" in message
    for hidden in ("w=640", "bytes=0-1", "Basic", "s3cret", "app_test"):
        assert hidden not in message
    assert record.exc_info is None


async def test_the_async_view_closes_the_upstream_when_the_reader_disconnects_under_asgi(
    route: Route,
) -> None:
    body = Chunks(b"one-", b"two-", b"three")
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=body))
    )
    route(asset_view(AsyncQuillet.from_config(CONFIG, http_client=http, cache=None)))
    gone = asyncio.Event()
    requested = False
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)
        if message["type"] == "http.response.body" and message.get("body"):
            # The reader stops reading and goes away while this chunk is being written.
            gone.set()
            await asyncio.Event().wait()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": f"/media/{ID}",
        "raw_path": f"/media/{ID}".encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [],
        "server": ("testserver", 80),
        "client": ("reader.test", 1234),
    }
    # The garbage collector does not get to close what the response leaves open.
    hooks = sys.get_asyncgen_hooks()
    sys.set_asyncgen_hooks(hooks.firstiter, lambda _: None)
    try:
        with anyio.fail_after(2):
            await ASGIHandler()(scope, receive, send)
    finally:
        sys.set_asyncgen_hooks(*hooks)
    assert body.closed.is_set()
    assert not body.exhausted
    assert [m.get("body") for m in sent if m["type"] == "http.response.body"] == [b"one-"]
    await http.aclose()


async def test_a_sync_client_gives_a_sync_view_and_an_async_client_or_none_an_async_one() -> None:
    with Quillet.from_config(CONFIG) as q:
        assert not iscoroutinefunction(asset_view(q))
    async with AsyncQuillet.from_config(CONFIG) as aq:
        assert iscoroutinefunction(asset_view(aq))
    assert iscoroutinefunction(asset_view())


FILE = bytes(range(256)) * 512
"""A 128 KiB file: more than one read from a socket."""


class Loopback:
    """A real HTTP server on 127.0.0.1, standing in for the CMS, recording request paths."""

    def __init__(self) -> None:
        paths: list[str] = []
        self.paths = paths

        class Serve(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                paths.append(self.path)
                self.send_response(200)
                self.send_header("content-type", "application/octet-stream")
                self.send_header("content-length", str(len(FILE)))
                self.end_headers()
                self.wfile.write(FILE)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Serve)
        self.origin = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


@pytest.fixture
def loopback() -> Iterator[Loopback]:
    server = Loopback()
    yield server
    server.close()


def test_the_default_async_view_serves_a_file_under_wsgi_from_a_real_upstream(
    loopback: Loopback, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[AsyncQuillet] = []

    class Recording(AsyncQuillet):
        def __init__(self, **settings: Any) -> None:
            super().__init__(**settings)
            built.append(self)

    monkeypatch.setattr(quilletcms.django, "AsyncQuillet", Recording)
    quillet = {**settings.QUILLET, "api_url": loopback.origin}
    with override_settings(QUILLET=quillet), warnings.catch_warnings():
        warnings.simplefilter("error")
        res: Any = Client().get(f"/media/{ID}?w=640")
        # What a WSGI server does with any response: iterate it.
        body = b"".join(res)
    assert res.status_code == 200
    assert body == FILE
    assert not res.streaming
    assert res.headers["content-type"] == "application/octet-stream"
    assert res.headers["content-length"] == str(len(FILE))
    assert loopback.paths == [f"/d/v1/acme/assets/{ID}?w=640"]
    # The client made for the view's event loop does not outlive it.
    [client] = built
    assert client._http.is_closed  # pyright: ignore[reportPrivateUsage]


async def test_the_async_view_under_wsgi_leaves_a_client_it_was_given_open(
    route: Route,
) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Chunks(b"x")))
    ) as http:
        route(asset_view(AsyncQuillet.from_config(CONFIG, http_client=http, cache=None)))
        res = await asyncio.to_thread(Client().get, f"/media/{ID}")
        assert res.content == b"x"
        assert not http.is_closed
