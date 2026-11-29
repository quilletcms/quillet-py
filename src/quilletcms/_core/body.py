"""Recognising inlined assets and unresolved references in a delivered body, and walking it."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, cast

from quilletcms._core.models import Json

ASSET_ID_PATTERN: re.Pattern[str] = re.compile(r"^[a-z2-7]{26}$")
"""An asset id: 26 lower-case base32 characters (the CMS's `ASSET_ID_PATTERN`)."""


def is_asset(value: object) -> bool:
    """True for the object delivery writes where a `{ "$asset": … }` pointer stood."""
    if not isinstance(value, Mapping):
        return False
    v = cast(Mapping[str, Any], value)
    asset_id = v.get("id")
    return (
        isinstance(asset_id, str)
        and ASSET_ID_PATTERN.match(asset_id) is not None
        and "url" in v
        and isinstance(v.get("mime"), str)
        and v.get("visibility") in ("public", "private")
    )


def is_ref(value: object) -> bool:
    """True for a `{ "$ref": "<key>" }` delivery left as written (`refs=0`, or past the budget)."""
    if not isinstance(value, Mapping):
        return False
    v = cast(Mapping[str, Any], value)
    return list(v) == ["$ref"] and isinstance(v["$ref"], str)


def walk_body(content: Json, visitor: Callable[[Json, str], None]) -> None:
    """Depth-first over a body.

    The visitor sees every value — the root, each object, each array, each primitive —
    with its dotted path (`""` for the root, `blocks.0.title` inside). It is called for
    an asset but never for the asset's fields, so a URL is never mistaken for content.
    """

    def visit(value: Json, path: str) -> None:
        visitor(value, path)
        if is_asset(value):
            return
        if isinstance(value, list):
            for i, item in enumerate(cast(list[Json], value)):
                visit(item, f"{path}.{i}" if path else str(i))
        elif isinstance(value, Mapping):
            for k, v in cast(Mapping[str, Json], value).items():
                visit(v, f"{path}.{k}" if path else k)

    visit(content, "")
