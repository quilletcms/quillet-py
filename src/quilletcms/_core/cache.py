"""The client's response store: one entry per request URL, least recently used evicted."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass
class CacheEntry:
    body: Any
    etag: str | None
    stored_at: float


class CacheStore(Protocol):
    """What a client needs from a response store."""

    def get(self, url: str) -> CacheEntry | None: ...

    def set(self, url: str, body: Any, etag: str | None) -> CacheEntry: ...

    def is_fresh(self, entry: CacheEntry, ttl: float) -> bool: ...

    def delete_where(self, predicate: Callable[[str], bool]) -> None: ...

    def clear(self) -> None: ...


class ResponseCache:
    """An in-memory LRU bounded at `max_entries`, guarded by a lock for threaded clients."""

    def __init__(self, max_entries: int = 1000, now: Callable[[], float] = time.monotonic) -> None:
        self._entries: OrderedDict[str, CacheEntry] = OrderedDict()
        self._max = max_entries
        self._now = now
        self._lock = threading.Lock()

    def get(self, url: str) -> CacheEntry | None:
        with self._lock:
            entry = self._entries.get(url)
            if entry is not None:
                self._entries.move_to_end(url)
            return entry

    def set(self, url: str, body: Any, etag: str | None) -> CacheEntry:
        with self._lock:
            entry = CacheEntry(body=body, etag=etag, stored_at=self._now())
            self._entries[url] = entry
            self._entries.move_to_end(url)
            while len(self._entries) > self._max:
                self._entries.popitem(last=False)
            return entry

    def is_fresh(self, entry: CacheEntry, ttl: float) -> bool:
        """Fresh while younger than `ttl` seconds; a `ttl` of 0 is never fresh."""
        with self._lock:
            return ttl > 0 and self._now() - entry.stored_at < ttl

    def delete_where(self, predicate: Callable[[str], bool]) -> None:
        """The predicate runs outside the lock, so it may itself use the store."""
        with self._lock:
            urls = list(self._entries)
        doomed = [url for url in urls if predicate(url)]
        with self._lock:
            for url in doomed:
                self._entries.pop(url, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)
