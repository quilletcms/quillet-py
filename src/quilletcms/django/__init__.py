"""The private-file proxy as a Django view, clients built from settings, and template
filters (spec §6.1). Add `"quilletcms.django"` to `INSTALLED_APPS` for `{% load quillet %}`.

```python
# urls.py
from quilletcms.django import asset_view
urlpatterns = [path("media/<str:asset_id>", asset_view())]
```

The view must match the server: Django streams only when they agree. `asset_view()` is
async, for an ASGI deployment; a WSGI site passes `asset_view(get_client())`. Every rule
is in `quilletcms.proxy`; this module moves the bytes. Deciding whether *this reader* may
see the file is the site's job: wrap the view in the site's own decorator.
"""

from __future__ import annotations

import asyncio
import threading
import weakref
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Mapping
from contextlib import AsyncExitStack, ExitStack
from typing import Protocol, cast

import httpx

# Django ships no type information. Its few names used here are typed at this boundary:
# the request is read through `_Request`, and responses come only from `_bare` and the
# two `_Proxied` classes.
from django.conf import settings  # pyright: ignore[reportMissingTypeStubs]
from django.http import (  # pyright: ignore[reportMissingTypeStubs]
    HttpResponse,
    StreamingHttpResponse,
)
from django.http.response import HttpResponseBase  # pyright: ignore[reportMissingTypeStubs]

from quilletcms._core.engine import Settings
from quilletcms.aclient import AsyncQuillet
from quilletcms.client import Quillet
from quilletcms.proxy import BAD_GATEWAY, Answer, plan_request, plan_response

__all__ = ["asset_view", "get_async_client", "get_client"]


class _Request(Protocol):
    """The parts of a Django `HttpRequest` the view reads."""

    method: str
    GET: Mapping[str, str]
    headers: Mapping[str, str]


_lock = threading.Lock()
_client: Quillet | None = None
_async_client: AsyncQuillet | None = None
_async_clients: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, AsyncQuillet] = (
    weakref.WeakKeyDictionary()
)


def _settings() -> Settings:
    return cast(Settings, dict(getattr(settings, "QUILLET", None) or {}))


def get_client() -> Quillet:
    """The process's sync client, built on first use from the optional `QUILLET` setting
    (`load_config`'s keywords) over the environment and the config file."""
    global _client
    with _lock:
        if _client is None:
            _client = Quillet(**_settings())
        return _client


def get_async_client() -> AsyncQuillet:
    """The async client for the running event loop, built on first use in that loop as
    `get_client` builds its own. An `httpx.AsyncClient` cannot be shared across loops."""
    loop = asyncio.get_running_loop()
    with _lock:
        if _async_client is not None:
            return _async_client
        client = _async_clients.get(loop)
        if client is None:
            client = _async_clients[loop] = AsyncQuillet(**_settings())
        return client


def _reset(  # pyright: ignore[reportUnusedFunction]
    client: Quillet | None = None, async_client: AsyncQuillet | None = None
) -> None:
    """Replaces the process clients; `None` builds them from settings again. For tests."""
    global _client, _async_client
    with _lock:
        _client = client
        _async_client = async_client
        _async_clients.clear()


def _headers(response: HttpResponseBase, answer: Answer) -> HttpResponseBase:
    # Django labels every response `text/html` unless told otherwise; a file the upstream
    # sent untyped must not become HTML on the site's own origin.
    if "content-type" not in answer.headers:
        del response["Content-Type"]
    return response


def _bare(answer: Answer) -> HttpResponseBase:
    return _headers(HttpResponse(status=answer.status, headers=dict(answer.headers)), answer)


async def _arelay(res: httpx.Response, upstream: AsyncExitStack) -> AsyncGenerator[bytes]:
    try:
        # Raw: Content-Length and Content-Encoding stay as the upstream sent them.
        async for chunk in res.aiter_raw():
            yield chunk
    finally:
        await upstream.aclose()


def _relay(res: httpx.Response, upstream: ExitStack) -> Iterator[bytes]:
    try:
        yield from res.iter_raw()
    finally:
        upstream.close()


class _AsyncProxied(StreamingHttpResponse):
    """The upstream body, streamed from an async iterator; the upstream is closed however
    the answer ends — the body finished, the reader gone, or an error."""

    def __init__(self, answer: Answer, res: httpx.Response, upstream: AsyncExitStack) -> None:
        self._res = res
        self._body = _arelay(res, upstream)
        self._upstream = upstream
        self._loop = asyncio.get_running_loop()
        super().__init__(  # pyright: ignore[reportUnknownMemberType]
            self._body, status=answer.status, headers=dict(answer.headers)
        )

    async def __aiter__(self) -> AsyncGenerator[bytes]:
        # How Django's ASGI handler reads the body. When the reader goes away it closes
        # only this generator, so the relay and the upstream are closed here.
        try:
            async for part in cast(AsyncGenerator[bytes], super().__aiter__()):
                yield part
        finally:
            await self._body.aclose()
            await self._upstream.aclose()  # The relay never started.

    def close(self) -> None:
        # Django closes a response from synchronous code, on the loop's thread or another,
        # and also when its body was never read: then the upstream is still open, and is
        # closed on the loop it belongs to.
        try:
            super().close()
        finally:
            if not self._res.is_closed and not self._loop.is_closed():
                asyncio.run_coroutine_threadsafe(self._upstream.aclose(), self._loop)


class _Proxied(StreamingHttpResponse):
    """The upstream body, streamed from a sync iterator. A WSGI server calls `close()`
    when the answer ends; Django's own `close()` closes the relay generator."""

    def __init__(self, answer: Answer, res: httpx.Response, upstream: ExitStack) -> None:
        self._upstream = upstream
        super().__init__(  # pyright: ignore[reportUnknownMemberType]
            _relay(res, upstream), status=answer.status, headers=dict(answer.headers)
        )

    def close(self) -> None:
        try:
            super().close()
        finally:
            self._upstream.close()  # The relay never started.


def _async_view(
    client: AsyncQuillet | None,
) -> Callable[[_Request, str], Awaitable[HttpResponseBase]]:
    async def asset(request: _Request, asset_id: str) -> HttpResponseBase:
        q = get_async_client() if client is None else client
        config = q.config
        method = request.method
        plan = plan_request(config, method, asset_id, request.GET, request.headers)
        if isinstance(plan, Answer):
            return _bare(plan)
        upstream = AsyncExitStack()
        try:
            res = await upstream.enter_async_context(q.stream(plan.method, plan.url, plan.headers))
        except httpx.RequestError:
            await upstream.aclose()
            return _bare(BAD_GATEWAY)
        try:
            answer = plan_response(config, method, asset_id, res.status_code, res.headers)
            if not answer.send_body:
                await upstream.aclose()
                return _bare(answer)
            return _headers(_AsyncProxied(answer, res, upstream), answer)
        except BaseException:
            await upstream.aclose()
            raise

    return asset


def _sync_view(client: Quillet) -> Callable[[_Request, str], HttpResponseBase]:
    def asset(request: _Request, asset_id: str) -> HttpResponseBase:
        config = client.config
        method = request.method
        plan = plan_request(config, method, asset_id, request.GET, request.headers)
        if isinstance(plan, Answer):
            return _bare(plan)
        upstream = ExitStack()
        try:
            res = upstream.enter_context(client.stream(plan.method, plan.url, plan.headers))
        except httpx.RequestError:
            upstream.close()
            return _bare(BAD_GATEWAY)
        try:
            answer = plan_response(config, method, asset_id, res.status_code, res.headers)
            if not answer.send_body:
                upstream.close()
                return _bare(answer)
            return _headers(_Proxied(answer, res, upstream), answer)
        except BaseException:
            upstream.close()
            raise

    return asset


def asset_view(
    client: Quillet | AsyncQuillet | None = None,
) -> Callable[..., HttpResponseBase] | Callable[..., Awaitable[HttpResponseBase]]:
    """A view `(request, asset_id)` that streams the asset from Quillet, authenticated
    with the client's delivery key; it answers `GET` and `HEAD`, and 405 otherwise.

    Given a `Quillet` it is a sync view, for a WSGI server; given an `AsyncQuillet`, or
    nothing (then `get_async_client()`), an async view, for an ASGI server.
    """
    if isinstance(client, Quillet):
        return _sync_view(client)
    return _async_view(client)
