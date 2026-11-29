"""Template filters, `{% load quillet %}` (spec §6.1).

```django
{{ doc.content.body|quillet_markdown }}
<img src="{{ image|quillet_url:640 }}" srcset="{{ image|quillet_srcset }}">
```
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

# Django ships no type information; its two names here need no more than this.
from django import template  # pyright: ignore[reportMissingTypeStubs]
from django.utils.safestring import SafeString  # pyright: ignore[reportMissingTypeStubs]

from quilletcms._core.assets import asset_url, srcset
from quilletcms.django import get_client

register = template.Library()


def quillet_markdown(value: object) -> SafeString:
    """Markdown to safe HTML with `get_client()`'s asset URLs and heading ids; nothing
    for `None` or `""`. A lazy translation string is rendered as the text it stands for."""
    text = "" if value is None else str(value)
    # The sanitised output is safe as it stands: what `mark_safe` makes of a `str`.
    return SafeString(get_client().render_markdown(text, heading_ids=True) if text else "")


def _asset(value: object) -> Mapping[str, Any] | None:
    """`value` when it is an asset with a URL to render; a template hands a filter
    anything, including `""` for a missing variable."""
    if isinstance(value, Mapping):
        asset = cast(Mapping[str, Any], value)
        url = asset.get("url")
        if isinstance(url, str) and url:
            return asset
    return None


def quillet_srcset(value: object) -> str:
    """`srcset(asset)`; `""` for anything that is not an asset with a url."""
    asset = _asset(value)
    return "" if asset is None else srcset(asset)


def quillet_url(value: object, width: int | None = None) -> str:
    """`asset_url(asset, w=width)`; `""` for anything that is not an asset with a url."""
    asset = _asset(value)
    return "" if asset is None else asset_url(asset, w=width) or ""


register.filter("quillet_markdown", quillet_markdown)  # pyright: ignore[reportUnknownMemberType]
register.filter("quillet_srcset", quillet_srcset)  # pyright: ignore[reportUnknownMemberType]
register.filter("quillet_url", quillet_url)  # pyright: ignore[reportUnknownMemberType]
