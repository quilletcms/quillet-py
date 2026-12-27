"""Every rule of a read that needs no network, shared by the sync and the async client.

A client asks the engine for a URL, then `begin`s the read (a fresh stored body or a
fallback, or the headers to send), sends the request, asks `retry_after` whether to send it
again, and hands the answer to `finish`, or a request that got none to `failed`. Only the
sending and the sleeping are the client's.
"""

from __future__ import annotations

import copy
import dataclasses
import enum
import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict, TypeVar, cast
from urllib.parse import urlsplit

import httpx

from quilletcms._core.assets import asset_url, convert_assets, proxy_path, signed_url, srcset
from quilletcms._core.cache import CacheEntry, CacheStore, ResponseCache
from quilletcms._core.config import AssetsConfig, Config, load_config
from quilletcms._core.errors import (
    NetworkError,
    QuilletError,
    QuilletTimeoutError,
    error_from_response,
    is_quillet_answer,
)
from quilletcms._core.fallback import Fallback, FallbackEvent, Status, read_snapshot
from quilletcms._core.interpolate import Missing, Vars, apply_vars, interpolate_value
from quilletcms._core.keys import assert_key, assert_lake_name, assert_prefix
from quilletcms._core.models import Document, Json, Lake, Listing, SearchResult
from quilletcms._core.urls import Query, basic_auth, delivery_url, retry_delay

T = TypeVar("T")

BUILT_CLIENT_TIMEOUT = 10.0
"""The timeout of the `httpx` client the SDK builds when `timeout` is not set, in seconds."""

# The phase of an `httpx.Timeout` each timeout error ran out of.
_PHASES: tuple[tuple[type[httpx.TimeoutException], str], ...] = (
    (httpx.ConnectTimeout, "connect"),
    (httpx.WriteTimeout, "write"),
    (httpx.PoolTimeout, "pool"),
)

# What `from_wire` can raise on a body of the wrong shape: a missing key, a field of the
# wrong type, a list where an object belongs, a value a constructor refuses.
_WRONG_SHAPE = (KeyError, TypeError, AttributeError, ValueError)

At = datetime | str | None
"""An instant to read as of: a timezone-aware `datetime`, or a string sent as written."""


class Default(enum.Enum):
    """The sentinel for "not given", so that `cache=None` (no store) differs from it."""

    DEFAULT = "DEFAULT"


DEFAULT = Default.DEFAULT


class Settings(TypedDict, total=False):
    """A client's keyword settings: `load_config`'s keywords."""

    api_url: str
    project: str
    env: str
    locale: str
    refs: int
    key_id: str
    key_secret: str
    cache_ttl: float
    assets: Mapping[str, Any] | AssetsConfig
    retry_attempts: int
    timeout: float | None
    fallback_stale: bool
    fallback_backoff: float
    snapshot: str | os.PathLike[str] | None
    on_fallback: Callable[[FallbackEvent], None] | None
    cwd: Path
    environ: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class AssetHelpers:
    """`q.assets`: the asset URL helpers, and the client's Markdown asset resolver."""

    resolve_markdown_url: Callable[[Mapping[str, str]], str]
    url = staticmethod(asset_url)
    signed_url = staticmethod(signed_url)
    srcset = staticmethod(srcset)


@dataclass(frozen=True, slots=True)
class Begun:
    """A read between `Engine.begin` and `Engine.finish`.

    `stored` is a copy of a fresh stored body, or of the read's fallback inside the
    back-off window: nothing need be sent. Otherwise the request goes to `url` with
    `headers`, and `entry` is the stale entry it revalidates.
    """

    url: str
    cacheable: bool
    headers: dict[str, str] = dataclasses.field(repr=False)  # the Authorization value
    stored: Json | None = None
    entry: CacheEntry | None = None


def iso_instant(at: datetime) -> str:
    """What JavaScript's `toISOString` writes for a timezone-aware `at`: UTC, milliseconds,
    `Z`."""
    return at.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _iso(at: At) -> str | None:
    if not isinstance(at, datetime):
        return at
    if at.utcoffset() is None:
        raise QuilletError("at must be timezone-aware", status=0, code="invalid_at")
    return iso_instant(at)


def _header(headers: Mapping[str, str], name: str) -> str | None:
    return next((v for k, v in headers.items() if k.lower() == name), None)


def _seconds(value: float) -> str:
    """A number of seconds as configured: `10`, not `10.0`."""
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def _tags(tags: Sequence[str] | None) -> str | None:
    # A `str` is a `Sequence[str]` too: `tags="guide"` is one tag, not five letters.
    if tags is None or isinstance(tags, str):
        return tags
    return ",".join(tags)


class Engine:
    """URLs, the store, retry decisions, errors and shaping, for one configuration."""

    config: Config
    assets: AssetHelpers

    def __init__(
        self,
        config: Config,
        cache: CacheStore | None | Default = DEFAULT,
        now: Callable[[], float] = time.time,
    ) -> None:
        """`cache` not given is a fresh `ResponseCache`; `None` is no store. `now` is the
        clock of the back-off window and of `status()`, in seconds. The snapshot, if the
        configuration names one, is read and checked here."""
        self.config = config
        self._cache = ResponseCache() if cache is DEFAULT else cache
        self._authorization = basic_auth(config.key_id, config.key_secret)
        self.assets = AssetHelpers(resolve_markdown_url=self.resolve_markdown_url)
        snapshot = (
            None
            if config.snapshot is None
            else read_snapshot(config.snapshot, project=config.project, env=config.env)
        )
        self._fallback = Fallback(
            stale=config.fallback_stale,
            backoff=config.fallback_backoff,
            snapshot=snapshot,
            now=now,
            on_fallback=config.on_fallback,
        )

    @classmethod
    def resolve(
        cls,
        config: Config | None,
        settings: Settings,
        cache: CacheStore | None | Default,
        now: Callable[[], float] = time.time,
    ) -> Engine:
        """The engine for a client: `config` as given, else `load_config(**settings)`."""
        return cls(load_config(**settings) if config is None else config, cache, now)

    @property
    def client_timeout(self) -> float | None:
        """The timeout of the `httpx` client the SDK builds: the setting (`None` for none
        when it is 0), else `BUILT_CLIENT_TIMEOUT`."""
        timeout = self.config.timeout
        return BUILT_CLIENT_TIMEOUT if timeout is None else timeout or None

    def read_timeout(self, client_timeout: httpx.Timeout) -> httpx.Timeout:
        """The timeout a read is sent with: the setting when one is set (none when it is 0),
        else `client_timeout`, the `httpx` client's own."""
        timeout = self.config.timeout
        return client_timeout if timeout is None else httpx.Timeout(timeout or None)

    def _url(self, path: str, query: Query | None = None) -> str:
        c = self.config
        return delivery_url(c.api_url, c.project, c.env, path, query)

    def _locale(self, locale: str | None) -> str | None:
        return self.config.locale if locale is None else locale

    # --- URLs ---------------------------------------------------------------------------

    def get_request(
        self,
        key: str,
        *,
        locale: str | None = None,
        at: At = None,
        preview: str | None = None,
        refs: int | None = None,
    ) -> tuple[str, bool]:
        assert_key(key)
        when = _iso(at)
        url = self._url(
            f"/content/{key}",
            {
                "locale": self._locale(locale),
                "at": when,
                "preview": preview,
                "refs": self.config.refs if refs is None else refs,
            },
        )
        return url, when is None and preview is None

    def list_request(
        self,
        prefix: str = "",
        *,
        locale: str | None = None,
        at: At = None,
        preview: str | None = None,
        depth: int | None = None,
        tags: Sequence[str] | None = None,
    ) -> tuple[str, bool]:
        assert_prefix(prefix)
        when = _iso(at)
        url = self._url(
            "/list",
            {
                "prefix": prefix or None,
                "locale": self._locale(locale),
                "at": when,
                "preview": preview,
                "depth": depth,
                "tags": _tags(tags),
            },
        )
        return url, when is None and preview is None

    def search_request(
        self,
        q: str,
        *,
        locale: str | None = None,
        prefix: str | None = None,
        tags: Sequence[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> tuple[str, bool]:
        if prefix is not None:
            assert_prefix(prefix)
        url = self._url(
            "/search",
            {
                "q": q,
                "locale": self._locale(locale),
                "prefix": prefix or None,
                "tags": _tags(tags),
                "limit": limit,
                "offset": offset,
            },
        )
        return url, True

    def lake_request(self, name: str, *, locale: str | None = None) -> tuple[str, bool]:
        assert_lake_name(name)
        return self._url(f"/lake/{name}", {"locale": self._locale(locale)}), True

    # --- the read cycle -----------------------------------------------------------------
    #
    # A stored body is never handed to a caller: the store keeps its own copy and every
    # read answers a fresh one, so a caller that edits what it was given cannot corrupt
    # what the next read is served.

    def _store(self, cacheable: bool) -> CacheStore | None:
        return self._cache if cacheable else None

    def begin(self, url: str, cacheable: bool) -> Begun:
        """The read of `url`: a copy of a fresh stored body, or inside the back-off window of
        its fallback (send nothing); else the headers to send and the stale entry, if any,
        that the request revalidates."""
        headers = {"Authorization": self._authorization, "Accept": "application/json"}
        store = self._store(cacheable)
        entry = store.get(url) if store is not None else None
        if entry is not None and store is not None and store.is_fresh(entry, self.config.cache_ttl):
            self._fallback.touch(url)
            return Begun(url, cacheable, headers, stored=copy.deepcopy(entry.body))
        early = self._fallback.during_backoff(url) if cacheable else None
        if early is not None:
            return Begun(url, cacheable, headers, stored=early.body)
        if entry is None or store is None:
            return Begun(url, cacheable, headers)
        if entry.etag:
            headers["If-None-Match"] = entry.etag
        return Begun(url, cacheable, headers, entry=entry)

    def stored(self, read: Begun, shape: Callable[[Json], T]) -> T:
        """What `begin` answered without the network, passed through `shape`."""
        return self._shape(read.stored, shape, "An answer kept for this read")

    def retry_after(self, status: int, headers: Mapping[str, str], attempt: int) -> float | None:
        """Seconds to wait before sending again, or `None` to take this answer.

        429 and 503 are retried `retry_attempts` times; every read is a GET.
        """
        if status not in (429, 503) or attempt >= self.config.retry_attempts:
            return None
        return retry_delay(_header(headers, "retry-after"), attempt)

    def finish(
        self,
        read: Begun,
        status: int,
        headers: Mapping[str, str],
        body: bytes,
        shape: Callable[[Json], T],
    ) -> T:
        """The answer, parsed and passed through `shape` (stored when cacheable), or an
        error. A 304 answers the entry the read began with — even if the store has dropped
        it since — and stores it again, so its freshness restarts; a 304 with no entry is
        an error. A body `shape` cannot read is an `invalid_response` and is never stored,
        so only answers that were read once are ever answered from the store."""
        store = self._store(read.cacheable)
        url = read.url
        if status == 304 and store is not None and read.entry is not None:
            entry = read.entry
            store.set(url, entry.body, entry.etag)
            self._fallback.succeeded(url, entry.body, read.cacheable)
            return shape(copy.deepcopy(entry.body))
        if not 200 <= status < 300:
            error = error_from_response(status, headers, body, self.config.key_secret)
            return self.failed(read, error, shape, own=is_quillet_answer(body))
        try:
            parsed: object = json.loads(body)
        except ValueError:
            parsed = None  # an HTML page from a proxy in front of the CMS, say
        if not isinstance(parsed, dict):
            raise QuilletError(
                f"Quillet answered {status} with a body that is not a JSON object",
                status=status,
                code="invalid_response",
            )
        answer = cast(dict[str, Json], parsed)
        # Copied before shaping, so the store and the last good answers keep the body exactly
        # as it arrived. Neither changes it in place, so they may share the copy.
        keep = store is not None or self._fallback.keeps(read.cacheable)
        kept = copy.deepcopy(answer) if keep else None
        shaped = self._shape(answer, shape, f"Quillet answered {status} with a body", status)
        if store is not None:
            store.set(url, kept, _header(headers, "etag"))
        self._fallback.succeeded(url, kept, read.cacheable)
        return shaped

    def _shape(self, raw: Json, shape: Callable[[Json], T], what: str, status: int = 0) -> T:
        try:
            return shape(raw)
        except _WRONG_SHAPE:
            raise QuilletError(
                f"{what} that is not the expected shape",
                status=status,
                code="invalid_response",
            ) from None

    def failed(
        self, read: Begun, error: QuilletError, shape: Callable[[Json], T], *, own: bool = False
    ) -> T:
        """The read's fallback, passed through `shape`, when `error` is an outage and the
        read has one; else `error` is raised. An answer below 500 ends an outage, and a 401,
        403, 404 or 410 withdraws the read from its fallbacks when it is Quillet's own (`own`:
        its body is Quillet's error envelope, a JSON object with a string `error`). The same
        status from something in front of Quillet, such as a proxy's HTML page, or with a
        body that is empty or was cut off, withdraws nothing."""
        served = self._fallback.failed(read.url, error, read.cacheable, own=own)
        if served is None:
            raise error
        return self._shape(served.body, shape, "An answer kept for this read")

    def body_lost(self, status: int, cause: httpx.RequestError) -> bool:
        """Whether a body the network cut off fails the read: a good answer's does, and so
        does any that ran out of time. An error answer's status alone decides what it means,
        so it is read as if it had no body."""
        return 200 <= status < 300 or isinstance(cause, httpx.TimeoutException)

    def network_error(self, url: str, cause: BaseException, timeout: httpx.Timeout) -> NetworkError:
        """A request that got no answer, naming the origin and nothing more: a
        `QuilletTimeoutError` when it ran out of time, naming the second of `timeout`, the one
        the read was sent with, for the phase that ran out."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if isinstance(cause, httpx.TimeoutException):
            phase = next((name for kind, name in _PHASES if isinstance(cause, kind)), "read")
            # A phase with no timeout cannot run out; it is shown as 0, as `timeout=0` is.
            seconds = _seconds(timeout.as_dict()[phase] or 0)
            error: NetworkError = QuilletTimeoutError(f"{origin} did not answer within {seconds} s")
        else:
            error = NetworkError(f"Could not reach {origin}")
        error.__cause__ = cause
        return error

    def status(self) -> Status:
        """Whether the client is answering through an outage, since when, and with what."""
        return self._fallback.status()

    # --- shaping ------------------------------------------------------------------------

    # A client reads an answer through one of these as it arrives, before it is stored;
    # `vars` are applied afterwards, so a missing variable never keeps an answer out.

    def document(self, raw: Json) -> Document:
        """A delivered document with its assets converted."""
        doc = Document.from_wire(raw)
        return dataclasses.replace(doc, content=convert_assets(doc.content, self.config.assets))

    def document_vars(self, doc: Document, vars: Vars | None, missing: Missing) -> Document:
        """`doc` with `vars` applied."""
        return doc if vars is None else apply_vars(doc, vars, missing)

    def listing(self, raw: Json) -> Listing:
        """A delivered listing."""
        return Listing.from_wire(raw)

    def search_result(self, raw: Json) -> SearchResult:
        """A delivered page of search hits."""
        return SearchResult.from_wire(raw)

    def lake(self, raw: Json) -> Lake:
        """A lake with its fields' assets converted."""
        lake = Lake.from_wire(raw)
        fields = convert_assets(lake.fields, self.config.assets)
        return dataclasses.replace(lake, fields=cast(dict[str, Json], fields))

    def lake_vars(self, lake: Lake, name: str, vars: Vars | None, missing: Missing) -> Lake:
        """`lake` with `vars` applied; a missing variable is reported as `_lakes/<name>` at
        its path in `fields`."""
        if vars is None:
            return lake
        fields = interpolate_value(lake.fields, vars, missing, key=f"_lakes/{name}")
        return dataclasses.replace(lake, fields=cast(dict[str, Json], fields))

    def invalidate(self, key: str | None = None) -> None:
        """Drops what the store holds for `key`, or everything when no key is given.

        A key also drops every stored lake: any copy may sit in any lake and the
        client cannot tell which. `_lakes/<name>`, a webhook's key for a lake, is
        covered by the same rule. The last good answers `fallback_stale` keeps are never
        touched.
        """
        if self._cache is None:
            return
        if key is None:
            self._cache.clear()
            return
        base = self._url(f"/content/{key}")
        lakes = self._url("/lake/")
        self._cache.delete_where(
            lambda url: url == base or url.startswith(f"{base}?") or url.startswith(lakes)
        )

    def resolve_markdown_url(self, ref: Mapping[str, str]) -> str:
        """Where a Markdown body's `/d/v1/<slug>/assets/<id>` is served from.

        The site's own `<assets.path>/<id>` when public files are proxied, else the path
        against the CMS this client reads from. Markdown may only name public files.
        """
        assets = self.config.assets
        if assets.mode == "proxy" and assets.proxy_public:
            return proxy_path(assets, ref["id"])
        return f"{self.config.api_url.rstrip('/')}{ref['path']}"
