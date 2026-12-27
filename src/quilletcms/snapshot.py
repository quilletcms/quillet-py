"""The snapshot file: written from the CMS's answers by `write_snapshot` (what
`quilletcms snapshot` runs), read back by `load_snapshot` and by a client's `snapshot`
setting, which answer a read from it while Quillet is down."""

from __future__ import annotations

import contextlib
import json
import os
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from quilletcms._core.errors import ConfigError
from quilletcms._core.fallback import read_snapshot, snapshot_key
from quilletcms._core.models import Json

if TYPE_CHECKING:
    from quilletcms.client import Quillet


def load_snapshot(path: str | os.PathLike[str], *, project: str, env: str) -> dict[str, object]:
    """The snapshot file at `path`, for a client of `project` and `env`, as the JavaScript
    SDK's `loadSnapshot` returns it: the whole object, `format`, `project`, `env`,
    `createdAt` (when it was taken) and `entries` (each answer filed under its
    `snapshot_key`). A relative `path` is taken from the working directory.

    Refused with a `ConfigError`, each naming the absolute path, in the JavaScript SDK's
    words: a file that does not exist or cannot be read, one that is not JSON, one whose
    `format` is not 1, one taken for another project or environment, and one whose `entries`
    is missing or not an object. It is the check a client's `snapshot` setting makes when
    the client is built."""
    return read_snapshot(Path(os.path.abspath(path)), project=project, env=env)


def write_snapshot(
    client: Quillet,
    *,
    out: str | os.PathLike[str],
    lakes: Sequence[str],
    keys: Sequence[str],
    locales: Sequence[str],
    _now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """Reads each lake and each document key once per locale through `client`, and writes
    the answers to `out` as a snapshot for the `snapshot` setting to name. Returns how many
    entries were written.

    An empty `locales` reads in the client's configured locale (or none); a lake, key or
    locale given twice is read once, and a `str` is one name, not a list of letters. A
    document is read with the configured `refs`. Every read is sent with the client's
    delivery key, timeout and retries, and is never answered from its response store or its
    own fallback. Each entry is the answer's JSON body, filed under the `snapshot_key` of
    its URL, so a client on any origin finds it.

    All or nothing: the reads run one at a time, and the first that fails is raised before
    anything is written. A lake name or key the CMS would refuse is raised before any read,
    and so is a call with neither lakes nor keys (a `ConfigError`). A relative `out` is
    taken from the working directory and its directory is created; the file is written to
    `<out>.<pid>.tmp` beside it and renamed over `out`, so a reader never sees half a file.

    For the JSON the CMS sends, the bytes are the JavaScript SDK's: JSON with a two-space
    indent and one trailing newline, non-ASCII written as it is; `format`, `project`, `env`,
    `createdAt` (UTC, milliseconds, `Z`) and `entries`, in that order, the entries sorted by
    key. The exception is a very small or very large fractional number, which Python and
    JavaScript write differently (`1e-05` here, `0.00001` there).
    """
    if not lakes and not keys:
        raise ConfigError("A snapshot needs at least one lake or key.")
    # A dict, so a lake, key or locale named twice is still read once; built before any read
    # so that a bad name is refused first.
    engine = client._engine  # pyright: ignore[reportPrivateUsage]
    urls: dict[str, None] = {}
    for locale in _names(locales) or [None]:
        for name in _names(lakes):
            urls[engine.lake_request(name, locale=locale)[0]] = None
        for key in _names(keys):
            urls[engine.get_request(key, locale=locale)[0]] = None

    entries = {
        snapshot_key(url): client._answer(url)  # pyright: ignore[reportPrivateUsage]
        for url in urls
    }

    config = client.config
    text = _serialize(
        {
            "format": 1,
            "project": config.project,
            "env": config.env,
            "createdAt": _iso(_now()),
            "entries": {key: _as_javascript(entries[key]) for key in sorted(entries)},
        }
    )
    target = Path(os.path.abspath(out))
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        temporary.write_bytes(text.encode("utf-8"))
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise
    return len(entries)


def _names(names: Sequence[str]) -> Sequence[str]:
    # A `str` is a `Sequence[str]` too: `lakes="site"` is one lake, not four letters, and
    # `""` is none.
    if isinstance(names, str):
        return [names] if names else []
    return names


def _iso(at: datetime) -> str:
    """What JavaScript's `toISOString` writes: UTC, milliseconds, `Z`."""
    return at.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# A string JavaScript takes as an array index: `0`, or digits without a leading zero.
_INDEX = re.compile(r"\A(?:0|[1-9][0-9]*)\Z")
_MAX_INDEX = 2**32 - 2


def _is_index(key: str) -> bool:
    # The length first: `int` refuses a string of more than 4300 digits.
    return (
        len(key) <= len(str(_MAX_INDEX))
        and _INDEX.match(key) is not None
        and int(key) <= _MAX_INDEX
    )


def _as_javascript(value: Json) -> Any:
    """`value` with every object's keys in the order JavaScript holds a parsed object in:
    its array-index keys first, in ascending number, then the others as they came."""
    if isinstance(value, dict):
        obj = cast(dict[str, Json], value)
        indexes = sorted((key for key in obj if _is_index(key)), key=int)
        others = [key for key in obj if not _is_index(key)]
        return {key: _as_javascript(obj[key]) for key in [*indexes, *others]}
    if isinstance(value, list):
        return [_as_javascript(item) for item in cast(list[Json], value)]
    return value


# In a Python string a surrogate is always a lone one: a pair is one character.
_SURROGATE = re.compile("[\ud800-\udfff]")


def _serialize(snapshot: dict[str, Any]) -> str:
    """`JSON.stringify(snapshot, null, 2)` and a newline. `json.dumps` with `indent` writes
    what JavaScript does, but for a lone surrogate, which JavaScript escapes."""
    text = json.dumps(snapshot, indent=2, ensure_ascii=False)
    return _SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", text) + "\n"
