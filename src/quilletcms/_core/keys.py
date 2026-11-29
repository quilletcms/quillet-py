"""The CMS's key, folder-prefix and data-lake-name grammar, checked before any request."""

from __future__ import annotations

import re

from quilletcms._core.errors import QuilletError

# The CMS's own segment grammar: dots allowed.
_SEGMENT = r"[a-z0-9][a-z0-9._-]*"
# Delivery serves `_singletons/<name>`; `_index` is a folder's settings, not content.
# `_schemas/` parses as a prefix there but lists as empty, so it is refused outright.
_SINGLETON = "_singletons/" + _SEGMENT

KEY_PATTERN: re.Pattern[str] = re.compile(rf"\A(?:{_SINGLETON}|{_SEGMENT}(?:/{_SEGMENT})*)\Z")
"""A document key: one or more segments joined by `/`. Anchored to the whole string."""

PREFIX_PATTERN: re.Pattern[str] = re.compile(rf"\A(?:_singletons/|(?:{_SEGMENT}/)*)\Z")
"""A folder prefix: empty, segments each ending in `/`, or `_singletons/` alone."""

LAKE_NAME_PATTERN: re.Pattern[str] = re.compile(rf"\A(?:{_SEGMENT})\Z")
"""A data lake's name: one key segment, so `checkout.v2` is a name and `_lakes/x` is not."""


def assert_key(key: str) -> None:
    if KEY_PATTERN.fullmatch(key):
        return
    raise QuilletError(
        f'Not a document key: "{key}". A key is slash-separated segments of lower-case '
        "letters, digits, hyphens and underscores, like docs/guides/intro.",
        status=0,
        code="invalid_key",
    )


def assert_prefix(prefix: str) -> None:
    if PREFIX_PATTERN.fullmatch(prefix):
        return
    raise QuilletError(
        f'Not a folder prefix: "{prefix}". A prefix is empty or ends in a slash, '
        "like docs/ or docs/guides/.",
        status=0,
        code="invalid_prefix",
    )


def assert_lake_name(name: str) -> None:
    if LAKE_NAME_PATTERN.fullmatch(name):
        return
    raise QuilletError(
        f'Not a data lake name: "{name}". A name is one segment of lower-case letters, '
        "digits, dots, hyphens and underscores, like checkout-errors.",
        status=0,
        code="invalid_lake_name",
    )
