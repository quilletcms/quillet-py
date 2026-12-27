"""The error classes this package raises, and the mapping from an API answer to one of them."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any, cast


class QuilletError(Exception):
    """Every error this package raises. `code` is the API envelope's `error`, or one of ours."""

    status: int
    code: str
    details: dict[str, Any]

    def __init__(
        self,
        message: str,
        *,
        status: int,
        code: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.details = details if details is not None else {}

    def __reduce__(self) -> tuple[Any, ...]:
        # Exception's own would call `type(self)(*self.args)`, which keyword-only
        # constructors refuse; this rebuilds the instance from its args and attributes.
        return (_rebuild, (type(self), self.args, self.__dict__))


def _rebuild(cls: type[QuilletError], args: tuple[Any, ...], state: dict[str, Any]) -> QuilletError:
    """An error of `cls` with `args` and `state`, without calling its `__init__`."""
    error = cls.__new__(cls, *args)
    error.args = args
    error.__dict__.update(state)
    return error


class NotFoundError(QuilletError):
    """The API answered 404."""


class UnauthorizedError(QuilletError):
    """The API answered 401 or 403."""


class RateLimitedError(QuilletError):
    """The API answered 429. `retry_after` is the `Retry-After` header in seconds, or 0."""

    retry_after: float

    def __init__(
        self,
        message: str,
        *,
        status: int,
        code: str,
        details: dict[str, Any] | None = None,
        retry_after: float,
    ) -> None:
        super().__init__(message, status=status, code=code, details=details)
        self.retry_after = retry_after


class NetworkError(QuilletError):
    """The request never got an answer. An outage, for the fallback."""

    def __init__(self, message: str, *, code: str = "network") -> None:
        super().__init__(message, status=0, code=code)


class QuilletTimeoutError(NetworkError):
    """A request took longer than the `timeout` setting allows: httpx's timeout on one phase
    of the request (connecting, sending, waiting for the answer or the next piece of its body,
    or waiting for a free connection). Code `timeout`. A `NetworkError`, so it counts as an
    outage, and it is not retried."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="timeout")


class ConfigError(QuilletError):
    """The configuration is invalid."""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, status=0, code="config", details=details)


class MissingVariableError(QuilletError):
    """A `{{ variable }}` in the content has no value."""

    variable: str
    key: str | None
    path: str | None

    def __init__(self, variable: str, *, key: str | None = None, path: str | None = None) -> None:
        at = " at ".join(part for part in (key, path) if part)
        suffix = f" ({at})" if at else ""
        super().__init__(
            f"Variable {{{{ {variable} }}}} is not set{suffix}",
            status=0,
            code="missing_variable",
        )
        self.variable = variable
        self.key = key
        self.path = path


def redact(text: str, secret: str | None) -> str:
    """Replaces every occurrence of the secret. A missing or empty secret changes nothing."""
    if not secret:
        return text
    return text.replace(secret, "[redacted]")


def _redact_deep(value: object, secret: str | None) -> object:
    if isinstance(value, str):
        return redact(value, secret)
    if isinstance(value, list):
        return [_redact_deep(item, secret) for item in cast(list[object], value)]
    if isinstance(value, dict):
        entries = cast(dict[str, object], value).items()
        return {redact(k, secret): _redact_deep(v, secret) for k, v in entries}
    return value


def _retry_after(headers: Mapping[str, str]) -> float:
    raw = next((v for k, v in headers.items() if k.lower() == "retry-after"), "")
    try:
        seconds = float(raw) if raw.strip() else 0.0
    except ValueError:
        return 0.0
    return seconds if math.isfinite(seconds) else 0.0


def _envelope(body: bytes) -> dict[str, object] | None:
    """The error envelope every Quillet error answer has, a JSON object with a string
    `error`; `None` for any other body."""
    try:
        parsed: object = json.loads(body)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    envelope = cast(dict[str, object], parsed)
    return envelope if isinstance(envelope.get("error"), str) else None


def is_quillet_answer(body: bytes) -> bool:
    """Whether an error answer's body is Quillet's own envelope, a JSON object with a string
    `error`, rather than, say, a proxy's HTML page, an empty body or one cut off."""
    return _envelope(body) is not None


def error_from_response(
    status: int,
    headers: Mapping[str, str],
    body: bytes,
    secret: str | None = None,
) -> QuilletError:
    """Turns a non-2xx delivery or management answer into the matching error class."""
    code = f"http_{status}"
    message = f"Quillet answered {status}"
    details: dict[str, Any] = {}
    envelope = _envelope(body)  # none: keep the fallback code and message
    if envelope is not None:
        code = cast(str, envelope["error"])
        sentence = envelope.get("message")
        if isinstance(sentence, str):
            message = sentence
        rest = {k: v for k, v in envelope.items() if k not in ("error", "message")}
        details = cast(dict[str, Any], _redact_deep(rest, secret))
    message = redact(message, secret)
    if status == 404:
        return NotFoundError(message, status=status, code=code, details=details)
    if status in (401, 403):
        return UnauthorizedError(message, status=status, code=code, details=details)
    if status == 429:
        return RateLimitedError(
            message,
            status=status,
            code=code,
            details=details,
            retry_after=_retry_after(headers),
        )
    return QuilletError(message, status=status, code=code, details=details)
