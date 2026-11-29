"""The answers the clients return: frozen dataclasses over the wire's envelopes (spec §5.1).

Attributes are the wire's names in snake_case, and `_meta` is `meta`. The JSON inside
`content` and a lake's `fields`, nested by its paths, is left exactly as the CMS sent it.
`from_wire` ignores keys it does not know, so a newer CMS does not break an older SDK.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Self

Json = Any
"""A JSON value as parsed: a dict, list, str, int, float, bool or None."""


@dataclass(frozen=True, slots=True)
class Meta:
    """Which locale a document's body came from, and what was filled in behind it."""

    resolved_locale: str
    fallback_locale: str | None
    fallbacks: list[str]
    version: int
    published_at: str | None
    content_hash: str
    refs: list[dict[str, Any]]
    assets: list[dict[str, Any]]
    refs_truncated: bool = False
    preview: bool = False
    assets_truncated: bool = False

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(
            resolved_locale=raw["resolvedLocale"],
            fallback_locale=raw["fallbackLocale"],
            fallbacks=list(raw["fallbacks"]),
            version=raw["version"],
            published_at=raw["publishedAt"],
            content_hash=raw["contentHash"],
            refs=list(raw["refs"]),
            assets=list(raw["assets"]),
            refs_truncated=raw.get("refsTruncated", False),
            preview=raw.get("preview", False),
            assets_truncated=raw.get("assetsTruncated", False),
        )


@dataclass(frozen=True, slots=True)
class Document:
    """One published document, resolved into the locale asked for."""

    key: str
    locale: str
    type: str
    content: Json
    meta: Meta

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(
            key=raw["key"],
            locale=raw["locale"],
            type=raw["type"],
            content=raw["content"],
            meta=Meta.from_wire(raw["_meta"]),
        )


@dataclass(frozen=True, slots=True)
class ListingItem:
    """A published document as a listing names it: enough to draw a link, no body."""

    key: str
    locale: str
    type: str
    title: str | None
    order: float
    tags: list[str]
    schema: str | None
    version: int
    published_at: str | None
    content_hash: str

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(
            key=raw["key"],
            locale=raw["locale"],
            type=raw["type"],
            title=raw["title"],
            order=raw["order"],
            tags=list(raw["tags"]),
            schema=raw["schema"],
            version=raw["version"],
            published_at=raw["publishedAt"],
            content_hash=raw["contentHash"],
        )


@dataclass(frozen=True, slots=True)
class FolderMeta:
    """A folder's own metadata, as its published `_index` describes it."""

    title: str | None
    description: str | None
    order: float | None

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(title=raw["title"], description=raw["description"], order=raw["order"])


@dataclass(frozen=True, slots=True)
class Folder(FolderMeta):
    """A folder below the requested prefix; `path` is slash-terminated."""

    path: str

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(
            title=raw["title"],
            description=raw["description"],
            order=raw["order"],
            path=raw["path"],
        )


@dataclass(frozen=True, slots=True)
class Listing:
    """The navigation under a folder: its own metadata, its folders and its items."""

    prefix: str
    locale: str
    folder: FolderMeta | None
    folders: list[Folder]
    items: list[ListingItem]

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        folder = raw["folder"]
        return cls(
            prefix=raw["prefix"],
            locale=raw["locale"],
            folder=None if folder is None else FolderMeta.from_wire(folder),
            folders=[Folder.from_wire(f) for f in raw["folders"]],
            items=[ListingItem.from_wire(i) for i in raw["items"]],
        )


@dataclass(slots=True)
class FolderNode:
    """`tree()`'s answer: a listing nested by folder path.

    `path` has no trailing slash — `docs/guides`, and `""` for the root of a whole
    environment — where `Folder.path` and `Listing.prefix` are slash-terminated.
    """

    path: str
    title: str | None
    description: str | None
    order: float | None
    items: list[ListingItem]
    children: list[FolderNode]

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(
            path=raw["path"],
            title=raw["title"],
            description=raw["description"],
            order=raw["order"],
            items=[ListingItem.from_wire(i) for i in raw["items"]],
            children=[FolderNode.from_wire(c) for c in raw["children"]],
        )


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One place a page answers the question.

    `heading` and `anchor` are `None` together, on a hit about the page as a whole.
    `score` is comparable within one answer and meaningless across two.
    """

    key: str
    title: str
    heading: str | None
    anchor: str | None
    snippet: str
    score: float
    locale: str
    fallback_locale: str | None = None

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(
            key=raw["key"],
            title=raw["title"],
            heading=raw["heading"],
            anchor=raw["anchor"],
            snippet=raw["snippet"],
            score=raw["score"],
            locale=raw["locale"],
            fallback_locale=raw.get("fallbackLocale"),
        )


@dataclass(frozen=True, slots=True)
class SearchMeta:
    """The query a search answered."""

    q: str
    locale: str
    limit: int
    offset: int

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(q=raw["q"], locale=raw["locale"], limit=raw["limit"], offset=raw["offset"])


@dataclass(frozen=True, slots=True)
class SearchResult:
    """The pages that answer a question, best first.

    `total` is the size of a 200-entry window per locale, not of the whole match set.
    """

    hits: list[SearchHit]
    total: int
    meta: SearchMeta

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(
            hits=[SearchHit.from_wire(h) for h in raw["hits"]],
            total=raw["total"],
            meta=SearchMeta.from_wire(raw["_meta"]),
        )


@dataclass(frozen=True, slots=True)
class LakeFieldMeta:
    """Which copy answered one lake field.

    `key` is always there; `locale`, `version` and `fallbacks` are set when a copy
    answered the field; `missing` is true only for a field that holds `None`.
    """

    key: str
    locale: str | None = None
    version: int | None = None
    fallbacks: list[str] | None = None
    missing: bool = False

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        fallbacks = raw.get("fallbacks")
        return cls(
            key=raw["key"],
            locale=raw.get("locale"),
            version=raw.get("version"),
            fallbacks=None if fallbacks is None else list(fallbacks),
            missing=raw.get("missing", False),
        )


@dataclass(frozen=True, slots=True)
class LakeMeta:
    """A lake's published version and instant, its hash, and per field the copy that answered.

    `fields` is flat, keyed by the full dotted path (`errors.card-declined`). A path present
    there is a copy, which is how a `json` copy is told from a group in `Lake.fields`.
    `assets[]["path"]` runs through the groups (`page.home.hero.image`).
    """

    fields: dict[str, LakeFieldMeta]
    version: int
    published_at: str
    content_hash: str
    assets: list[dict[str, Any]]
    assets_truncated: bool = False

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(
            fields={k: LakeFieldMeta.from_wire(v) for k, v in raw["fields"].items()},
            version=raw["version"],
            published_at=raw["publishedAt"],
            content_hash=raw["contentHash"],
            assets=list(raw["assets"]),
            assets_truncated=raw.get("assetsTruncated", False),
        )


@dataclass(frozen=True, slots=True)
class Lake:
    """A published data lake; a field is `None` when its copy has nothing published.

    `fields` is the lake's tree as sent: each path split on `.`, a group a `dict` of its own
    paths, a leaf the copy's content or `None`. A lake of one-segment paths is flat.
    """

    name: str
    locale: str
    fields: dict[str, Json]
    meta: LakeMeta

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(
            name=raw["name"],
            locale=raw["locale"],
            fields=dict(raw["fields"]),
            meta=LakeMeta.from_wire(raw["_meta"]),
        )


@dataclass(frozen=True, slots=True)
class WalkEntry:
    """One document `walk()` yields, with the listing item it came from."""

    item: ListingItem
    document: Document

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> Self:
        return cls(
            item=ListingItem.from_wire(raw["item"]),
            document=Document.from_wire(raw["document"]),
        )
