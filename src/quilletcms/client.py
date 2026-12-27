"""`Quillet`, the sync delivery client over `httpx.Client`.

Every rule lives in `Engine` and `_core.tree`; this module only sends requests and sleeps.
"""

from __future__ import annotations

import builtins
import time
from collections import deque
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager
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


class Quillet:
    """The delivery client. Create one per process and reuse it; it is safe across threads.

    `Quillet(**settings)` resolves its configuration with `load_config`. `cache=None`
    turns the response store off; by default the client has its own `ResponseCache`.
    `timeout` and the outage fallback (`fallback_stale`, `fallback_backoff`, `snapshot`,
    `on_fallback`) are settings too; `Config` says what each does.
    An `http_client` handed in is used as is and left open by `close()`. It keeps its own
    timeouts unless `timeout` is set, which is then passed with each read.
    """

    config: Config
    assets: AssetHelpers

    def __init__(
        self,
        *,
        http_client: httpx.Client | None = None,
        cache: CacheStore | None | Default = DEFAULT,
        _sleep: Callable[[float], None] = time.sleep,
        _now: Callable[[], float] = time.time,
        _config: Config | None = None,
        **settings: Unpack[Settings],
    ) -> None:
        self._engine = Engine.resolve(_config, settings, cache, _now)
        self.config = self._engine.config
        self.assets = self._engine.assets
        self._owns_http = http_client is None
        self._http = (
            httpx.Client(timeout=self._engine.client_timeout)
            if http_client is None
            else http_client
        )
        self._sleep = _sleep

    @classmethod
    def from_config(
        cls,
        config: Config,
        *,
        http_client: httpx.Client | None = None,
        cache: CacheStore | None | Default = DEFAULT,
        _sleep: Callable[[float], None] = time.sleep,
        _now: Callable[[], float] = time.time,
    ) -> Quillet:
        """A client for an already resolved configuration."""
        return cls(http_client=http_client, cache=cache, _sleep=_sleep, _now=_now, _config=config)

    def _read(self, url: str, cacheable: bool, shape: Callable[[Json], T]) -> T:
        engine = self._engine
        read = engine.begin(url, cacheable)
        if read.stored is not None:
            return engine.stored(read, shape)
        timeout = engine.read_timeout(self._http.timeout)
        attempt = 0
        while True:
            try:
                with self._http.stream(
                    "GET",
                    url,
                    headers=read.headers,
                    follow_redirects=False,
                    timeout=timeout,
                ) as res:
                    wait = engine.retry_after(res.status_code, res.headers, attempt)
                    if wait is None:
                        try:
                            body = res.read()
                        except httpx.RequestError as cause:
                            if engine.body_lost(res.status_code, cause):
                                raise
                            body = b""
                        return engine.finish(read, res.status_code, res.headers, body, shape)
            except httpx.RequestError as cause:
                return engine.failed(read, engine.network_error(url, cause, timeout), shape)
            self._sleep(wait)
            attempt += 1

    def _answer(self, url: str) -> Json:
        """The body of `url`'s answer as it came, for `write_snapshot`: sent with the
        delivery key, timeout and retries of every read, never stored, and never answered
        from a fallback."""
        return self._read(url, False, lambda raw: raw)

    def get(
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
        doc = self._read(url, cacheable, self._engine.document)
        return self._engine.document_vars(doc, vars, missing)

    def list(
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
        return self._read(url, cacheable, self._engine.listing)

    def search(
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
        return self._read(url, cacheable, self._engine.search_result)

    def lake(
        self,
        name: str,
        *,
        locale: str | None = None,
        vars: Vars | None = None,
        missing: Missing = "keep",
    ) -> Lake:
        """A published data lake in one request. No `at`, `preview` or `refs`."""
        url, cacheable = self._engine.lake_request(name, locale=locale)
        lake = self._read(url, cacheable, self._engine.lake)
        return self._engine.lake_vars(lake, name, vars, missing)

    def _listings_under(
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

        def under(path: str) -> list[Listing]:
            listing = self.list(path, locale=locale, at=at, preview=preview, depth=reach, tags=tags)
            listings = [listing]
            for folder in further_listings(listing, path, depth):
                listings.extend(under(folder))
            return listings

        return under(prefix)

    def walk(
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
    ) -> Generator[WalkEntry, None, None]:
        """Every document under `prefix` with its listing item, in listing order.

        Documents are fetched on a thread pool, at most `concurrency` outstanding; an
        error is raised at the entry it belongs to. Closing the iterator early cancels
        what has not started and waits for what has.
        """
        items = walk_items(self._listings_under(prefix, locale, at, preview, depth, tags))
        width = walk_width(concurrency)
        pool = ThreadPoolExecutor(max_workers=width)
        pending: deque[Future[Document]] = deque()
        queue = iter(items)

        def start() -> None:
            item = next(queue, None)
            if item is not None:
                pending.append(
                    pool.submit(
                        self.get,
                        item.key,
                        locale=locale,
                        at=at,
                        preview=preview,
                        refs=refs,
                        vars=vars,
                        missing=missing,
                    )
                )

        try:
            for _ in range(width):
                start()
            for item in items:
                document = pending.popleft().result()
                start()
                yield WalkEntry(item=item, document=document)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    def tree(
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
        return build_tree(self._listings_under(prefix, locale, at, preview, depth, tags))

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
    ) -> AbstractContextManager[httpx.Response]:
        """One streamed request for the asset proxy: no retries, no redirects, auth not added."""
        return self._http.stream(method, url, headers=dict(headers), follow_redirects=False)

    def close(self) -> None:
        """Closes the `httpx.Client` this client made; one handed in is left open."""
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> Quillet:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
