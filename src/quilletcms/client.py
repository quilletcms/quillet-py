"""`Quillet`, the sync delivery client over `httpx.Client` (spec §5).

Every rule lives in `Engine` and `_core.tree`; this module only sends requests and sleeps.
"""

from __future__ import annotations

import builtins
import time
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager
from types import TracebackType
from typing import Unpack

import httpx

from quilletcms._core.cache import CacheStore, ResponseCache
from quilletcms._core.config import Config, load_config
from quilletcms._core.engine import DEFAULT, AssetHelpers, At, Default, Engine, Settings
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
from quilletcms._core.tree import WALK_DEPTH, boundary_folders, build_tree


class Quillet:
    """The delivery client. Create one per process and reuse it; it is safe across threads.

    `Quillet(**settings)` resolves its configuration with `load_config`. `cache=None`
    turns the response store off; by default the client has its own `ResponseCache`.
    An `http_client` handed in is used as is and left open by `close()`.
    """

    config: Config
    assets: AssetHelpers

    def __init__(
        self,
        *,
        http_client: httpx.Client | None = None,
        cache: CacheStore | None | Default = DEFAULT,
        _sleep: Callable[[float], None] = time.sleep,
        **settings: Unpack[Settings],
    ) -> None:
        self._setup(load_config(**settings), http_client, cache, _sleep)

    @classmethod
    def from_config(
        cls,
        config: Config,
        *,
        http_client: httpx.Client | None = None,
        cache: CacheStore | None | Default = DEFAULT,
        _sleep: Callable[[float], None] = time.sleep,
    ) -> Quillet:
        """A client for an already resolved configuration."""
        client = cls.__new__(cls)
        client._setup(config, http_client, cache, _sleep)
        return client

    def _setup(
        self,
        config: Config,
        http_client: httpx.Client | None,
        cache: CacheStore | None | Default,
        sleep: Callable[[float], None],
    ) -> None:
        self.config = config
        self._engine = Engine(config, ResponseCache() if cache is DEFAULT else cache)
        self._owns_http = http_client is None
        self._http = httpx.Client() if http_client is None else http_client
        self._sleep = sleep
        self.assets = AssetHelpers(resolve_markdown_url=self._engine.resolve_markdown_url)

    def _read(self, url: str, cacheable: bool) -> Json:
        engine = self._engine
        stored, headers = engine.begin(url, cacheable)
        if stored is not None:
            return stored
        attempt = 0
        while True:
            try:
                res = self._http.get(url, headers=headers, follow_redirects=False)
            except httpx.TransportError as cause:
                raise engine.network_error(url, cause) from cause
            wait = engine.retry_after(res.status_code, res.headers, attempt)
            if wait is None:
                return engine.finish(url, cacheable, res.status_code, res.headers, res.content)
            res.close()
            self._sleep(wait)
            attempt += 1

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
        return self._engine.document(self._read(url, cacheable), vars, missing)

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
        return Listing.from_wire(self._read(url, cacheable))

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
        return SearchResult.from_wire(self._read(url, cacheable))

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
        return self._engine.lake(self._read(url, cacheable), name, vars, missing)

    def _listings_under(
        self,
        prefix: str,
        locale: str | None,
        at: At,
        preview: str | None,
        depth: int | None,
        tags: Sequence[str] | None,
    ) -> builtins.list[Listing]:
        """Every listing under `prefix`, its own first, following a folder `WALK_DEPTH`
        down with a further listing unless the caller named a `depth`."""
        bounded = depth is not None
        reach = WALK_DEPTH if depth is None else depth

        def under(path: str) -> list[Listing]:
            listing = self.list(path, locale=locale, at=at, preview=preview, depth=reach, tags=tags)
            listings = [listing]
            if not bounded:
                for folder in boundary_folders(listing, path):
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
    ) -> Iterator[WalkEntry]:
        """Every document under `prefix` with its listing item, in listing order.

        Documents are fetched on a thread pool, at most `concurrency` outstanding; an
        error is raised at the entry it belongs to. Closing the iterator early cancels
        what has not started and waits for what has.
        """
        items = [
            item
            for listing in self._listings_under(prefix, locale, at, preview, depth, tags)
            for item in listing.items
        ]
        width = max(1, concurrency)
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
            for future in pending:
                future.cancel()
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

    def invalidate(self, key: str | None = None) -> None:
        """Drops what the store holds for `key` and every stored lake, or everything."""
        self._engine.invalidate(key)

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
