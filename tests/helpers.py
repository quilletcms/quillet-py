"""Shared test helpers: the shared fixtures, JSON answers and a recording MockTransport handler."""

import json
from collections.abc import Callable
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
