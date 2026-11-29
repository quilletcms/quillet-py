"""`walk` and `tree` without the network: the options, which folders need a further
listing, and the nesting."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence

from quilletcms._core.models import FolderMeta, FolderNode, Listing, ListingItem

WALK_DEPTH = 10
"""A listing answers one level unless told otherwise; a walk means everything below.

One listing reaches this many folders down and no further — the CMS drops what lies
below and reports the folder — so a folder sitting exactly that far down is listed in turn.
"""

_LAST_SEGMENT = re.compile(r"[^/]+/\Z")


def _depth_below(path: str, prefix: str) -> int:
    """How many folders below `prefix` a slash-terminated `path` sits."""
    return len(path[len(prefix) :].split("/")) - 1


def boundary_folders(listing: Listing, prefix: str) -> list[str]:
    """The folder paths in `listing` exactly `WALK_DEPTH` below `prefix`, in listing order."""
    return [f.path for f in listing.folders if _depth_below(f.path, prefix) == WALK_DEPTH]


def listing_depth(depth: int | None) -> int:
    """The `depth` each walk or tree listing asks for: everything unless the caller named one."""
    return WALK_DEPTH if depth is None else depth


def further_listings(listing: Listing, prefix: str, depth: int | None) -> list[str]:
    """The folders a walk or tree lists in turn under `prefix`: those at the depth
    boundary, or none when the caller named a `depth`."""
    return [] if depth is not None else boundary_folders(listing, prefix)


def walk_items(listings: Sequence[Listing]) -> list[ListingItem]:
    """Every item of a walk's listings, in listing order."""
    return [item for listing in listings for item in listing.items]


def walk_width(concurrency: int) -> int:
    """How many documents a walk keeps outstanding: `concurrency`, but at least one."""
    return max(1, concurrency)


def _parent_of(path: str) -> str:
    return _LAST_SEGMENT.sub("", path)


def _folder_of(key: str) -> str:
    return key[: key.rfind("/") + 1]


def _without_slash(path: str) -> str:
    return path[:-1] if path.endswith("/") else path


def _by_order_then_path(node: FolderNode) -> tuple[float, str]:
    # Paths compare by code point, where the JS SDK uses `localeCompare` (spec §5).
    return (math.inf if node.order is None else node.order, node.path)


def _describe(node: FolderNode, meta: FolderMeta) -> None:
    node.title = meta.title
    node.description = meta.description
    node.order = meta.order


def build_tree(listings: Sequence[Listing]) -> FolderNode:
    """The listings nested by folder path; the first listing is the root's.

    A node's `path` carries no trailing slash — `docs/` answers `docs` and the whole
    environment answers `""` — although the wire's folder paths, which the map below
    is keyed by, do. Children sort by `order` (none last), then path.
    """
    first = listings[0]
    root = FolderNode(
        path=_without_slash(first.prefix),
        title=first.folder.title if first.folder else None,
        description=first.folder.description if first.folder else None,
        order=first.folder.order if first.folder else None,
        items=[],
        children=[],
    )
    nodes: dict[str, FolderNode] = {first.prefix: root}

    def node_for(path: str) -> FolderNode:
        existing = nodes.get(path)
        if existing is not None:
            return existing
        node = FolderNode(
            path=_without_slash(path),
            title=None,
            description=None,
            order=None,
            items=[],
            children=[],
        )
        nodes[path] = node
        # A path whose parent is itself — the root of a listing answered under a
        # different prefix — is left unattached rather than made its own child.
        parent = _parent_of(path)
        if parent != path:
            node_for(parent).children.append(node)
        return node

    for listing in listings:
        # A listing answered for a folder at the depth boundary carries that folder's
        # own `_index`, so the node keeps its title rather than a bare path's none.
        if listing.folder is not None:
            _describe(node_for(listing.prefix), listing.folder)
        for folder in listing.folders:
            _describe(node_for(folder.path), folder)
        for item in listing.items:
            node_for(_folder_of(item.key)).items.append(item)

    def sort(node: FolderNode) -> None:
        node.children.sort(key=_by_order_then_path)
        for child in node.children:
            sort(child)

    sort(root)
    return root
