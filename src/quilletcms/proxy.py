"""The private-file proxy's rules, with no I/O and no framework (spec §6.1).

An adapter asks `plan_request` what to send upstream (or what to answer at once),
sends it, and asks `plan_response` what to answer the reader with. Every rule lives
here, so the Django and the Starlette adapters only move bytes.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from urllib.parse import quote_plus

from quilletcms._core.body import ASSET_ID_PATTERN
from quilletcms._core.config import Config
from quilletcms._core.urls import basic_auth


@dataclass(frozen=True)
class Upstream:
    """The request to send to the delivery API. Its `repr` leaves out `headers`, which
    carry the delivery key."""

    method: str
    url: str
    headers: dict[str, str] = field(repr=False)


@dataclass(frozen=True)
class Answer:
    """What to answer the reader with; the upstream body follows only when `send_body`.

    `headers` is read-only, since one `Answer` (such as `BAD_GATEWAY`) is shared by every
    thread; an adapter copies it into its framework's response.
    """

    status: int
    headers: Mapping[str, str]
    send_body: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "headers", MappingProxyType(dict(self.headers)))


# The serving headers a reader is allowed to see (spec §5.3 of the JS SDK).
_FORWARDED = (
    "content-type",
    "content-length",
    "content-range",
    "accept-ranges",
    "etag",
    "content-disposition",
    "x-content-type-options",
    # The CMS sets this on an SVG so that a script inside it cannot run on the
    # reader's origin. Proxied onto the site's own origin, that matters more.
    "content-security-policy",
)
_PASS_THROUGH = frozenset({200, 206, 304, 416})
# The reader learns nothing about why: no right to the file and no such file look the same.
_HIDDEN = frozenset({401, 403, 404})
# `if-range` travels with `range`: without it the upstream cannot tell a resumed
# download from a fresh one and would answer the wrong bytes.
_REQUEST_HEADERS = ("range", "if-none-match", "if-range")
_QUERY = ("w", "f")
# A quoted value (`no-cache="a, b"`) may hold commas and directive names of its own.
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')

_log = logging.getLogger("quilletcms")


def _is_public(cache_control: str) -> bool:
    """Whether `public` is one of the directives, wherever it stands among them."""
    directives = _QUOTED.sub('""', cache_control).split(",")
    return any(d.split("=", 1)[0].strip().lower() == "public" for d in directives)


_reported: set[int] = set()
_reported_lock = threading.Lock()


def _bare(status: int, **headers: str) -> Answer:
    return Answer(status, {"cache-control": "no-store", **headers}, False)


BAD_GATEWAY: Answer = _bare(502)
"""The answer to a transport failure while reaching the upstream."""


def _form_encode(text: str) -> str:
    # What JS `URLSearchParams` writes: `*-._` and alphanumerics kept, space as `+`.
    return quote_plus(text, safe="*").replace("~", "%7E")


def _lower(headers: Mapping[str, str]) -> dict[str, str]:
    return {name.lower(): value for name, value in headers.items()}


def plan_request(
    config: Config,
    method: str,
    asset_id: str,
    query: Mapping[str, str],
    headers: Mapping[str, str],
) -> Upstream | Answer:
    """The upstream request for a reader's `method` on `asset_id`, or the answer to give
    without one: 405 for a method other than `GET` and `HEAD`, 404 for a malformed id."""
    if method not in ("GET", "HEAD"):
        return _bare(405, allow="GET, HEAD")
    if ASSET_ID_PATTERN.fullmatch(asset_id) is None:
        return _bare(404)
    url = f"{config.api_url.rstrip('/')}/d/v1/{config.project}/assets/{asset_id}"
    pairs = [f"{name}={_form_encode(query[name])}" for name in _QUERY if name in query]
    if pairs:
        url = f"{url}?{'&'.join(pairs)}"
    incoming = _lower(headers)
    out = {
        "authorization": basic_auth(config.key_id, config.key_secret),
        # `httpx` asks for gzip by default, and the raw bytes are forwarded without a
        # Content-Encoding: a compressed body would reach the reader corrupted, and
        # byte ranges would count compressed bytes.
        "accept-encoding": "identity",
    }
    for name in _REQUEST_HEADERS:
        if name in incoming:
            out[name] = incoming[name]
    return Upstream(method, url, out)


def plan_response(
    config: Config, method: str, asset_id: str, status: int, headers: Mapping[str, str]
) -> Answer:
    """The answer to the reader for an upstream `status` and `headers`.

    200, 206, 304 and 416 pass through with the allow-listed headers; 401, 403 and 404
    become a bare 404; anything else is a bare 502, logged once per status per process.
    """
    if status in _HIDDEN:
        return _bare(404)
    if status not in _PASS_THROUGH:
        with _reported_lock:
            first = status not in _reported
            _reported.add(status)
        if first:
            _log.warning("quillet asset proxy: upstream answered %s for %s", status, asset_id)
        return BAD_GATEWAY
    upstream = _lower(headers)
    out = {name: upstream[name] for name in _FORWARDED if name in upstream}
    # A 304 carries no body, so an upstream Content-Length would only mislead.
    if status == 304:
        out.pop("content-length", None)
    cache = upstream.get("cache-control", "")
    out["cache-control"] = (
        cache if _is_public(cache) else f"private, max-age={config.assets.max_age}"
    )
    return Answer(status, out, method != "HEAD" and status != 304)


def _reset_reported() -> None:  # pyright: ignore[reportUnusedFunction]
    """Forgets which statuses were logged. For tests."""
    with _reported_lock:
        _reported.clear()
