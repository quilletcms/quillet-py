from typing import Any

from quilletcms._core.models import FolderNode, Listing
from quilletcms._core.tree import WALK_DEPTH, boundary_folders, build_tree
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
