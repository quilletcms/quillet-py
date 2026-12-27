"""The resolved configuration: code over environment over file over defaults, validated at once."""

from __future__ import annotations

import inspect
import json
import math
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, cast

from quilletcms._core.errors import ConfigError
from quilletcms._core.fallback import FallbackEvent, is_number


@dataclass(frozen=True)
class AssetsConfig:
    """How asset URLs in the content are rewritten and served."""

    mode: Literal["proxy", "signed"] = "proxy"
    path: str = "/media"
    proxy_public: bool = False
    max_age: int = 300


@dataclass(frozen=True)
class Config:
    """Everything a client is built from. The key secret is left out of `repr` and `public_dict`.

    `timeout` is httpx's timeout, in seconds, for each phase of a request: connecting,
    sending, waiting for the answer or for the next piece of its body, and waiting for a free
    connection; 0 is none. Unset (`None`, the default), the `httpx` client the SDK builds
    gets 10 seconds, and an `http_client` handed in keeps its own timeouts: the SDK passes
    none of its own on a read. Set (by argument, the Django `QUILLET` setting or the file, 0
    included), it is the timeout of the client the SDK builds, and is passed with each read
    on one handed in. A request that runs out of time fails with `QuilletTimeoutError`,
    which is not retried and counts as an outage.

    What a read answers while Quillet is down: an outage is a `NetworkError` (a timeout
    included) or an answer of 500 or above once the retries are spent. A 4xx is an answer,
    raised as ever, and any answer below 500 ends an outage.

    - `fallback_stale`: keep the last good answer of each read in memory, at most 1000, the
      least recently used dropped first, and answer it during an outage. Off by default, and
      then nothing is kept. `invalidate()` leaves these answers alone: a fallback a webhook
      could empty would be gone exactly when it is needed.
    - `fallback_backoff`: seconds after an outage during which a read that has a fallback is
      answered from it without trying the network; a read with none still tries. Default 30;
      0 tries the network every time.
    - `snapshot`: the absolute path of a snapshot file, read and checked when the client is
      built, answered from when a read has no last good answer, whether or not
      `fallback_stale` is on. A relative path is resolved by `load_config`: against the
      directory of the config file when its `fallback.snapshot` names it, against `cwd` when
      code or the Django `QUILLET` setting gives it. Its keys carry no origin, so a snapshot
      taken against one CMS address serves a client configured with another. A file that
      does not exist or cannot be read, is not JSON, is not of format 1, was taken for
      another project or environment or has no `entries` object is a `ConfigError`.
    - `on_fallback`: called with a `FallbackEvent` each time a read is answered from a
      fallback, synchronously, by the async client too, so it must be a plain function: a
      coroutine function (`async def`) is a `ConfigError`. What it raises is ignored, so a
      broken listener cannot fail a page.

    A read is answered, in order: from a fresh cache entry; inside the back-off window, from
    its fallback; from the network; on an outage, from the last good answer, then from the
    snapshot, else the outage's error is raised. A read with `at` or `preview` never falls
    back and is never kept. A read Quillet itself answers 401, 403, 404 or 410 is withdrawn:
    its last good answer is dropped and its snapshot entry is not used until it next answers
    well. Quillet's own answer is one whose body is its error envelope, a JSON object with a
    string `error`; the same status with any other body (a proxy's HTML page, an empty body,
    one cut off) is raised as ever and withdraws nothing.
    """

    api_url: str
    project: str
    env: str
    key_id: str
    key_secret: str = field(repr=False)
    locale: str | None = None
    refs: int = 3
    cache_ttl: float = 0
    assets: AssetsConfig = field(default_factory=AssetsConfig)
    retry_attempts: int = 2
    timeout: float | None = None
    fallback_stale: bool = False
    fallback_backoff: float = 30.0
    snapshot: Path | None = None
    on_fallback: Callable[[FallbackEvent], None] | None = None

    def public_dict(self) -> dict[str, Any]:
        """Every setting but `key_secret` and `on_fallback`, as plain values."""
        # The listener is left out before `asdict`, which would deep-copy it, and with a
        # bound method the object it is bound to.
        out = asdict(replace(self, on_fallback=None))
        del out["key_secret"]
        del out["on_fallback"]
        out["snapshot"] = None if self.snapshot is None else str(self.snapshot)
        return out


CONFIG_FILES = (".quilletrc", ".quilletrc.json")

_FILE_KEYS = frozenset(
    {
        "apiUrl",
        "project",
        "env",
        "locale",
        "refs",
        "cache",
        "assets",
        "retry",
        "timeout",
        "fallback",
    }
)
# The Quillet CLI keeps its own settings under these keys in the same file.
# They are accepted and ignored: their contents are the CLI's business.
_CLI_KEYS = frozenset({"sync"})
# The file's camelCase asset keys, and the `assets=` keyword's snake_case ones.
_FILE_ASSET_KEYS = {
    "mode": "mode",
    "path": "path",
    "proxyPublic": "proxy_public",
    "maxAge": "max_age",
}
_CODE_ASSET_KEYS = frozenset(_FILE_ASSET_KEYS.values())
_NO_SNAPSHOT = "fallback.snapshot must be the path of a snapshot file"
# The file's `fallback` keys, and the keywords they set.
_FILE_FALLBACK_KEYS = {
    "stale": "fallback_stale",
    "backoff": "fallback_backoff",
    "snapshot": "snapshot",
}
# The API's own slug shape, for `project` and `env`.
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")
_ORIGIN = re.compile(r"https?://[^/?#]+")
_ASSET_PATH = re.compile(r"/[^?#]*[^/?#]")
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
# Variables the file may not read. A `${QUILLET_KEY_SECRET}` in the file would copy
# a credential into a value that is printed in error messages, logged, or sent as
# `apiUrl`; the SDK reads these from the environment itself.
_CREDENTIAL_VARS = frozenset({"QUILLET_KEY_SECRET", "QUILLET_KEY_ID", "QUILLET_MANAGEMENT_KEY"})


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(path))


def _file_problem(message: str, file: Path) -> ConfigError:
    """A problem that stops reading the file: reported alone, in the shape of every other."""
    return ConfigError(message, {"file": str(file), "problems": [message]})


def find_config_file(cwd: Path, environ: Mapping[str, str]) -> Path | None:
    """`QUILLET_CONFIG`, else the first of `CONFIG_FILES` found walking up from `cwd`."""
    named = environ.get("QUILLET_CONFIG")
    if named:
        path = _absolute(cwd / named)
        # Said plainly here, or the file would be reported as "not valid JSON".
        if not path.exists():
            raise _file_problem(f"QUILLET_CONFIG points at {path}, which does not exist", path)
        return path
    directory = _absolute(cwd)
    while True:
        for name in CONFIG_FILES:
            candidate = directory / name
            if candidate.exists():
                return candidate
        if directory.parent == directory:
            return None
        directory = directory.parent


def _substitute(value: object, environ: Mapping[str, str], file: Path) -> object:
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name in _CREDENTIAL_VARS:
                raise _file_problem(
                    f"${{{name}}} in {file} is refused — credentials are read from the "
                    "environment directly and may not be substituted into the file",
                    file,
                )
            found = environ.get(name)
            if found is None:
                raise _file_problem(f"${{{name}}} in {file} is not set", file)
            return found

        return _VAR.sub(replace, value)
    if isinstance(value, list):
        return [_substitute(item, environ, file) for item in cast(list[object], value)]
    if isinstance(value, dict):
        items = cast(dict[str, object], value).items()
        return {k: _substitute(v, environ, file) for k, v in items}
    return value


def _read_config_file(file: Path, environ: Mapping[str, str]) -> dict[str, object]:
    try:
        raw: object = json.loads(file.read_text(encoding="utf-8"))
    except OSError as cause:
        raise _file_problem(f"{file} could not be loaded: {cause}", file) from None
    except ValueError as cause:
        raise _file_problem(f"{file} is not valid JSON: {cause}", file) from None
    if not isinstance(raw, dict):
        raise _file_problem(f"{file} must hold one object", file)
    # Dropped before substitution: a `${VAR}` the CLI's section relies on is the
    # CLI's to resolve, and must not fail a site that never reads it.
    own = {k: v for k, v in cast(dict[str, object], raw).items() if k not in _CLI_KEYS}
    data = cast(dict[str, object], _substitute(own, environ, file))
    if "key" in data:
        raise _file_problem(
            "key.id and key.secret belong in QUILLET_KEY_ID and QUILLET_KEY_SECRET, "
            f"not in {file.name}",
            file,
        )
    unknown = [k for k in data if k not in _FILE_KEYS]
    if unknown:
        raise _file_problem(f"{file} has unknown keys: {', '.join(unknown)}", file)
    return data


def _show(value: object) -> str:
    """A value as the JS SDK's messages print it."""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value)
    except (TypeError, ValueError):
        return str(value)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_coroutine_function(listener: Callable[..., object]) -> bool:
    """An `async def` function or method, or an object whose `__call__` is one: calling it
    only makes a coroutine, which nothing would await."""
    return inspect.iscoroutinefunction(listener) or inspect.iscoroutinefunction(
        type(listener).__call__
    )


def _is_seconds(value: object) -> bool:
    """A finite number of zero or more."""
    return is_number(value) and math.isfinite(cast(float, value)) and cast(float, value) >= 0


def load_config(
    *,
    api_url: str | None = None,
    project: str | None = None,
    env: str | None = None,
    locale: str | None = None,
    refs: int | None = None,
    key_id: str | None = None,
    key_secret: str | None = None,
    cache_ttl: float | None = None,
    assets: Mapping[str, Any] | AssetsConfig | None = None,
    retry_attempts: int | None = None,
    timeout: float | None = None,
    fallback_stale: bool | None = None,
    fallback_backoff: float | None = None,
    snapshot: str | os.PathLike[str] | None = None,
    on_fallback: Callable[[FallbackEvent], None] | None = None,
    cwd: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Config:
    """Code over environment over file over defaults, validated, every problem reported at once.

    `assets` as an `AssetsConfig` replaces every asset setting; as a mapping it is merged
    over the file's and the defaults field by field. The file's `timeout` and
    `fallback: {stale, backoff, snapshot}` are `timeout`, `fallback_stale`,
    `fallback_backoff` and `snapshot` here, each set on its own; `on_fallback` is code only.
    `timeout` and `fallback_backoff` are seconds; `timeout` left unset stays `None` on the
    `Config`. A relative `snapshot` path is taken from the directory of the file when the
    file's `fallback.snapshot` names it, and from `cwd` when it is given here (as the Django
    `QUILLET` setting gives it); an absolute one is used as it is. `Config` says what each
    one does.
    """
    environ = os.environ if environ is None else environ
    cwd = Path.cwd() if cwd is None else cwd
    file = find_config_file(cwd, environ)

    values: dict[str, object] = {
        "refs": 3,
        "cache_ttl": 0,
        "retry_attempts": 2,
        "fallback_stale": False,
        "fallback_backoff": 30.0,
    }
    unknown_fallback: list[str] = []
    merged_assets: dict[str, object] = asdict(AssetsConfig())
    unknown_assets: list[str] = []
    problems: list[str] = []
    # What a relative `snapshot` is taken from: the file's directory when the file names it.
    snapshot_base = cwd

    if file is not None:
        data = _read_config_file(file, environ)
        for name, key in (("apiUrl", "api_url"), ("project", "project"), ("env", "env")):
            if name in data:
                values[key] = data[name]
        for key in ("locale", "refs", "timeout"):
            if key in data:
                values[key] = data[key]
        for section in ("cache", "retry", "assets", "fallback"):
            if section in data and not isinstance(data[section], dict):
                problems.append(f"{section} must be an object, got {_show(data[section])}")
        for section, name, key in (
            ("cache", "ttl", "cache_ttl"),
            ("retry", "attempts", "retry_attempts"),
        ):
            part = data.get(section)
            if isinstance(part, dict) and name in part:
                values[key] = cast(dict[str, object], part)[name]
        file_assets = data.get("assets")
        if isinstance(file_assets, dict):
            for name, value in cast(dict[str, object], file_assets).items():
                if name in _FILE_ASSET_KEYS:
                    merged_assets[_FILE_ASSET_KEYS[name]] = value
                else:
                    unknown_assets.append(name)
        file_fallback = data.get("fallback")
        if isinstance(file_fallback, dict):
            for name, value in cast(dict[str, object], file_fallback).items():
                if name == "snapshot" and value is None:
                    # Said here: in code, `None` is "no snapshot", but the file named one.
                    problems.append(_NO_SNAPSHOT)
                elif name in _FILE_FALLBACK_KEYS:
                    values[_FILE_FALLBACK_KEYS[name]] = value
                    if name == "snapshot":
                        snapshot_base = file.parent
                else:
                    unknown_fallback.append(name)

    for variable, key in (
        ("QUILLET_API_URL", "api_url"),
        ("QUILLET_PROJECT", "project"),
        ("QUILLET_ENV", "env"),
        ("QUILLET_LOCALE", "locale"),
        ("QUILLET_KEY_ID", "key_id"),
        ("QUILLET_KEY_SECRET", "key_secret"),
    ):
        if environ.get(variable):
            values[key] = environ[variable]

    code: dict[str, object] = {
        "api_url": api_url,
        "project": project,
        "env": env,
        "locale": locale,
        "refs": refs,
        "key_id": key_id,
        "key_secret": key_secret,
        "cache_ttl": cache_ttl,
        "retry_attempts": retry_attempts,
        "timeout": timeout,
        "fallback_stale": fallback_stale,
        "fallback_backoff": fallback_backoff,
        "snapshot": snapshot,
        "on_fallback": on_fallback,
    }
    values.update({k: v for k, v in code.items() if v is not None})
    if snapshot is not None:
        snapshot_base = cwd
    if isinstance(assets, AssetsConfig):
        merged_assets.update(asdict(assets))
    elif isinstance(assets, Mapping):
        for name, value in assets.items():
            if name in _CODE_ASSET_KEYS:
                merged_assets[name] = value
            else:
                unknown_assets.append(name)
    elif assets is not None:
        problems.append(f"assets must be an object, got {_show(assets)}")

    missing = [
        label
        for key, label in (
            ("api_url", "apiUrl (QUILLET_API_URL)"),
            ("project", "project (QUILLET_PROJECT)"),
            ("env", "env (QUILLET_ENV)"),
            ("key_id", "key.id (QUILLET_KEY_ID)"),
            ("key_secret", "key.secret (QUILLET_KEY_SECRET)"),
        )
        if not values.get(key)
    ]
    if missing:
        problems.append(
            f"missing: {', '.join(missing)} — set those variables, "
            "or put apiUrl, project and env in the config file"
        )

    # The value is never printed: a mistyped `${…}` could have made it a secret.
    where = f"check {file}" if file else "check QUILLET_API_URL or the Quillet() call"
    url = values.get("api_url")
    if url and not (isinstance(url, str) and _ORIGIN.fullmatch(url.rstrip("/"))):
        problems.append(f"apiUrl must be an origin like https://cms.example.com — {where}")
    for key in ("project", "env"):
        slug = values.get(key)
        if slug and not (isinstance(slug, str) and _SLUG.fullmatch(slug)):
            problems.append(
                f'{key} must be a slug of lowercase letters, digits and dashes, got "{_show(slug)}"'
            )
    final_locale = values.get("locale")
    if final_locale is not None and not isinstance(final_locale, str):
        problems.append(f"locale must be a string, got {_show(final_locale)}")
    final_refs = values["refs"]
    if not (_is_int(final_refs) and 0 <= cast(int, final_refs) <= 5):
        problems.append(f"refs must be an integer from 0 to 5, got {_show(final_refs)}")
    ttl = values["cache_ttl"]
    if not (is_number(ttl) and cast(float, ttl) >= 0):
        problems.append(f"cache.ttl must be zero or more seconds, got {_show(ttl)}")
    mode = merged_assets["mode"]
    if mode not in ("proxy", "signed"):
        problems.append(f'assets.mode must be proxy or signed, got "{_show(mode)}"')
    path = merged_assets["path"]
    if not (isinstance(path, str) and (path == "/" or _ASSET_PATH.fullmatch(path))):
        problems.append(f'assets.path must start with / and not end with one, got "{_show(path)}"')
    proxy_public = merged_assets["proxy_public"]
    if not isinstance(proxy_public, bool):
        problems.append(f"assets.proxyPublic must be true or false, got {_show(proxy_public)}")
    max_age = merged_assets["max_age"]
    if not (_is_int(max_age) and cast(int, max_age) >= 0):
        problems.append(f"assets.maxAge must be zero or more seconds, got {_show(max_age)}")
    problems.extend(f"assets.{name} is not an option" for name in unknown_assets)
    attempts = values["retry_attempts"]
    if not (_is_int(attempts) and cast(int, attempts) >= 0):
        problems.append(f"retry.attempts must be zero or more, got {_show(attempts)}")
    # Absent when neither the file nor code set it; a `null` in the file is refused.
    final_timeout = values.get("timeout")
    if "timeout" in values and not _is_seconds(final_timeout):
        problems.append(f"timeout must be zero or more seconds, got {_show(final_timeout)}")
    stale = values["fallback_stale"]
    if not isinstance(stale, bool):
        problems.append(f"fallback.stale must be true or false, got {_show(stale)}")
    backoff = values["fallback_backoff"]
    if not _is_seconds(backoff):
        problems.append(f"fallback.backoff must be zero or more seconds, got {_show(backoff)}")
    snapshot_path: Path | None = None
    final_snapshot = values.get("snapshot")
    if final_snapshot is not None:
        named: object = (
            os.fspath(cast("str | os.PathLike[str]", final_snapshot))
            if isinstance(final_snapshot, str | os.PathLike)
            else None
        )
        if isinstance(named, str) and named:
            snapshot_path = _absolute(snapshot_base / named)
        else:
            problems.append(_NO_SNAPSHOT)
    problems.extend(f"fallback.{name} is not an option" for name in unknown_fallback)
    listener = values.get("on_fallback")
    if listener is not None and not callable(listener):
        problems.append(f"on_fallback must be callable, got {_show(listener)}")
    elif listener is not None and _is_coroutine_function(listener):
        problems.append(
            "on_fallback must be a plain function, as it is called synchronously,"
            " got a coroutine function"
        )

    if problems:
        raise ConfigError(
            f"Quillet configuration is not usable — {'; '.join(problems)}",
            {"file": str(file) if file else None, "problems": problems},
        )

    return Config(
        api_url=cast(str, values["api_url"]).rstrip("/"),
        project=cast(str, values["project"]),
        env=cast(str, values["env"]),
        key_id=cast(str, values["key_id"]),
        key_secret=cast(str, values["key_secret"]),
        locale=cast("str | None", values.get("locale")) or None,
        refs=cast(int, final_refs),
        cache_ttl=cast(float, ttl),
        assets=AssetsConfig(
            mode=cast(Literal["proxy", "signed"], mode),
            path=cast(str, path),
            proxy_public=cast(bool, proxy_public),
            max_age=cast(int, max_age),
        ),
        retry_attempts=cast(int, attempts),
        timeout=None if final_timeout is None else float(cast(float, final_timeout)),
        fallback_stale=cast(bool, stale),
        fallback_backoff=float(cast(float, backoff)),
        snapshot=snapshot_path,
        on_fallback=cast("Callable[[FallbackEvent], None] | None", listener),
    )
