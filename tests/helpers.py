"""Shared test helpers: the shared fixtures, JSON answers, a recording MockTransport handler
and streamed upstream bodies."""

import json
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> Any:
    """The parsed contents of `tests/fixtures/<name>`."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def json_response(
    body: Any, status: int = 200, headers: dict[str, str] | None = None
) -> httpx.Response:
    """A JSON answer with the given status and extra headers."""
    return httpx.Response(status, json=body, headers=headers)


class Recorder:
    """An `httpx.MockTransport` handler that keeps every request it is handed."""

    calls: list[httpx.Request]

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.calls = []
        self._handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return self._handler(request)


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


class Broken(Chunks):
    """An upstream body whose connection fails after the first chunk."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.pulled += 1
        yield self.chunks[0]
        raise httpx.ReadError("connection reset")


class SyncChunks(httpx.SyncByteStream):
    """`Chunks` for the sync client."""

    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks
        self.pulled = 0
        self.exhausted = False
        self.closed = threading.Event()

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self.chunks:
            self.pulled += 1
            yield chunk
        self.exhausted = True

    def close(self) -> None:
        self.closed.set()


class SyncBroken(SyncChunks):
    """`Broken` for the sync client."""

    def __iter__(self) -> Iterator[bytes]:
        self.pulled += 1
        yield self.chunks[0]
        raise httpx.ReadError("connection reset")
