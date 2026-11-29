from typing import Any

from quilletcms._core.models import FolderNode, Listing
from quilletcms._core.tree import (
    WALK_DEPTH,
    boundary_folders,
    build_tree,
    further_listings,
    listing_depth,
    walk_items,
    walk_width,
)
from tests.helpers import fixture

DEEP = "docs/a/b/c/d/e/f/g/h/i/j/"


def listing(**overrides: Any) -> Listing:
    return Listing.from_wire({**fixture("listing.json"), **overrides})


def item(key: str) -> dict[str, Any]:
    return {**fixture("listing.json")["items"][0], "key": key}


def folder(path: str, title: str | None = None, order: float | None = None) -> dict[str, Any]:
    return {"title": title, "description": None, "order": order, "path": path}


def paths(node: FolderNode) -> list[str]:
    return [node.path, *(p for child in node.children for p in paths(child))]


def find(node: FolderNode, path: str) -> FolderNode | None:
    if node.path == path:
        return node
    return next((f for c in node.children if (f := find(c, path)) is not None), None)


def test_walk_depth_is_ten():
    assert WALK_DEPTH == 10


def test_nests_folders_and_items_ordered_by_order_then_path():
    tree = build_tree([listing()])
    assert tree.path == "docs"
    assert tree.title == "Docs"
    assert [i.key for i in tree.items] == ["docs/intro"]
    assert [c.path for c in tree.children] == ["docs/reference", "docs/guides"]
    assert tree.children[0].items[0].key == "docs/reference/api"
    assert tree.children[0].description == "API"
    assert tree.children[1].description is None


def test_no_node_path_ends_in_a_slash():
    tree = build_tree([listing()])
    assert paths(tree) == ["docs", "docs/reference", "docs/guides"]


def test_the_whole_environment_has_an_empty_root_path():
    tree = build_tree(
        [
            listing(
                prefix="", folder=None, folders=[folder("docs/", "Docs", 1)], items=[item("intro")]
            )
        ]
    )
    assert tree.path == ""
    assert tree.title is None
    assert [i.key for i in tree.items] == ["intro"]
    assert [c.path for c in tree.children] == ["docs"]


def test_children_without_an_order_follow_and_compare_by_code_point():
    tree = build_tree(
        [
            listing(
                folders=[
                    folder("docs/b/"),
                    folder("docs/a_z/"),
                    folder("docs/a-z/"),
                    folder("docs/zz/", order=0),
                ],
                items=[],
            )
        ]
    )
    # `-` (U+002D) sorts before `_` (U+005F) by code point.
    assert [c.path for c in tree.children] == ["docs/zz", "docs/a-z", "docs/a_z", "docs/b"]


def test_intermediate_folders_are_made_for_a_deep_path():
    tree = build_tree([listing(folders=[folder(DEEP)], items=[])])
    a = find(tree, "docs/a")
    assert a is not None
    assert [c.path for c in a.children] == ["docs/a/b"]
    assert find(tree, DEEP.rstrip("/")) is not None


def test_a_boundary_listing_keeps_its_folders_title_and_items():
    first = listing(folders=[folder(DEEP)], items=[])
    second = listing(
        prefix=DEEP,
        folder={"title": "J", "description": None, "order": None},
        folders=[],
        items=[item(f"{DEEP}k")],
    )
    tree = build_tree([first, second])
    j = find(tree, DEEP.rstrip("/"))
    assert j is not None
    assert j.title == "J"
    assert [i.key for i in j.items] == [f"{DEEP}k"]


def test_a_folder_outside_the_prefix_is_dropped_and_never_its_own_child():
    stray = fixture("listing.json")["folders"] + [folder("other/", "Other", 3)]
    tree = build_tree([listing(folders=stray)])
    seen: list[FolderNode] = []

    def visit(node: FolderNode) -> None:
        assert all(node is not s for s in seen)
        seen.append(node)
        for child in node.children:
            assert child is not node
            visit(child)

    visit(tree)
    assert [n.path for n in seen] == ["docs", "docs/reference", "docs/guides"]


def test_boundary_folders_are_exactly_ten_below_the_prefix():
    nine = "docs/a/b/c/d/e/f/g/h/i/"
    eleven = f"{DEEP}k/"
    got = boundary_folders(listing(folders=[folder(nine), folder(DEEP), folder(eleven)]), "docs/")
    assert got == [DEEP]
    assert boundary_folders(listing(folders=[folder("a/b/c/d/e/f/g/h/i/j/")]), "") == [
        "a/b/c/d/e/f/g/h/i/j/"
    ]


def test_listing_depth_is_every_level_unless_named():
    assert listing_depth(None) == WALK_DEPTH
    assert listing_depth(2) == 2
    assert listing_depth(0) == 0


def test_further_listings_are_the_boundary_folders_unless_a_depth_was_named():
    deep = listing(folders=[folder("docs/guides/"), folder(DEEP)])
    assert further_listings(deep, "docs/", None) == [DEEP]
    assert further_listings(deep, "docs/", 10) == []
    assert further_listings(deep, "docs/", 2) == []
    assert further_listings(listing(folders=[folder("docs/guides/")]), "docs/", None) == []


def test_walk_items_are_every_listing_s_items_in_order():
    first = listing(items=[item("docs/a"), item("docs/b")])
    second = listing(prefix=DEEP, items=[item(f"{DEEP}c")])
    assert [i.key for i in walk_items([first, second])] == ["docs/a", "docs/b", f"{DEEP}c"]
    assert walk_items([listing(items=[])]) == []
    assert walk_items([]) == []


def test_walk_width_is_the_concurrency_but_at_least_one():
    assert walk_width(4) == 4
    assert walk_width(1) == 1
    assert walk_width(0) == 1
    assert walk_width(-3) == 1
