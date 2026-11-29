import threading
from collections.abc import AsyncIterator, Callable, Iterator

import anyio
import httpx
import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect
from starlette.routing import Route
from starlette.testclient import TestClient
from starlette.types import ASGIApp, Message, Scope

from quilletcms import AsyncQuillet, Config, Quillet
from quilletcms.fastapi import asset_route
from tests.helpers import Recorder

ID = "prv7bbbbbbbbbbbbbbbbbbbbbb"
CONFIG = Config(
    api_url="https://cms.test",
    project="acme",
    env="prod",
    key_id="app_test",
    key_secret="s3cret",
)

Handler = Callable[[httpx.Request], httpx.Response]


class Chunks(httpx.AsyncByteStream):
    """An upstream body that is pulled chunk by chunk, counting what was pulled."""

    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks
        self.pulled = 0
        self.exhausted = False
        self.closed = threading.Event()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            self.pulled += 1
            yield chunk
        self.exhausted = True

    async def aclose(self) -> None:
        self.closed.set()


def starlette_app(aq: AsyncQuillet) -> ASGIApp:
    return Starlette(routes=[Route("/media/{asset_id}", asset_route(aq), methods=["GET", "HEAD"])])


def fastapi_app(aq: AsyncQuillet) -> ASGIApp:
    app = FastAPI()
    app.add_api_route("/media/{asset_id}", asset_route(aq), methods=["GET", "HEAD"])
    return app


@pytest.fixture(params=[starlette_app, fastapi_app], ids=["starlette", "fastapi"])
def serve(
    request: pytest.FixtureRequest,
) -> Iterator[Callable[[Handler], tuple[TestClient, Recorder]]]:
    """`serve(handler)`: a test client over the route, its upstream answered by `handler`."""
    build: Callable[[AsyncQuillet], ASGIApp] = request.param
    opened: list[TestClient] = []

    def make(handler: Handler) -> tuple[TestClient, Recorder]:
        recorder = Recorder(handler)
        http = httpx.AsyncClient(transport=httpx.MockTransport(recorder))
        aq = AsyncQuillet.from_config(CONFIG, http_client=http, cache=None)
        client = TestClient(build(aq))
        opened.append(client)
        return client, recorder

    yield make
    for client in opened:
        client.close()


def test_a_range_request_answers_206_with_the_bytes_and_content_range(
    serve: Callable[[Handler], tuple[TestClient, Recorder]],
) -> None:
    client, recorder = serve(
        lambda _: httpx.Response(
            206,
            stream=Chunks(b"ng"),
            headers={
                "content-type": "image/png",
                "content-length": "2",
                "content-range": "bytes 1-2/3",
                "x-upstream-only": "no",
            },
        )
    )
    res = client.get(f"/media/{ID}?w=640", headers={"range": "bytes=1-2", "if-range": '"sha"'})
    assert res.status_code == 206
    assert res.content == b"ng"
    assert res.headers["content-range"] == "bytes 1-2/3"
    assert res.headers["content-length"] == "2"
    assert res.headers["cache-control"] == "private, max-age=300"
    assert "x-upstream-only" not in res.headers
    [call] = recorder.calls
    assert str(call.url) == f"https://cms.test/d/v1/acme/assets/{ID}?w=640"
    assert call.headers["range"] == "bytes=1-2"
    assert call.headers["if-range"] == '"sha"'
    assert call.headers["authorization"].startswith("Basic ")


def test_asks_the_cms_for_uncompressed_bytes(
    serve: Callable[[Handler], tuple[TestClient, Recorder]],
) -> None:
    client, recorder = serve(lambda _: httpx.Response(200, stream=Chunks(b"x")))
    assert client.get(f"/media/{ID}", headers={"accept-encoding": "gzip"}).status_code == 200
    assert recorder.calls[0].headers["accept-encoding"] == "identity"


def test_a_private_files_upstream_403_answers_404(
    serve: Callable[[Handler], tuple[TestClient, Recorder]],
) -> None:
    client, _ = serve(lambda _: httpx.Response(403, json={"error": "forbidden"}))
    res = client.get(f"/media/{ID}")
    assert res.status_code == 404
    assert res.headers["cache-control"] == "no-store"
    assert res.content == b""


def test_a_malformed_id_answers_404_without_an_upstream(
    serve: Callable[[Handler], tuple[TestClient, Recorder]],
) -> None:
    client, recorder = serve(lambda _: httpx.Response(200, content=b"x"))
    assert client.get("/media/not-an-id").status_code == 404
    assert recorder.calls == []


def test_a_transport_error_answers_502(
    serve: Callable[[Handler], tuple[TestClient, Recorder]],
) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client, _ = serve(fail)
    res = client.get(f"/media/{ID}")
    assert res.status_code == 502
    assert res.headers["cache-control"] == "no-store"


def test_head_answers_headers_and_no_body_and_closes_the_upstream(
    serve: Callable[[Handler], tuple[TestClient, Recorder]],
) -> None:
    body = Chunks(b"abc")
    client, recorder = serve(
        lambda _: httpx.Response(
            200, stream=body, headers={"content-type": "image/png", "content-length": "3"}
        )
    )
    res = client.head(f"/media/{ID}")
    assert recorder.calls[0].method == "HEAD"
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/png"
    assert res.headers["content-length"] == "3"
    assert res.content == b""
    assert body.closed.wait(2)


def test_streams_the_body_as_it_arrives_and_closes_the_upstream_at_the_end(
    serve: Callable[[Handler], tuple[TestClient, Recorder]],
) -> None:
    body = Chunks(b"one-", b"two-", b"three")
    client, _ = serve(lambda _: httpx.Response(200, stream=body))
    with client.stream("GET", f"/media/{ID}") as res:
        assert res.status_code == 200
        chunks = res.iter_raw()
        assert next(chunks) == b"one-"
        # The reader holds the first chunk while the upstream still has more to give.
        assert not body.exhausted
        assert body.pulled < 3
        assert b"".join(chunks) == b"two-three"
    assert body.exhausted
    assert body.closed.wait(2)


def test_closes_the_upstream_when_the_reader_goes_away_early(
    serve: Callable[[Handler], tuple[TestClient, Recorder]],
) -> None:
    body = Chunks(b"one-", b"two-", b"three")
    client, _ = serve(lambda _: httpx.Response(200, stream=body))
    with client.stream("GET", f"/media/{ID}") as res:
        assert next(res.iter_raw()) == b"one-"
    assert body.closed.wait(2)
    assert not body.exhausted


def test_refuses_the_sync_client() -> None:
    with Quillet.from_config(CONFIG) as q, pytest.raises(TypeError, match="AsyncQuillet"):
        asset_route(q)  # type: ignore[arg-type]


class Broken(Chunks):
    """An upstream body whose connection fails after the first chunk."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.pulled += 1
        yield self.chunks[0]
        raise httpx.ReadError("connection reset")


def http_scope(spec_version: str) -> Scope:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": f"/media/{ID}",
        "raw_path": f"/media/{ID}".encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [],
        "server": ("site.test", 80),
        "client": ("reader.test", 1234),
    }


@pytest.fixture(params=[starlette_app, fastapi_app], ids=["starlette", "fastapi"])
async def asgi(request: pytest.FixtureRequest) -> AsyncIterator[Callable[[Chunks], ASGIApp]]:
    """`asgi(body)`: the route as a bare ASGI app, its upstream answering 200 with `body`."""
    build: Callable[[AsyncQuillet], ASGIApp] = request.param
    opened: list[httpx.AsyncClient] = []

    def make(body: Chunks) -> ASGIApp:
        http = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=body))
        )
        opened.append(http)
        return build(AsyncQuillet.from_config(CONFIG, http_client=http, cache=None))

    yield make
    for http in opened:
        await http.aclose()


@pytest.mark.anyio
async def test_closes_the_upstream_when_sending_to_the_reader_fails_under_asgi_2_4(
    asgi: Callable[[Chunks], ASGIApp],
) -> None:
    body = Chunks(b"one-", b"two-", b"three")
    sent: list[Message] = []

    async def receive() -> Message:
        await anyio.sleep_forever()
        raise AssertionError("unreachable")

    async def send(message: Message) -> None:
        sent.append(message)
        if message["type"] == "http.response.body" and message.get("body"):
            raise OSError("reader went away")

    with anyio.fail_after(2), pytest.raises(ClientDisconnect):
        await asgi(body)(http_scope("2.4"), receive, send)
    assert [m.get("body") for m in sent if m["type"] == "http.response.body"] == [b"one-"]
    assert body.closed.is_set()
    assert not body.exhausted


@pytest.mark.anyio
async def test_closes_the_upstream_when_it_fails_mid_body(
    asgi: Callable[[Chunks], ASGIApp],
) -> None:
    body = Broken(b"one-")
    sent: list[Message] = []

    async def receive() -> Message:
        await anyio.sleep_forever()
        raise AssertionError("unreachable")

    async def send(message: Message) -> None:
        sent.append(message)

    with anyio.fail_after(2), pytest.raises(httpx.ReadError):
        await asgi(body)(http_scope("2.3"), receive, send)
    assert [m.get("body") for m in sent if m["type"] == "http.response.body"] == [b"one-"]
    assert body.closed.is_set()
