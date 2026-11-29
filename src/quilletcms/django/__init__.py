"""The private-file proxy as a Django view, clients built from settings, and template
filters. Add `"quilletcms.django"` to `INSTALLED_APPS` for `{% load quillet %}`.

```python
# urls.py
from quilletcms.django import asset_view
urlpatterns = [path("media/<str:asset_id>", asset_view())]
```

`asset_view()` is async and streams under ASGI; under WSGI (`runserver` too) it reads the
file into memory first, so a WSGI site streams with `asset_view(get_client())`. Every rule
is in `quilletcms.proxy`; this module moves the bytes. Deciding whether *this reader* may
see the file is the site's job: wrap the view in the site's own decorator.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import weakref
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterator, Mapping
from concurrent.futures import Future
from contextlib import AsyncExitStack, ExitStack
from functools import partial
from typing import Any, Protocol, cast, overload

import httpx

# Django ships no type information. Its few names used here are typed at this boundary:
# the request is read through `_Request`, and responses come only from `_bare` and the
# two `_Proxied` classes.
from django.conf import settings  # pyright: ignore[reportMissingTypeStubs]
from django.core.handlers.asgi import ASGIRequest  # pyright: ignore[reportMissingTypeStubs]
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


_log = logging.getLogger("quilletcms")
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


def _report_close(path: str, closing: Future[None]) -> None:
    # Nobody awaits the close of an unread upstream, so a failure is logged here: with
    # the path only, since the query and the headers are the reader's or carry the key.
    error = None if closing.cancelled() else closing.exception()
    if error is not None:
        _log.warning(
            "quillet asset proxy: closing the upstream for %s failed: %s",
            path,
            type(error).__name__,
        )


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
                closing = asyncio.run_coroutine_threadsafe(self._upstream.aclose(), self._loop)
                closing.add_done_callback(partial(_report_close, self._res.url.path))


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


def _forget_loop_client(client: AsyncQuillet) -> bool:
    """Drops `client` from the per-loop clients; whether it was one of them."""
    loop = asyncio.get_running_loop()
    with _lock:
        if _async_clients.get(loop) is not client:
            return False
        del _async_clients[loop]
        return True


def _async_view(
    client: AsyncQuillet | None,
) -> Callable[[_Request, str], Coroutine[Any, Any, HttpResponseBase]]:
    async def asset(request: _Request, asset_id: str) -> HttpResponseBase:
        q = get_async_client() if client is None else client
        # Outside ASGI, Django runs this view on an event loop that ends when it returns
        # and would read a streamed body on another, where the upstream is already gone.
        # So the file is read here, and a client made for this loop is closed with it.
        buffered = not isinstance(request, ASGIRequest)
        try:
            return await _answer_async(q, request, asset_id, buffered)
        finally:
            if buffered and _forget_loop_client(q):
                await q.aclose()

    return asset


async def _answer_async(
    q: AsyncQuillet, request: _Request, asset_id: str, buffered: bool
) -> HttpResponseBase:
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
        if not buffered:
            return _headers(_AsyncProxied(answer, res, upstream), answer)
        try:
            body = b"".join([chunk async for chunk in res.aiter_raw()])
        except httpx.RequestError:
            # Nothing has been sent yet, so the reader can be told.
            return _bare(BAD_GATEWAY)
        finally:
            await upstream.aclose()
        response = HttpResponse(body, status=answer.status, headers=dict(answer.headers))
        return _headers(response, answer)
    except BaseException:
        await upstream.aclose()
        raise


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


# One overload per kind of view, decided as the body below decides it: a `Quillet` makes
# the sync view, anything else the async one. Django's `path()` takes either, but not a
# union of the two, and an async view must be typed as returning a coroutine.
@overload
def asset_view(client: Quillet) -> Callable[..., HttpResponseBase]: ...
@overload
def asset_view(
    client: AsyncQuillet | None = None,
) -> Callable[..., Coroutine[Any, Any, HttpResponseBase]]: ...
# A client typed as either kind, for code that passes the function itself along.
@overload
def asset_view(
    client: Quillet | AsyncQuillet | None,
) -> Callable[..., HttpResponseBase] | Callable[..., Coroutine[Any, Any, HttpResponseBase]]: ...
def asset_view(
    client: Quillet | AsyncQuillet | None = None,
) -> Callable[..., HttpResponseBase] | Callable[..., Coroutine[Any, Any, HttpResponseBase]]:
    """A view `(request, asset_id)` that streams the asset from Quillet, authenticated
    with the client's delivery key; it answers `GET` and `HEAD`, and 405 otherwise.

    Given a `Quillet` it is a sync view, which streams under WSGI; given an
    `AsyncQuillet`, or nothing (then `get_async_client()`), an async view, which streams
    under ASGI and, under WSGI, reads the file into memory before it answers.
    """
    if isinstance(client, Quillet):
        return _sync_view(client)
    return _async_view(client)
