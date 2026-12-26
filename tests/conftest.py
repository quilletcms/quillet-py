import asyncio
import inspect
import threading
import time
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest

from quilletcms import AsyncQuillet, Quillet, load_config
from quilletcms._core.engine import DEFAULT
from tests.helpers import Recorder

T = TypeVar("T")

SECRET = "s3cr3t"
API = "https://cms.example.com"
BASE = f"{API}/d/v1/site/prod"

FLAVOURS = ["sync", "async"]
"""Every shared client test runs once per client."""


@pytest.fixture
def anyio_backend() -> str:
    """Async tests run on asyncio only."""
    return "asyncio"


@dataclass
class Harness:
    """A client over a recording `MockTransport`, the waits it would have slept, and the
    most requests the transport was answering at once."""

    client: Quillet | AsyncQuillet
    recorder: Recorder
    sleeps: list[float] = field(default_factory=lambda: [])
    peak: int = 0

    @property
    def calls(self) -> list[httpx.Request]:
        return self.recorder.calls


MakeClient = Callable[..., Harness]


@pytest.fixture(params=FLAVOURS)
def flavour(request: pytest.FixtureRequest) -> str:
    """`sync` or `async`: which client a shared test is running against."""
    return request.param


@pytest.fixture
async def make_client(flavour: str, tmp_path: Path) -> AsyncIterator[MakeClient]:
    """`make_client(handler, cache=..., latency=..., now=..., **settings)`: settings are
    `load_config`'s keywords, over the harness's own (`api_url` and the rest). `latency(request)`
    is how long the transport takes to answer, slept with `time.sleep` for the sync client and
    `asyncio.sleep` for the async. `now` is the client's clock, in seconds."""
    made: list[Harness] = []
    opened: list[httpx.Client | httpx.AsyncClient] = []

    def make(
        handler: Callable[[httpx.Request], httpx.Response],
        *,
        cache: Any = DEFAULT,
        latency: Callable[[httpx.Request], float] | None = None,
        now: Callable[[], float] = time.time,
        **settings: Any,
    ) -> Harness:
        config = load_config(
            **{
                "api_url": API,
                "project": "site",
                "env": "prod",
                "key_id": "app_1",
                "key_secret": SECRET,
                "cwd": tmp_path,
                "environ": {},
                **settings,
            }
        )
        recorder = Recorder(handler)
        sleeps: list[float] = []
        lock = threading.Lock()
        in_flight = [0]

        def enter() -> None:
            with lock:
                in_flight[0] += 1
                harness.peak = max(harness.peak, in_flight[0])

        def leave() -> None:
            with lock:
                in_flight[0] -= 1

        def answer(request: httpx.Request) -> httpx.Response:
            enter()
            try:
                if latency is not None:
                    time.sleep(latency(request))
                return recorder(request)
            finally:
                leave()

        async def answer_async(request: httpx.Request) -> httpx.Response:
            enter()
            try:
                if latency is not None:
                    await asyncio.sleep(latency(request))
                return recorder(request)
            finally:
                leave()

        async def record(seconds: float) -> None:
            sleeps.append(seconds)

        client: Quillet | AsyncQuillet
        if flavour == "sync":
            http = httpx.Client(transport=httpx.MockTransport(answer))
            client = Quillet.from_config(
                config, http_client=http, cache=cache, _sleep=sleeps.append, _now=now
            )
        else:
            http = httpx.AsyncClient(transport=httpx.MockTransport(answer_async))
            client = AsyncQuillet.from_config(
                config, http_client=http, cache=cache, _sleep=record, _now=now
            )
        opened.append(http)
        harness = Harness(client, recorder, sleeps)
        made.append(harness)
        return harness

    yield make
    for harness in made:
        await close(harness.client)
    for http in opened:
        await close(http)


async def run(fn: Callable[..., T | Awaitable[T]], *args: Any, **kwargs: Any) -> T:
    """Calls a client method, awaiting it when the client is the async one."""
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result  # pyright: ignore[reportReturnType]


async def collect(entries: Iterable[T] | AsyncIterable[T], into: list[T] | None = None) -> list[T]:
    """Every entry of a walk, appended to `into` as it arrives: a failure keeps what came first."""
    out: list[T] = [] if into is None else into
    if isinstance(entries, AsyncIterable):
        async for entry in entries:
            out.append(entry)
    else:
        for entry in entries:
            out.append(entry)
    return out


async def take_one(entries: Iterable[T] | AsyncIterable[T]) -> T:
    """The first entry of a walk, leaving it with a plain `break` and no explicit close."""
    taken: list[T] = []
    if isinstance(entries, AsyncIterable):
        async for entry in entries:
            taken.append(entry)
            break
    else:
        for entry in entries:
            taken.append(entry)
            break
    return taken[0]


async def close(closeable: Quillet | AsyncQuillet | httpx.Client | httpx.AsyncClient) -> None:
    """`aclose()` or `close()`, whichever a client or an `httpx` client has."""
    if isinstance(closeable, AsyncQuillet | httpx.AsyncClient):
        await closeable.aclose()
    else:
        closeable.close()


@asynccontextmanager
async def streamed(
    client: Quillet | AsyncQuillet, method: str, url: str, headers: dict[str, str]
) -> AsyncIterator[httpx.Response]:
    """`client.stream(...)` entered with `with` or `async with`, whichever it is."""
    if isinstance(client, AsyncQuillet):
        async with client.stream(method, url, headers) as response:
            yield response
    else:
        with client.stream(method, url, headers) as response:
            yield response
