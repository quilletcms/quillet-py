"""`AsyncQuillet`, the async delivery client over `httpx.AsyncClient`.

Every rule lives in `Engine` and `_core.tree`; this module only sends requests and sleeps.
"""

from __future__ import annotations

import asyncio
import builtins
import time
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from types import TracebackType
from typing import Unpack

import httpx

from quilletcms._core.cache import CacheStore
from quilletcms._core.config import Config
from quilletcms._core.engine import DEFAULT, AssetHelpers, At, Default, Engine, Settings, T
from quilletcms._core.fallback import Status
from quilletcms._core.interpolate import Missing, Vars
from quilletcms._core.models import (
    Document,
    FolderNode,
    Json,
    Lake,
    Listing,
    SearchResult,
    WalkEntry,
)
from quilletcms._core.tree import (
    build_tree,
    further_listings,
    listing_depth,
    walk_items,
    walk_width,
)
from quilletcms.markdown import MarkdownOptions, render_with_default_resolver


class AsyncQuillet:
    """The async delivery client. Create one per event loop and reuse it.

    `AsyncQuillet(**settings)` resolves its configuration with `load_config`. `cache=None`
    turns the response store off; by default the client has its own `ResponseCache`.
    `timeout` and the outage fallback (`fallback_stale`, `fallback_backoff`, `snapshot`,
    `on_fallback`) are settings too; `Config` says what each does.
    An `http_client` handed in is used as is and left open by `aclose()`. It keeps its own
    timeouts unless `timeout` is set, which is then passed with each read.
    """

    config: Config
    assets: AssetHelpers

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        cache: CacheStore | None | Default = DEFAULT,
        _sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        _now: Callable[[], float] = time.time,
        _config: Config | None = None,
        **settings: Unpack[Settings],
    ) -> None:
        self._engine = Engine.resolve(_config, settings, cache, _now)
        self.config = self._engine.config
        self.assets = self._engine.assets
        self._owns_http = http_client is None
        self._http = (
            httpx.AsyncClient(timeout=self._engine.client_timeout)
            if http_client is None
            else http_client
        )
        self._sleep = _sleep

    @classmethod
    def from_config(
        cls,
        config: Config,
        *,
        http_client: httpx.AsyncClient | None = None,
        cache: CacheStore | None | Default = DEFAULT,
        _sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        _now: Callable[[], float] = time.time,
    ) -> AsyncQuillet:
        """A client for an already resolved configuration."""
        return cls(http_client=http_client, cache=cache, _sleep=_sleep, _now=_now, _config=config)

    async def _read(self, url: str, cacheable: bool, shape: Callable[[Json], T]) -> T:
        engine = self._engine
        read = engine.begin(url, cacheable)
        if read.stored is not None:
            return engine.stored(read, shape)
        timeout = engine.read_timeout(self._http.timeout)
        attempt = 0
        while True:
            try:
                async with self._http.stream(
                    "GET",
                    url,
                    headers=read.headers,
                    follow_redirects=False,
                    timeout=timeout,
                ) as res:
                    wait = engine.retry_after(res.status_code, res.headers, attempt)
                    if wait is None:
                        try:
                            body = await res.aread()
                        except httpx.RequestError as cause:
                            if engine.body_lost(res.status_code, cause):
                                raise
                            body = b""
                        return engine.finish(read, res.status_code, res.headers, body, shape)
            except httpx.RequestError as cause:
                return engine.failed(read, engine.network_error(url, cause, timeout), shape)
            await self._sleep(wait)
            attempt += 1

    async def get(
        self,
        key: str,
        *,
        locale: str | None = None,
        at: At = None,
        preview: str | None = None,
        refs: int | None = None,
        vars: Vars | None = None,
        missing: Missing = "keep",
    ) -> Document:
        """One published document. `at` and `preview` reads are never stored."""
        url, cacheable = self._engine.get_request(
            key, locale=locale, at=at, preview=preview, refs=refs
        )
        doc = await self._read(url, cacheable, self._engine.document)
        return self._engine.document_vars(doc, vars, missing)

    async def list(
        self,
        prefix: str = "",
        *,
        locale: str | None = None,
        at: At = None,
        preview: str | None = None,
        depth: int | None = None,
        tags: Sequence[str] | None = None,
    ) -> Listing:
        """The navigation under `prefix`: one level, the API's default, unless `depth` says."""
        url, cacheable = self._engine.list_request(
            prefix, locale=locale, at=at, preview=preview, depth=depth, tags=tags
        )
        return await self._read(url, cacheable, self._engine.listing)

    async def search(
        self,
        q: str,
        *,
        locale: str | None = None,
        prefix: str | None = None,
        tags: Sequence[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> SearchResult:
        """Which published pages answer a question, best first. No `at`, no `preview`."""
        url, cacheable = self._engine.search_request(
            q, locale=locale, prefix=prefix, tags=tags, limit=limit, offset=offset
        )
        return await self._read(url, cacheable, self._engine.search_result)

    async def lake(
        self,
        name: str,
        *,
        locale: str | None = None,
        vars: Vars | None = None,
        missing: Missing = "keep",
    ) -> Lake:
        """A published data lake in one request. No `at`, `preview` or `refs`."""
        url, cacheable = self._engine.lake_request(name, locale=locale)
        lake = await self._read(url, cacheable, self._engine.lake)
        return self._engine.lake_vars(lake, name, vars, missing)

    async def _listings_under(
        self,
        prefix: str,
        locale: str | None,
        at: At,
        preview: str | None,
        depth: int | None,
        tags: Sequence[str] | None,
    ) -> builtins.list[Listing]:
        """Every listing under `prefix`, its own first, following the folders at the
        depth boundary with a further listing unless the caller named a `depth`."""
        reach = listing_depth(depth)

        async def under(path: str) -> list[Listing]:
            listing = await self.list(
                path, locale=locale, at=at, preview=preview, depth=reach, tags=tags
            )
            listings = [listing]
            for folder in further_listings(listing, path, depth):
                listings.extend(await under(folder))
            return listings

        return await under(prefix)

    async def walk(
        self,
        prefix: str = "",
        *,
        locale: str | None = None,
        at: At = None,
        preview: str | None = None,
        depth: int | None = None,
        tags: Sequence[str] | None = None,
        refs: int | None = None,
        concurrency: int = 4,
        vars: Vars | None = None,
        missing: Missing = "keep",
    ) -> AsyncGenerator[WalkEntry, None]:
        """Every document under `prefix` with its listing item, in listing order.

        Documents are fetched by tasks started in listing order, at most `concurrency`
        outstanding; an error is raised at the entry it belongs to. Closing the iterator
        early, or an error, cancels every outstanding task and waits for it.
        """
        items = walk_items(await self._listings_under(prefix, locale, at, preview, depth, tags))
        width = walk_width(concurrency)
        # The head of `pending` stays in it while awaited, so that a walk cancelled or
        # failed at that moment still cancels and awaits it below.
        pending: deque[asyncio.Task[Document]] = deque()
        queue = iter(items)

        def start() -> None:
            item = next(queue, None)
            if item is not None:
                pending.append(
                    asyncio.ensure_future(
                        self.get(
                            item.key,
                            locale=locale,
                            at=at,
                            preview=preview,
                            refs=refs,
                            vars=vars,
                            missing=missing,
                        )
                    )
                )

        try:
            for _ in range(width):
                start()
            for item in items:
                document = await pending[0]
                pending.popleft()
                start()
                yield WalkEntry(item=item, document=document)
        finally:
            # Cancelling also marks a task that already failed as seen, so its error is
            # not logged as "Task exception was never retrieved"; gathering waits for
            # the ones still running to finish cancelling.
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    async def tree(
        self,
        prefix: str = "",
        *,
        locale: str | None = None,
        at: At = None,
        preview: str | None = None,
        depth: int | None = None,
        tags: Sequence[str] | None = None,
    ) -> FolderNode:
        """The whole subtree under `prefix`, nested by folder path; every level unless `depth`."""
        return build_tree(await self._listings_under(prefix, locale, at, preview, depth, tags))

    def render_markdown(self, text: str, **options: Unpack[MarkdownOptions]) -> str:
        """`render_markdown` with this client's `assets.resolve_markdown_url` filled in; a
        `resolve_asset_url` given here wins. A plain function: nothing is fetched."""
        return render_with_default_resolver(text, self.assets.resolve_markdown_url, options)

    def invalidate(self, key: str | None = None) -> None:
        """Drops what the store holds for `key` and every stored lake, or everything. The last
        good answers kept for `fallback_stale` are not touched."""
        self._engine.invalidate(key)

    def status(self) -> Status:
        """Whether the client is answering through an outage, since when, and with what error.
        Cheap, and never touches the network: for a health check."""
        return self._engine.status()

    def stream(
        self, method: str, url: str, headers: Mapping[str, str]
    ) -> AbstractAsyncContextManager[httpx.Response]:
        """One streamed request for the asset proxy: no retries, no redirects, auth not added."""
        return self._http.stream(method, url, headers=dict(headers), follow_redirects=False)

    async def aclose(self) -> None:
        """Closes the `httpx.AsyncClient` this client made; one handed in is left open."""
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> AsyncQuillet:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()
