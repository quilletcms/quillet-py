"""Against a live CMS, only when every `QUILLET_SMOKE_*` variable is set."""

import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

from quilletcms import AsyncQuillet, Quillet, WalkEntry
from tests.conftest import close, run

VARIABLES = ("URL", "PROJECT", "ENV", "KEY_ID", "KEY_SECRET")
ENABLED = all(os.environ.get(f"QUILLET_SMOKE_{name}") for name in VARIABLES)

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        not ENABLED,
        reason="smoke: QUILLET_SMOKE_URL, _PROJECT, _ENV, _KEY_ID and _KEY_SECRET are not all set",
    ),
]


@dataclass
class Live:
    """A client against the live CMS, and the status of every answer it was given."""

    client: Quillet | AsyncQuillet
    statuses: list[int] = field(default_factory=lambda: [])


@pytest.fixture(params=["sync", "async"])
async def live(request: pytest.FixtureRequest) -> AsyncIterator[Live]:
    e = os.environ
    settings = {
        "api_url": e["QUILLET_SMOKE_URL"],
        "project": e["QUILLET_SMOKE_PROJECT"],
        "env": e["QUILLET_SMOKE_ENV"],
        "key_id": e["QUILLET_SMOKE_KEY_ID"],
        "key_secret": e["QUILLET_SMOKE_KEY_SECRET"],
        # Nothing from this machine's own configuration.
        "cwd": Path("/"),
        "environ": {},
    }
    statuses: list[int] = []

    def seen(response: httpx.Response) -> None:
        statuses.append(response.status_code)

    async def seen_async(response: httpx.Response) -> None:
        statuses.append(response.status_code)

    client: Quillet | AsyncQuillet
    if request.param == "sync":
        http = httpx.Client(event_hooks={"response": [seen]})
        client = Quillet(http_client=http, **settings)
    else:
        http = httpx.AsyncClient(event_hooks={"response": [seen_async]})
        client = AsyncQuillet(http_client=http, **settings)
    yield Live(client, statuses)
    await close(client)
    await close(http)


async def test_lists_gets_and_revalidates_with_a_304(live: Live) -> None:
    q = live.client
    listing = await run(q.list, "")
    if not listing.items:
        pytest.skip("the environment has no document at its root")
    key = listing.items[0].key
    first = await run(q.get, key)
    assert first.key == key
    before = len(live.statuses)
    second = await run(q.get, key)
    assert live.statuses[before:] == [304]
    assert second.content == first.content


async def test_walks_the_first_folder(live: Live) -> None:
    q = live.client
    listing = await run(q.list, "")
    if not listing.folders:
        pytest.skip("the environment has no folder at its root")
    entries: list[WalkEntry] = []
    prefix = listing.folders[0].path
    if isinstance(q, AsyncQuillet):
        walk = q.walk(prefix, concurrency=2)
        async for entry in walk:
            entries.append(entry)
            if len(entries) == 3:
                break
        await walk.aclose()
    else:
        sync_walk = q.walk(prefix, concurrency=2)
        for entry in sync_walk:
            entries.append(entry)
            if len(entries) == 3:
                break
        sync_walk.close()
    assert entries
    for entry in entries:
        assert entry.document.key == entry.item.key
