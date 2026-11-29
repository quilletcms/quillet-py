"""Delivery URLs, the basic-auth header and the retry wait."""

from __future__ import annotations

import base64
import math
from collections.abc import Mapping
from urllib.parse import quote_plus

Query = Mapping[str, str | int | bool | None]

_MAX_DELAY = 5.0
_BASE_DELAY = 0.25
# 0.25 * 2**5 already passes the cap; a larger exponent could only overflow.
_MAX_EXPONENT = 5


def _form_encode(text: str) -> str:
    # What JS `URLSearchParams` writes: `*-._` and alphanumerics kept, space as `+`.
    return quote_plus(text, safe="*").replace("~", "%7E")


def _query_value(value: str | int | bool) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def delivery_url(
    api_url: str, project: str, env: str, path: str, query: Query | None = None
) -> str:
    """The delivery route for `path`, with every `None` or empty query value left out.

    `path` is inserted as written, so it must already be validated.
    """
    url = f"{api_url.rstrip('/')}/d/v1/{project}/{env}{path}"
    pairs = [
        f"{_form_encode(name)}={_form_encode(_query_value(value))}"
        for name, value in (query or {}).items()
        if value is not None and value != ""
    ]
    return f"{url}?{'&'.join(pairs)}" if pairs else url


def basic_auth(key_id: str, secret: str) -> str:
    """HTTP basic for `key_id:secret`, as the OpenAPI document names it."""
    token = base64.b64encode(f"{key_id}:{secret}".encode()).decode("ascii")
    return f"Basic {token}"


def _header_seconds(retry_after: str | None) -> float:
    if retry_after is None or "_" in retry_after:
        return 0.0
    try:
        seconds = float(retry_after)
    except ValueError:
        return 0.0
    return seconds if math.isfinite(seconds) else 0.0


def retry_delay(retry_after: str | None, attempt: int) -> float:
    """`Retry-After` when it is a positive number, else 250 ms doubling from attempt 0 (a
    negative attempt counts as 0); both capped at 5 s."""
    seconds = _header_seconds(retry_after)
    if seconds > 0:
        return min(seconds, _MAX_DELAY)
    return min(_BASE_DELAY * 2 ** min(max(attempt, 0), _MAX_EXPONENT), _MAX_DELAY)
