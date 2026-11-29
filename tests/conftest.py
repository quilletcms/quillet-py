from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest

from quilletcms import Quillet, load_config
from quilletcms._core.engine import DEFAULT
from tests.helpers import Recorder

T = TypeVar("T")

SECRET = "s3cr3t"
API = "https://cms.example.com"
BASE = f"{API}/d/v1/site/prod"


@pytest.fixture
def anyio_backend() -> str:
    """Async tests run on asyncio only."""
    return "asyncio"


@dataclass
class Harness:
    """A client over a recording `MockTransport`, and the waits it would have slept."""

    client: Quillet
    recorder: Recorder
    sleeps: list[float] = field(default_factory=lambda: [])

    @property
    def calls(self) -> list[httpx.Request]:
        return self.recorder.calls


MakeClient = Callable[..., Harness]


@pytest.fixture
def make_client(tmp_path: Path) -> Iterator[MakeClient]:
    """`make_client(handler, cache=..., **settings)`: settings are `load_config`'s keywords."""
    made: list[Harness] = []
    opened: list[httpx.Client] = []

    def make(
        handler: Callable[[httpx.Request], httpx.Response],
        *,
        cache: Any = DEFAULT,
        **settings: Any,
    ) -> Harness:
        config = load_config(
            api_url=API,
            project="site",
            env="prod",
            key_id="app_1",
            key_secret=SECRET,
            cwd=tmp_path,
            environ={},
            **settings,
        )
        recorder = Recorder(handler)
        sleeps: list[float] = []
        http = httpx.Client(transport=httpx.MockTransport(recorder))
        opened.append(http)
        client = Quillet.from_config(
            config,
            http_client=http,
            cache=cache,
            _sleep=sleeps.append,
        )
        harness = Harness(client, recorder, sleeps)
        made.append(harness)
        return harness

    yield make
    for harness in made:
        harness.client.close()
    for http in opened:
        http.close()


def run(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Calls a client method. Only the sync client exists yet; the async one will await here."""
    return fn(*args, **kwargs)


def collect(entries: Iterable[T], into: list[T] | None = None) -> list[T]:
    """Every entry of a walk, appended to `into` as it arrives: a failure keeps what came first."""
    out: list[T] = [] if into is None else into
    for entry in entries:
        out.append(entry)
    return out
