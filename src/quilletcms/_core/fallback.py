"""The outage fallback: the key a read is filed under in a snapshot, the snapshot file, and
the ladder of one client (its last good answers, its withdrawn reads, its back-off window and
its status). Nothing here touches the network."""

from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from quilletcms._core.errors import ConfigError, NetworkError, QuilletError

FallbackSource = Literal["stale", "snapshot"]
"""What a read was answered from instead of the network."""


@dataclass(frozen=True, slots=True)
class FallbackEvent:
    """Handed to `on_fallback` each time a read is answered from a fallback instead of the
    network: where the answer came from (`"stale"`, the last good answer, or `"snapshot"`),
    the request URL it stands in for (which carries no credential), and the error of the
    outage it covers, the one the read would otherwise have raised."""

    source: FallbackSource
    url: str
    error: QuilletError


@dataclass(frozen=True, slots=True)
class Status:
    """`client.status()`. `degraded` is true from the first outage until Quillet next
    answers a read with a status below 500; `since` is when that outage began (the client's
    clock, seconds since the epoch) and `last_error` its most recent error. Such an answer
    resets all three: `Status(degraded=False, since=None, last_error=None)`."""

    degraded: bool
    since: float | None
    last_error: QuilletError | None


# `/d/v1/<project>/<env>`, the first one in a path, and what follows it.
_DELIVERY_ROOT = re.compile(r"/d/v1/[^/]+/[^/]+(.*)\Z", re.DOTALL)


def snapshot_key(url: str) -> str:
    """The key a read is filed under in a snapshot: the same for the same request whatever
    the origin, so a snapshot made against one CMS address serves a client configured with
    another, and, for a request URL as a client builds it, the same string the JavaScript
    client's `snapshotKey` gives.

    1. Path. The URL's path as written, percent-encoded and never decoded. From the first
       `/d/v1/` followed by two non-empty segments (the project and the environment), only
       what follows the second is kept; with no such segment, the whole path. So
       `/d/v1/acme/main/content/guides/intro` gives `/content/guides/intro`.
    2. Query. The query string without its `?`, split on `&`, empty pieces dropped. A
       piece's name is the text before its first `=` (the whole piece when it has none), its
       value the text after. The pieces are sorted by name, then by value, compared in their
       encoded form character by character (for that ASCII text, byte order; never locale
       order), and joined with `&`, each unchanged.
    3. The key is the path, then `?` and the sorted pieces when at least one is left.

    The client encodes each query value as `application/x-www-form-urlencoded`: a space as
    `+`, every UTF-8 byte but ASCII letters, digits and `*-._` as `%XX` in upper-case hex.
    `/content/guides/intro?refs=3` and `/lake/web?locale=uk-UA` are two such keys.
    """
    parts = urlsplit(url)
    root = _DELIVERY_ROOT.search(parts.path)
    path = parts.path if root is None else root.group(1)
    pieces = [piece for piece in parts.query.split("&") if piece]
    pieces.sort(key=lambda piece: (piece.split("=", 1)[0], piece.partition("=")[2]))
    return f"{path}?{'&'.join(pieces)}" if pieces else path


def is_outage(error: BaseException) -> bool:
    """Whether a failed read means Quillet is down rather than that it answered no: a
    `NetworkError` (a timeout among them) or a status of 500 or above, once the retries are
    spent. A 4xx is an answer."""
    return isinstance(error, NetworkError) or (
        isinstance(error, QuilletError) and error.status >= 500
    )


def _refused(message: str, path: Path) -> ConfigError:
    return ConfigError(message, {"file": str(path), "problems": [message]})


def read_snapshot(path: str | os.PathLike[str], *, project: str, env: str) -> dict[str, Any]:
    """The snapshot at `path`, checked as the JavaScript client's `loadSnapshot` checks it
    and refused in the same sentences, each naming the path: a file that does not exist or
    cannot be read, one that is not JSON, one that is not an object of `format` 1 (`1.0` is
    the same number in JSON; `true` is not), one taken for another project or environment,
    and one whose `entries` is missing or not an object, in that order. Each is a
    `ConfigError`. `path` is used as given; `load_config` has made it absolute."""
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise _refused(f"The snapshot at {file} does not exist.", file) from None
    except (OSError, UnicodeDecodeError):
        raise _refused(f"The snapshot at {file} could not be read.", file) from None
    try:
        raw: object = json.loads(text)
    except ValueError:
        raise _refused(f"The snapshot at {file} is not valid JSON.", file) from None
    form = cast(dict[str, Any], raw).get("format") if isinstance(raw, dict) else None
    if not (is_number(form) and form == 1):
        raise _refused(f"The snapshot at {file} is not format 1.", file)
    snapshot = cast(dict[str, Any], raw)
    taken_for = (snapshot.get("project"), snapshot.get("env"))
    if taken_for != (project, env):
        raise _refused(
            f"The snapshot at {file} is for {taken_for[0]}/{taken_for[1]}, not {project}/{env}.",
            file,
        )
    if not isinstance(snapshot.get("entries"), dict):
        raise _refused(f"The snapshot at {file} has no entries object.", file)
    return snapshot


def is_number(value: object) -> bool:
    """An `int` or a `float`, never a `bool`: JSON's number."""
    return isinstance(value, int | float) and not isinstance(value, bool)


# Answers that say a read is gone for this key: its fallbacks must not bring it back.
_WITHDRAWN = frozenset({401, 403, 404, 410})

LAST_GOOD_MAX = 1000
"""How many last good answers `fallback_stale` keeps, like the response cache's bound."""


@dataclass(frozen=True, slots=True)
class Served:
    """An answer from a fallback, a copy of what was kept."""

    body: Any


@dataclass(frozen=True, slots=True)
class _Found:
    event: FallbackEvent
    body: Any


class Fallback:
    """The outage ladder of one client. The client tells it what each read did and asks it
    what to answer; it never touches the network. Its state is guarded by a lock, so the
    threads of a sync client share it."""

    def __init__(
        self,
        *,
        stale: bool,
        backoff: float,
        snapshot: Mapping[str, Any] | None,
        now: Callable[[], float],
        on_fallback: Callable[[FallbackEvent], None] | None = None,
    ) -> None:
        """`snapshot` is a snapshot object; one whose `entries` is missing or not an object
        holds nothing. `now` is the clock, in seconds."""
        entries = None if snapshot is None else snapshot.get("entries")
        self._entries = cast(dict[str, Any], entries) if isinstance(entries, dict) else None
        # Kept only when it can be used: a client without `stale` holds nothing extra.
        self._last_good: OrderedDict[str, Any] | None = OrderedDict() if stale else None
        # Snapshot keys of reads that were withdrawn, until they answer again. Only a key the
        # snapshot holds is marked, so the set is never larger than the snapshot.
        self._withdrawn: set[str] = set()
        self._backoff = backoff
        self._now = now
        self._on_fallback = on_fallback
        self._since: float | None = None
        self._last_error: QuilletError | None = None
        self._window_ends = 0.0
        self._lock = threading.Lock()

    def _in_snapshot(self, key: str) -> bool:
        return self._entries is not None and key in self._entries

    def _find(self, url: str) -> _Found | None:
        """The read's fallback, the last good answer first; called with the lock held. What
        was kept is never changed in place, only replaced, so it is copied after release."""
        if self._last_error is None:
            return None
        if self._last_good is not None and url in self._last_good:
            self._last_good.move_to_end(url)
            return _Found(FallbackEvent("stale", url, self._last_error), self._last_good[url])
        key = snapshot_key(url)
        if self._in_snapshot(key) and key not in self._withdrawn:
            entries = cast(dict[str, Any], self._entries)
            return _Found(FallbackEvent("snapshot", url, self._last_error), entries[key])
        return None

    def _serve(self, found: _Found | None) -> Served | None:
        """A copy of what was found, once `on_fallback` is told; called with the lock
        released, so the listener may itself ask for `status()`."""
        if found is None:
            return None
        if self._on_fallback is not None:
            # A listener's own failure must not turn a served page into a failed one.
            with contextlib.suppress(Exception):
                self._on_fallback(found.event)
        return Served(copy.deepcopy(found.body))

    def _recover(self) -> None:
        self._since = None
        self._last_error = None
        self._window_ends = 0.0

    def touch(self, url: str) -> None:
        """A fresh response-cache hit: the read's last good answer becomes the most recently
        used."""
        with self._lock:
            if self._last_good is not None and url in self._last_good:
                self._last_good.move_to_end(url)

    def during_backoff(self, url: str) -> Served | None:
        """Inside the back-off window, the read's fallback (`on_fallback` is told); else
        `None`, and the read goes to the network."""
        with self._lock:
            found = self._find(url) if self._now() < self._window_ends else None
        return self._serve(found)

    def keeps(self, cacheable: bool) -> bool:
        """Whether a good answer to a read is kept as its last good one."""
        return cacheable and self._last_good is not None

    def succeeded(self, url: str, body: Any, cacheable: bool) -> None:
        """A good answer: `body` is kept as the read's last good one when `keeps(cacheable)`,
        the read is no longer withdrawn, and the outage is over. `body` must be a copy no
        caller holds; it is never changed in place."""
        with self._lock:
            if cacheable and self._last_good is not None:
                self._last_good[url] = body
                self._last_good.move_to_end(url)
                while len(self._last_good) > LAST_GOOD_MAX:
                    self._last_good.popitem(last=False)
            if self._withdrawn:
                self._withdrawn.discard(snapshot_key(url))
            self._recover()

    def failed(
        self, url: str, error: BaseException, cacheable: bool, *, own: bool = False
    ) -> Served | None:
        """A failed read. On an outage, the fallback to answer with (for a cacheable read),
        or `None` to raise. An answer below 500 ends the outage, and a 401, 403, 404 or 410
        withdraws the read when `own`: the answer is Quillet's own, its body Quillet's error
        envelope (a JSON object with a string `error`). The same status with any other body
        (a proxy's HTML page, an empty body, one cut off) withdraws nothing, so a 404 from an
        ingress at the start of an outage keeps the fallbacks. Anything else changes
        nothing."""
        found: _Found | None = None
        with self._lock:
            if isinstance(error, QuilletError) and is_outage(error):
                at = self._now()
                if self._since is None:
                    self._since = at
                self._last_error = error
                self._window_ends = at + self._backoff
                found = self._find(url) if cacheable else None
            elif isinstance(error, QuilletError) and 0 < error.status < 500:
                self._recover()
                if own and error.status in _WITHDRAWN:
                    if self._last_good is not None:
                        self._last_good.pop(url, None)
                    key = snapshot_key(url)
                    if self._in_snapshot(key):
                        self._withdrawn.add(key)
        return self._serve(found)

    def status(self) -> Status:
        """Whether the client is answering through an outage, since when, and with what."""
        with self._lock:
            return Status(self._since is not None, self._since, self._last_error)
