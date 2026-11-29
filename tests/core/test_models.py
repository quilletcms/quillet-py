import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from quilletcms._core.models import (
    Document,
    Folder,
    FolderMeta,
    FolderNode,
    Lake,
    LakeFieldMeta,
    LakeMeta,
    Listing,
    ListingItem,
    Meta,
    SearchHit,
    SearchMeta,
    SearchResult,
    WalkEntry,
)
from tests.helpers import fixture

openapi = json.loads((Path(__file__).parents[2] / "openapi.json").read_text(encoding="utf-8"))
schemas = openapi["components"]["schemas"]


def to_camel(name: str) -> str:
    if name == "meta":
        return "_meta"
    head, *rest = name.split("_")
    return head + "".join(part.capitalize() for part in rest)


def to_wire(value: Any) -> Any:
    """A model back in the wire's spelling, leaving out optional keys still at their default."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        out: dict[str, Any] = {}
        for f in dataclasses.fields(value):
            v = getattr(value, f.name)
            if f.default is not dataclasses.MISSING and v == f.default:
                continue
            out[to_camel(f.name)] = to_wire(v)
        return out
    if isinstance(value, list):
        return [to_wire(v) for v in value]
    if isinstance(value, dict):
        return {k: to_wire(v) for k, v in value.items()}
    return value


SEARCH = {
    "hits": [
        {
            "key": "docs/intro",
            "title": "Intro",
            "heading": "Install",
            "anchor": "install",
            "snippet": "pip install quilletcms",
            "score": 1.5,
            "locale": "de-DE",
            "fallbackLocale": "en-US",
        },
        {
            "key": "docs/start",
            "title": "Start",
            "heading": None,
            "anchor": None,
            "snippet": "Begin here",
            "score": 0.5,
            "locale": "de-DE",
        },
    ],
    "total": 2,
    "_meta": {"q": "install", "locale": "de-DE", "limit": 10, "offset": 0},
}


@pytest.mark.parametrize(
    "model,name",
    [
        (Document, "document.json"),
        (Listing, "listing.json"),
        (Lake, "lake.json"),
        (Lake, "lake-nested.json"),
    ],
)
def test_from_wire_round_trips_every_fixture_value(model: Any, name: str):
    raw = fixture(name)
    assert to_wire(model.from_wire(raw)) == raw


def test_search_result_round_trips():
    assert to_wire(SearchResult.from_wire(SEARCH)) == SEARCH


def test_document_attributes():
    doc = Document.from_wire(fixture("document.json"))
    assert (doc.key, doc.locale, doc.type) == ("landing/hero", "de-DE", "json")
    assert isinstance(doc.meta, Meta)
    assert doc.meta.resolved_locale == "de-DE"
    assert doc.meta.fallback_locale == "en-US"
    assert doc.meta.content_hash == "h-hero-4"
    assert doc.meta.published_at == "2026-09-01T10:00:00.000Z"
    assert (doc.meta.refs_truncated, doc.meta.preview, doc.meta.assets_truncated) == (
        False,
        False,
        False,
    )
    assert doc.content["cta"] == {"$ref": "components/cta"}


def test_listing_attributes():
    listing = Listing.from_wire(fixture("listing.json"))
    assert listing.folder == FolderMeta(title="Docs", description=None, order=1)
    assert listing.folders[0] == Folder(
        title="Guides", description=None, order=2, path="docs/guides/"
    )
    assert isinstance(listing.items[2], ListingItem)
    assert listing.items[2].schema == "page"
    assert listing.items[2].content_hash == "h-api-3"


def test_listing_without_folder_meta():
    raw = {**fixture("listing.json"), "folder": None}
    assert Listing.from_wire(raw).folder is None


def test_lake_attributes():
    lake = Lake.from_wire(fixture("lake.json"))
    assert isinstance(lake.meta, LakeMeta)
    assert lake.meta.fields["done"] == LakeFieldMeta(
        key="common/done", locale="uk-UA", version=3, fallbacks=[]
    )
    assert lake.meta.fields["expired"] == LakeFieldMeta(key="errors/expired", missing=True)
    assert lake.fields["expired"] is None
    assert lake.meta.assets_truncated is False


def test_a_nested_lake_keeps_its_tree_and_keys_its_meta_by_full_path():
    lake = Lake.from_wire(fixture("lake-nested.json"))
    assert list(lake.fields) == ["errors", "page", "constructor", "done"]
    assert lake.fields["errors"]["card-declined"] == "Картку відхилено, {{ user.name }}"
    assert lake.fields["errors"]["expired"] is None
    assert lake.fields["constructor"] == {"toString": "Готово"}
    assert list(lake.meta.fields) == [
        "errors.card-declined",
        "errors.expired",
        "page.home.hero",
        "constructor.toString",
        "done",
    ]
    assert lake.meta.fields["errors.card-declined"] == LakeFieldMeta(
        key="errors/card-declined", locale="uk-UA", version=3, fallbacks=[]
    )
    assert lake.meta.fields["errors.expired"] == LakeFieldMeta(key="errors/expired", missing=True)
    assert "page.home.hero" in lake.meta.fields
    assert "page.home" not in lake.meta.fields and "page" not in lake.meta.fields
    assert lake.meta.assets == [
        {"path": "page.home.hero.image", "id": "pub7aaaaaaaaaaaaaaaaaaaaaa"}
    ]


def test_search_attributes():
    result = SearchResult.from_wire(SEARCH)
    assert result.meta == SearchMeta(q="install", locale="de-DE", limit=10, offset=0)
    assert result.hits[0].fallback_locale == "en-US"
    assert result.hits[1].fallback_locale is None


def test_an_unknown_wire_key_is_ignored():
    raw = fixture("document.json")
    raw["future"] = 1
    raw["_meta"]["future"] = True
    doc = Document.from_wire(raw)
    assert not hasattr(doc, "future")
    assert not hasattr(doc.meta, "future")
    item = {**fixture("listing.json")["items"][0], "future": "x"}
    assert ListingItem.from_wire(item).key == "docs/intro"


def test_models_are_frozen():
    doc = Document.from_wire(fixture("document.json"))
    with pytest.raises(dataclasses.FrozenInstanceError):
        doc.key = "other"  # type: ignore[misc]


def test_folder_node_and_walk_entry():
    raw = fixture("listing.json")
    node = FolderNode.from_wire(
        {
            "path": "docs",
            "title": "Docs",
            "description": None,
            "order": 1,
            "items": raw["items"][:1],
            "children": [
                {
                    "path": "docs/guides",
                    "title": "Guides",
                    "description": None,
                    "order": 2,
                    "items": [],
                    "children": [],
                }
            ],
        }
    )
    assert node.items[0].key == "docs/intro"
    assert node.children[0].path == "docs/guides"
    node.children.append(FolderNode("x", None, None, None, [], []))
    node.title = "Changed"
    assert node.title == "Changed"

    entry = WalkEntry.from_wire({"item": raw["items"][0], "document": fixture("document.json")})
    assert entry.item.key == "docs/intro"
    assert entry.document.key == "landing/hero"


@pytest.mark.parametrize(
    "model,schema",
    [
        (Meta, "ResolvedMeta"),
        (ListingItem, "DeliveryItem"),
        (Folder, "DeliveryFolder"),
        (FolderMeta, "DeliveryFolderMeta"),
        (SearchHit, "SearchHit"),
        (LakeMeta, "ResolvedLakeMeta"),
        (LakeFieldMeta, "LakeFieldMeta"),
        (Document, "ResolvedDocument"),
        (Listing, "DeliveryListing"),
        (SearchResult, "SearchResult"),
        (Lake, "ResolvedLake"),
    ],
)
def test_model_fields_match_openapi(model: Any, schema: str):
    wire = set(schemas[schema]["properties"])
    assert {to_camel(f.name) for f in dataclasses.fields(model)} == wire


def test_search_meta_matches_openapi():
    wire = set(schemas["SearchResult"]["properties"]["_meta"]["properties"])
    assert {to_camel(f.name) for f in dataclasses.fields(SearchMeta)} == wire


@pytest.mark.parametrize("flag", ["refsTruncated", "preview", "assetsTruncated"])
def test_a_document_flag_true_on_the_wire_is_true_on_the_model(flag: str):
    raw = fixture("document.json")
    raw["_meta"][flag] = True
    meta = Document.from_wire(raw).meta
    flags = {
        "refsTruncated": meta.refs_truncated,
        "preview": meta.preview,
        "assetsTruncated": meta.assets_truncated,
    }
    assert flags == {name: name == flag for name in flags}
    assert to_wire(Document.from_wire(raw))["_meta"][flag] is True


def test_a_lake_s_assets_truncated_true_on_the_wire_is_true_on_the_model():
    raw = fixture("lake.json")
    raw["_meta"]["assetsTruncated"] = True
    lake = Lake.from_wire(raw)
    assert lake.meta.assets_truncated is True
    assert to_wire(lake)["_meta"]["assetsTruncated"] is True
