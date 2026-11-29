import copy
from typing import Any

import pytest

from quilletcms._core.assets import (
    append_query,
    asset_url,
    convert_assets,
    proxy_path,
    signed_url,
    srcset,
    to_asset,
)
from quilletcms._core.config import AssetsConfig
from tests.helpers import fixture

content: dict[str, Any] = fixture("document.json")["content"]
image = content["image"]
brochure = content["brochure"]
secret = content["secret"]
proxy = AssetsConfig()
proxy_all = AssetsConfig(proxy_public=True)
signed = AssetsConfig(mode="signed")


@pytest.mark.parametrize(
    "config,asset,expected",
    [
        (proxy, image, image["url"]),
        (proxy, brochure, f"/media/{brochure['id']}"),
        (proxy_all, image, f"/media/{image['id']}"),
        (proxy_all, brochure, f"/media/{brochure['id']}"),
        (signed, image, image["url"]),
        (signed, brochure, brochure["url"]),
    ],
)
def test_to_asset_mode_by_visibility(config: AssetsConfig, asset: dict[str, Any], expected: str):
    a = to_asset(asset, config)
    assert a["url"] == expected
    assert a["originUrl"] == asset["url"]
    assert {k: v for k, v in a.items() if k not in ("url", "originUrl")} == {
        k: v for k, v in asset.items() if k != "url"
    }


@pytest.mark.parametrize("config", [proxy, proxy_all, signed])
@pytest.mark.parametrize("visibility", ["public", "private"])
def test_to_asset_keeps_null_null_in_every_cell(config: AssetsConfig, visibility: str):
    a = to_asset({**secret, "visibility": visibility}, config)
    assert (a["url"], a["originUrl"]) == (None, None)


def test_to_asset_does_not_change_its_input():
    before = copy.deepcopy(brochure)
    to_asset(brochure, proxy)
    assert brochure == before


def test_to_asset_honours_a_custom_path():
    assert to_asset(brochure, AssetsConfig(path="/files"))["url"] == f"/files/{brochure['id']}"


def test_proxy_path():
    assert proxy_path(proxy, "abc") == "/media/abc"


def test_convert_assets_converts_at_any_depth_leaves_the_rest_and_is_idempotent():
    raw = fixture("document.json")["content"]
    before = copy.deepcopy(raw)
    once = convert_assets({"page": raw, "list": [raw["image"]]}, proxy)
    assert once["page"]["brochure"]["originUrl"] == brochure["url"]
    assert once["page"]["brochure"]["url"] == f"/media/{brochure['id']}"
    assert once["list"][0]["originUrl"] == image["url"]
    assert once["page"]["cta"] == {"$ref": "components/cta"}
    assert once["page"]["blocks"][0]["body"] == "Hi {{ user_name }}!"
    assert convert_assets(once, proxy) == once
    assert raw == before


def test_append_query_uses_question_mark_or_ampersand():
    assert append_query("https://x/a", {"w": 320}) == "https://x/a?w=320"
    assert (
        append_query("https://x/a?exp=1&sig=s", {"w": 320, "f": "webp"})
        == "https://x/a?exp=1&sig=s&w=320&f=webp"
    )
    assert append_query("https://x/a", {}) == "https://x/a"
    assert append_query("https://x/a", {"w": None, "f": None}) == "https://x/a"
    assert append_query("https://x/a", {"f": "a b/c"}) == "https://x/a?f=a%20b%2Fc"


def test_asset_url_and_signed_url():
    a = to_asset(brochure, proxy)
    assert asset_url(a, w=640) == f"/media/{a['id']}?w=640"
    assert asset_url(a, w=640, f="webp") == f"/media/{a['id']}?w=640&f=webp"
    assert asset_url(a) == f"/media/{a['id']}"
    assert signed_url(a) == brochure["url"]
    assert asset_url(to_asset(secret, proxy)) is None
    assert signed_url(to_asset(secret, proxy)) is None


def test_srcset_lists_every_offered_width_or_the_subset_asked_for():
    a = to_asset(image, proxy)
    url = a["url"]
    assert srcset(a) == f"{url}?w=320 320w, {url}?w=640 640w, {url}?w=1200 1200w"
    assert srcset(a, widths=[640, 9999], format="webp") == f"{url}?w=640&f=webp 640w"


def test_srcset_with_an_existing_query():
    a = to_asset({**image, "url": image["url"] + "?exp=1&sig=s"}, signed)
    url = a["url"]
    assert srcset(a, widths=[320]) == f"{url}&w=320 320w"


def test_srcset_on_an_asset_with_no_widths():
    assert srcset(to_asset(brochure, signed)) == brochure["url"]
    assert srcset(to_asset({**secret, "url": "https://x/s"}, signed)) == "https://x/s"
    assert srcset(to_asset(secret, proxy)) == ""
