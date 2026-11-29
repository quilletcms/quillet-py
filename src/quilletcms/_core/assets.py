"""What a page renders for an inlined asset, and the URLs built from it (spec §6)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast
from urllib.parse import quote

from quilletcms._core.body import is_asset
from quilletcms._core.config import AssetsConfig
from quilletcms._core.models import Json

# JavaScript's `encodeURIComponent` leaves these unescaped, beside letters and digits.
_URI_COMPONENT_SAFE = "-_.!~*'()"


def append_query(url: str, params: Mapping[str, str | int | None]) -> str:
    """Appends query parameters with `?` or `&` as the URL requires; `None` values are skipped."""
    pairs = [
        f"{k}={quote(str(v), safe=_URI_COMPONENT_SAFE)}" for k, v in params.items() if v is not None
    ]
    if not pairs:
        return url
    return f"{url}{'&' if '?' in url else '?'}{'&'.join(pairs)}"


def proxy_path(assets: AssetsConfig, asset_id: str) -> str:
    """Where the site serves an asset when it proxies it."""
    return f"{assets.path}/{asset_id}"


def to_asset(inlined: Mapping[str, Any], assets: AssetsConfig) -> dict[str, Any]:
    """The asset with `originUrl` added and `url` rewritten by the configured mode (spec §5.1).

    `originUrl` is what the API answered: plain for a public file, signed for a private
    one the key may read, `None` for one it may not. In `proxy` mode a private file, and
    a public one when `proxy_public` is set, is served from the site's proxy path.
    """
    origin_url = inlined["url"]
    url = origin_url
    if (
        assets.mode == "proxy"
        and origin_url is not None
        and (inlined["visibility"] == "private" or assets.proxy_public)
    ):
        url = proxy_path(assets, inlined["id"])
    return {**inlined, "originUrl": origin_url, "url": url}


def convert_assets(content: Json, assets: AssetsConfig) -> Json:
    """A new body with every inlined asset passed through `to_asset`; idempotent."""

    def convert(value: Json) -> Json:
        if is_asset(value):
            asset = cast(Mapping[str, Any], value)
            return dict(asset) if "originUrl" in asset else to_asset(asset, assets)
        if isinstance(value, list):
            return [convert(item) for item in cast(list[Json], value)]
        if isinstance(value, Mapping):
            return {k: convert(v) for k, v in cast(Mapping[str, Json], value).items()}
        return value

    return convert(content)


def asset_url(asset: Mapping[str, Any], w: int | None = None, f: str | None = None) -> str | None:
    """`asset["url"]` with `?w=` and `?f=` appended the right way; `None` stays `None`."""
    url = asset["url"]
    return None if url is None else append_query(url, {"w": w, "f": f})


def signed_url(asset: Mapping[str, Any]) -> str | None:
    """The API's own URL, `originUrl`: signed for a private file, in either mode."""
    return asset.get("originUrl")


def srcset(
    asset: Mapping[str, Any], widths: Sequence[int] | None = None, format: str | None = None
) -> str:
    """A `srcset` from the widths the image offers, or the subset of them asked for."""
    url: str | None = asset["url"]
    if url is None:
        return ""
    variants = cast("Mapping[str, Any] | None", asset.get("variants"))
    offered = cast(list[int], (variants or {}).get("widths") or [])
    chosen = offered if widths is None else [w for w in offered if w in widths]
    if not chosen:
        return url
    return ", ".join(f"{append_query(url, {'w': w, 'f': format})} {w}w" for w in chosen)
