from typing import Any

from quilletcms._core.body import ASSET_ID_PATTERN, is_asset, is_ref, walk_body

public_asset: dict[str, Any] = {
    "id": "abcdefghijklmnopqrstuvwxyz",
    "url": "https://cms.test/d/v1/acme/assets/abcdefghijklmnopqrstuvwxyz",
    "name": "hero.png",
    "mime": "image/png",
    "size": 1234,
    "width": 1200,
    "height": 800,
    "alt": "A hero",
    "caption": None,
    "decorative": False,
    "visibility": "public",
    "variants": {"widths": [320, 640, 1200], "formats": ["webp", "avif", "jpeg", "png"]},
}


def test_asset_id_pattern():
    assert ASSET_ID_PATTERN.match("abcdefghijklmnopqrstuvwxyz")
    assert ASSET_ID_PATTERN.match("pub7aaaaaaaaaaaaaaaaaaaaaa")
    assert not ASSET_ID_PATTERN.match("abcdefghijklmnopqrstuvwxy1")
    assert not ASSET_ID_PATTERN.match("abcdefghijklmnopqrstuvwxyza")


def test_is_asset_recognises_an_inlined_asset_and_nothing_else():
    assert is_asset(public_asset)
    assert is_asset({**public_asset, "url": None})
    assert not is_asset({"id": "short", "url": None, "mime": "x", "visibility": "public"})
    assert not is_asset({**public_asset, "visibility": "secret"})
    assert not is_asset({k: v for k, v in public_asset.items() if k != "url"})
    assert not is_asset({"$ref": "docs/intro"})
    assert not is_asset("abcdefghijklmnopqrstuvwxyz")
    assert not is_asset([public_asset])
    assert not is_asset(None)


def test_is_ref_recognises_an_unresolved_reference_only():
    assert is_ref({"$ref": "docs/intro"})
    assert not is_ref({"$ref": "docs/intro", "extra": 1})
    assert not is_ref({"ref": "x"})
    assert not is_ref({"$ref": 1})
    assert not is_ref(None)


def test_walk_visits_every_value_with_its_dotted_path_and_does_not_enter_an_asset():
    seen: list[str] = []
    walk_body(
        {"title": "T", "blocks": [{"image": public_asset, "n": 1}]},
        lambda _value, path: seen.append(path),
    )
    assert seen == ["", "title", "blocks", "blocks.0", "blocks.0.image", "blocks.0.n"]


def test_walk_hands_the_visitor_each_value():
    seen: list[tuple[Any, str]] = []
    walk_body(["a", 2], lambda value, path: seen.append((value, path)))
    assert seen == [(["a", 2], ""), ("a", "0"), (2, "1")]
