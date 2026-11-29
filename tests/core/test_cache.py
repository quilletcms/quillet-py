import threading

from quilletcms._core.cache import CacheEntry, CacheStore, ResponseCache


class Clock:
    def __init__(self, at: float) -> None:
        self.at = at

    def __call__(self) -> float:
        return self.at


def test_stores_body_and_etag_and_reports_freshness_against_a_ttl() -> None:
    clock = Clock(1000.0)
    cache = ResponseCache(10, clock)
    entry = cache.set("u", {"a": 1}, 'W/"x"')
    assert cache.get("u") == CacheEntry(body={"a": 1}, etag='W/"x"', stored_at=1000.0)
    assert cache.is_fresh(entry, 0) is False
    assert cache.is_fresh(entry, 60) is True
    clock.at += 61
    assert cache.is_fresh(entry, 60) is False


def test_a_missing_url_is_none() -> None:
    assert ResponseCache().get("nope") is None


def test_evicts_the_least_recently_used_entry_past_the_bound() -> None:
    cache = ResponseCache(2)
    cache.set("a", 1, None)
    cache.set("b", 2, None)
    cache.get("a")  # a is now the most recent
    cache.set("c", 3, None)
    assert cache.get("b") is None
    entry = cache.get("a")
    assert entry is not None and entry.body == 1
    assert len(cache) == 2


def test_setting_an_existing_url_replaces_it_and_refreshes_its_order() -> None:
    cache = ResponseCache(2)
    cache.set("a", 1, None)
    cache.set("b", 2, None)
    cache.set("a", 10, "e")
    cache.set("c", 3, None)
    assert cache.get("b") is None
    entry = cache.get("a")
    assert entry is not None and (entry.body, entry.etag) == (10, "e")
    assert len(cache) == 2


def test_the_default_bound_is_a_thousand() -> None:
    cache = ResponseCache()
    for i in range(1001):
        cache.set(str(i), i, None)
    assert len(cache) == 1000
    assert cache.get("0") is None
    assert cache.get("1") is not None


def test_deletes_by_predicate_and_wholesale() -> None:
    cache = ResponseCache()
    cache.set("x?1", 1, None)
    cache.set("x?2", 2, None)
    cache.set("y", 3, None)
    cache.delete_where(lambda url: url.startswith("x?"))
    assert len(cache) == 1
    assert cache.get("y") is not None
    cache.clear()
    assert len(cache) == 0


def test_is_a_cache_store() -> None:
    store: CacheStore = ResponseCache()
    assert store.get("u") is None


def test_holds_up_under_concurrent_writers() -> None:
    cache = ResponseCache(50)

    def write(n: int) -> None:
        for i in range(500):
            cache.set(f"{n}/{i}", i, None)
            cache.get(f"{n}/{i // 2}")

    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(cache) == 50


def test_delete_where_lets_the_predicate_use_the_store() -> None:
    cache = ResponseCache()
    cache.set("a", 1, None)
    cache.set("b", 2, None)

    def stale(url: str) -> bool:
        entry = cache.get(url)
        return entry is not None and entry.body == 1

    cache.delete_where(stale)
    assert cache.get("a") is None
    assert cache.get("b") is not None
