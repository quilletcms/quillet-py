import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest

from quilletcms import heading_slug, heading_slugs, render_markdown
from tests.conftest import API, MakeClient
from tests.helpers import FIXTURES, fixture

JS_REPO = Path(__file__).resolve().parents[1].parent / "quillet-js"

ASSET_ID = "a2b3c4d5e6f7g2h3i4j5k6l7m2"
REF = f"/d/v1/site/assets/{ASSET_ID}"


def to_media(ref: Mapping[str, str]) -> str:
    return f"/media/{ref['id']}"


# --- heading_slug and heading_slugs, against the CMS's own vector ---------------------------


def test_slug_pairs_match_the_shared_fixture() -> None:
    for pair in fixture("heading-slugs.json")["pairs"]:
        assert heading_slug(pair["text"]) == pair["slug"]


def test_duplicates_match_the_shared_fixture() -> None:
    d = fixture("heading-slugs.json")["duplicates"]
    assert heading_slugs(d["texts"]) == d["slugs"]


def test_a_slug_is_never_empty() -> None:
    assert heading_slug("—") == "section"
    assert heading_slug("") == "section"


def test_the_shared_fixture_is_byte_identical() -> None:
    theirs = JS_REPO / "test/fixtures/heading-slugs.json"
    if not theirs.exists():
        pytest.skip("quillet-js is not checked out beside this repository")
    assert (FIXTURES / "heading-slugs.json").read_bytes() == theirs.read_bytes()


# --- heading ids, against quillet-js's renderer ---------------------------------------------


def test_every_case_was_generated() -> None:
    cases = fixture("heading-markdown.cases.json")
    assert len(cases) >= 25
    assert [case["markdown"] for case in fixture("heading-markdown.json")] == cases


@pytest.mark.parametrize(
    "case", fixture("heading-markdown.json"), ids=lambda case: repr(case["markdown"][:40])
)
def test_rendered_ids_match_the_js_renderer(case: Any) -> None:
    html = render_markdown(case["markdown"], heading_ids=True)
    assert re.findall(r'<h[23] id="([^"]*)"', html) == case["ids"]


@pytest.mark.parametrize("pair", fixture("heading-slugs.json")["pairs"], ids=repr)
def test_renders_each_vector_text_with_its_own_id(pair: Any) -> None:
    html = render_markdown(f"## {pair['text']}\n\nBody.", heading_ids=True)
    assert f'<h2 id="{pair["slug"]}">' in html


HEADINGS = (
    "# Title\n\n## Promoting an Environment\n\nBody.\n\n### CI/CD\n\nMore.\n\n"
    "## Promoting an Environment\n\nAgain."
)


def test_emits_no_ids_by_default() -> None:
    assert "id=" not in render_markdown(HEADINGS)


def test_puts_the_shared_slug_on_h2_and_h3_with_duplicates_suffixed() -> None:
    html = render_markdown(HEADINGS, heading_ids=True)
    assert '<h2 id="promoting-an-environment">' in html
    assert '<h3 id="cicd">' in html
    assert '<h2 id="promoting-an-environment-1">' in html
    assert "<h1>Title</h1>" in html


def test_still_sanitises_with_ids_on() -> None:
    html = render_markdown("## Hi\n\n<script>alert(1)</script>", heading_ids=True)
    assert "<script" not in html
    assert '<h2 id="hi">' in html


def test_ids_only_the_top_level_heading_not_one_quoted_ahead_of_it() -> None:
    html = render_markdown("> ## Overview\n\n## Overview\n\nBody.", heading_ids=True)
    assert '<h2 id="overview">Overview</h2>' in html
    assert 'id="overview-1"' not in html


def test_leaves_a_heading_nested_in_a_list_item_without_an_id() -> None:
    assert "id=" not in render_markdown("- ## Overview\n\nBody.", heading_ids=True)


def test_reads_a_footnote_reference_as_nothing() -> None:
    html = render_markdown(
        "## Heading[^1]\n\nBody.\n\n## Heading\n\nMore.\n\n[^1]: A note.\n", heading_ids=True
    )
    assert '<h2 id="heading">' in html
    assert '<h2 id="heading-1">' in html
    assert 'id="heading1"' not in html


def test_reads_raw_html_in_a_heading_as_its_own_characters() -> None:
    html = render_markdown("## A <b>x</b> B\n\nBody.", heading_ids=True)
    assert '<h2 id="a-bxb-b">' in html
    assert "<b>" not in html


def test_leaves_image_alt_text_out() -> None:
    html = render_markdown("## Logo ![alt](x.png) here\n\nBody.", heading_ids=True)
    assert '<h2 id="logo-here">' in html


def test_writes_ids_with_raw_html_allowed() -> None:
    html = render_markdown("## A <b>x</b> B\n\nBody.", heading_ids=True, allow_html=True)
    assert '<h2 id="a-bxb-b">A <b>x</b> B</h2>' in html


def test_puts_ids_on_markdown_headings_not_raw_ones_when_html_is_kept() -> None:
    # quillet-js: '<div>\n<h2 id="a">A</h2>\n</div>\n<h2>raw</h2>'
    html = render_markdown(
        "<div>\n\n## A\n\n</div>\n\n<h2>raw</h2>\n", heading_ids=True, allow_html=True
    )
    assert '<h2 id="a">A</h2>' in html
    assert "<h2>raw</h2>" in html


def test_a_raw_top_level_h2_takes_no_slug_when_html_is_kept() -> None:
    # quillet-js: '<h2 id="a">A</h2>\n<h2>raw</h2>\n<h2 id="b">B</h2>'
    html = render_markdown("## A\n\n<h2>raw</h2>\n\n## B\n", heading_ids=True, allow_html=True)
    assert re.findall(r'<h2(?: id="([^"]*)")?>', html) == ["a", "", "b"]


# --- rendering --------------------------------------------------------------------------------


def test_renders_commonmark_and_gfm() -> None:
    html = render_markdown(
        "# Hi\n\nHello **you**\n\n| a | b |\n| - | - |\n| 1 | 2 |\n\n- [x] done\n- [ ] todo\n"
    )
    assert "<h1>Hi</h1>" in html
    assert "<p>Hello <strong>you</strong></p>" in html
    assert "<table>" in html
    assert "<td>1</td>" in html
    assert re.search(r"<input[^>]*checked[^>]*>", html)
    assert html.count('type="checkbox"') == 2
    assert html.count("disabled") == 2
    assert 'class="contains-task-list"' in html
    assert 'class="task-list-item"' in html


def test_keeps_table_alignment_through_the_sanitiser() -> None:
    html = render_markdown("| a | b |\n| :- | -: |\n| 1 | 2 |\n")
    assert '<th align="left">a</th>' in html
    assert '<td align="right">2</td>' in html
    assert "style=" not in html


def test_renders_strikethrough() -> None:
    assert "<s>gone</s>" in render_markdown("~~gone~~")


def test_renders_links_code_and_autolinks() -> None:
    html = render_markdown(
        "[Quillet](https://quillet.dev) and `code` and <https://a.test> and https://b.test/x"
    )
    assert '<a href="https://quillet.dev">Quillet</a>' in html
    assert "<code>code</code>" in html
    assert '<a href="https://a.test">https://a.test</a>' in html
    assert '<a href="https://b.test/x">https://b.test/x</a>' in html
    assert "rel=" not in html


def test_renders_footnotes() -> None:
    html = render_markdown("Text[^1] here.\n\n[^1]: The note.\n")
    assert '<sup class="footnote-ref"><a href="#fn1" id="fnref1">[1]</a></sup>' in html
    assert '<section class="footnotes">' in html
    assert '<li id="fn1" class="footnote-item">' in html
    assert "The note." in html
    assert 'href="#fnref1"' in html


def test_keeps_a_fenced_code_language() -> None:
    html = render_markdown("```python\nx = 1\n```\n")
    assert '<code class="language-python">' in html


def test_strips_raw_html_by_default() -> None:
    html = render_markdown('before <script>alert(1)</script> <b onclick="x()">bold</b> after')
    assert "<script" not in html
    assert "onclick" not in html
    assert "<b" not in html
    assert "before" in html
    assert "after" in html


def test_strips_a_raw_html_block_by_default() -> None:
    html = render_markdown("<div onclick=x>\n\n*kept*\n\n</div>\n\n<script>alert(1)</script>\n")
    assert "<div" not in html
    assert "alert(1)" not in html
    assert "<em>kept</em>" in html


def test_strips_raw_html_in_a_footnote_definition() -> None:
    html = render_markdown('Text[^1]\n\n[^1]: A <b onclick="x()">note</b> <img src=x>.\n')
    assert "note" in html
    assert "<b" not in html
    assert "onclick" not in html
    assert "<img" not in html


def test_strips_raw_html_in_a_table_cell() -> None:
    html = render_markdown('| a | b |\n| - | - |\n| <i onclick="x()">1</i> | <img src=x> |\n')
    assert "<td>1</td>" in html
    assert "<i" not in html
    assert "<img" not in html
    assert "onclick" not in html


def test_keeps_raw_html_when_allowed() -> None:
    html = render_markdown(
        'a <b onclick="x()">bold</b> b\n\n<script>alert(1)</script>\n', allow_html=True
    )
    assert '<b onclick="x()">bold</b>' in html
    assert "<script>alert(1)</script>" in html


def test_drops_a_javascript_href() -> None:
    html = render_markdown("[click](javascript:alert(1)) ![x](data:text/html,y)")
    assert "<a>click</a>" in html
    assert "javascript:" not in html
    assert "data:" not in html


def test_keeps_the_schema_protocols() -> None:
    html = render_markdown("[m](mailto:a@b.test) [i](irc://x.test/c) [r](/rel) [f](#frag)")
    for href in ("mailto:a@b.test", "irc://x.test/c", "/rel", "#frag"):
        assert f'href="{href}"' in html


def test_renders_nothing_for_nothing() -> None:
    assert render_markdown("") == ""


# --- asset references -------------------------------------------------------------------------


def test_rewrites_an_image() -> None:
    html = render_markdown(f"![Hero]({REF})", resolve_asset_url=to_media)
    assert f'<img src="/media/{ASSET_ID}" alt="Hero">' in html


def test_rewrites_a_link() -> None:
    html = render_markdown(f"[The brochure]({REF})", resolve_asset_url=to_media)
    assert f'<a href="/media/{ASSET_ID}">The brochure</a>' in html


def test_rewrites_a_reference_definition_for_every_use() -> None:
    html = render_markdown(
        f"![Hero][hero] and [again][hero]\n\n[hero]: {REF}?w=640\n", resolve_asset_url=to_media
    )
    assert f'<img src="/media/{ASSET_ID}?w=640" alt="Hero">' in html
    assert f'<a href="/media/{ASSET_ID}?w=640">again</a>' in html


def test_keeps_the_query() -> None:
    html = render_markdown(f"![Hero]({REF}?w=640&f=webp)", resolve_asset_url=to_media)
    assert f'src="/media/{ASSET_ID}?w=640&amp;f=webp"' in html


def test_hands_the_resolver_the_id_and_the_path_without_the_query() -> None:
    seen: list[dict[str, str]] = []

    def resolve(ref: Mapping[str, str]) -> str:
        seen.append(dict(ref))
        return to_media(ref)

    render_markdown(f"![Hero]({REF}?w=640)", resolve_asset_url=resolve)
    assert seen == [{"id": ASSET_ID, "path": REF}]


def test_leaves_an_absolute_url_and_any_other_path_alone() -> None:
    md = "\n\n".join(
        [
            f"[Quillet](https://quillet.dev{REF})",
            "![Local](/images/x.png)",
            "![No id](/d/v1/site/assets/not-an-id)",
            f"![Too deep](/d/v1/site/main/assets/{ASSET_ID})",
            f"![Content](/d/v1/site/content/{ASSET_ID})",
        ]
    )
    html = render_markdown(md, resolve_asset_url=to_media)
    assert "/media/" not in html
    assert f'href="https://quillet.dev{REF}"' in html
    assert 'src="/images/x.png"' in html


def test_survives_the_sanitiser_whether_the_answer_is_a_cms_url_or_a_site_path() -> None:
    absolute = render_markdown(
        f"![Hero]({REF})", resolve_asset_url=lambda ref: f"https://cms.test{ref['path']}"
    )
    assert f'src="https://cms.test{REF}"' in absolute
    assert f'src="/media/{ASSET_ID}"' in render_markdown(
        f"![Hero]({REF})", resolve_asset_url=to_media
    )


def test_renders_the_reference_as_written_without_a_resolver() -> None:
    assert f'src="{REF}?w=640"' in render_markdown(f"![Hero]({REF}?w=640)")


def test_leaves_the_heading_ids_alone() -> None:
    html = render_markdown(
        f"## Logo ![alt]({REF}) here\n\nBody.", heading_ids=True, resolve_asset_url=to_media
    )
    assert '<h2 id="logo-here">' in html
    assert f'src="/media/{ASSET_ID}"' in html


# --- on the clients ---------------------------------------------------------------------------


def unused(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"no request expected, got {request.url}")


@pytest.mark.anyio
async def test_the_client_resolves_to_the_cms_by_default(make_client: MakeClient) -> None:
    client = make_client(unused).client
    html = client.render_markdown(f"![Hero]({REF}?w=640)")
    assert f'src="{API}{REF}?w=640"' in html


@pytest.mark.anyio
async def test_the_client_resolves_to_its_proxy_when_public_files_are_proxied(
    make_client: MakeClient,
) -> None:
    client = make_client(unused, assets={"proxy_public": True}).client
    html = client.render_markdown(f"## Hi\n\n![Hero]({REF})", heading_ids=True)
    assert f'src="/media/{ASSET_ID}"' in html
    assert '<h2 id="hi">' in html


@pytest.mark.anyio
@pytest.mark.parametrize("proxy_public", [False, True])
async def test_an_explicit_resolver_wins_on_the_client(
    make_client: MakeClient, proxy_public: bool
) -> None:
    client = make_client(unused, assets={"proxy_public": proxy_public}).client
    html = client.render_markdown(
        f"![Hero]({REF})", resolve_asset_url=lambda ref: f"https://elsewhere.test/{ref['id']}"
    )
    assert f'src="https://elsewhere.test/{ASSET_ID}"' in html
