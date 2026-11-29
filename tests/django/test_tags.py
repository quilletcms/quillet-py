from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from django.apps import apps
from django.template import engines
from django.utils.html import conditional_escape
from django.utils.translation import gettext_lazy

import quilletcms.django
from quilletcms import AssetsConfig, Config, Document, Quillet, asset_url, srcset
from tests.helpers import fixture, json_response

PUBLIC_ID = "pub7aaaaaaaaaaaaaaaaaaaaaa"
CONFIG = Config(
    api_url="https://cms.test",
    project="acme",
    env="prod",
    key_id="app_test",
    key_secret="s3cret",
    assets=AssetsConfig(proxy_public=True),
)


@pytest.fixture
def client() -> Iterator[Quillet]:
    """The process client: public files proxied, so its asset URLs are the site's own."""
    http = httpx.Client(
        transport=httpx.MockTransport(lambda _: json_response(fixture("document.json")))
    )
    q = Quillet.from_config(CONFIG, http_client=http, cache=None)
    quilletcms.django._reset(client=q)
    yield q
    http.close()


def render(source: str, **context: Any) -> str:
    return engines["django"].from_string("{% load quillet %}" + source).render(context)


def test_markdown_is_rendered_unescaped_with_heading_ids_and_the_clients_asset_urls(
    client: Quillet,
) -> None:
    body = (
        "## Getting started\n\n"
        f"![A hero](/d/v1/acme/assets/{PUBLIC_ID}?w=640)\n\n"
        "<script>alert(1)</script>\n"
    )
    html = render("{{ body|quillet_markdown }}", body=body)
    assert '<h2 id="getting-started">Getting started</h2>' in html
    assert f'<img src="/media/{PUBLIC_ID}?w=640" alt="A hero">' in html
    assert "<script" not in html
    assert "alert" not in html
    assert html == client.render_markdown(body, heading_ids=True)


def test_markdown_of_a_lazy_translation_is_rendered(client: Quillet) -> None:
    html = render("{{ body|quillet_markdown }}", body=gettext_lazy("## Getting started"))
    assert html == '<h2 id="getting-started">Getting started</h2>\n'


def test_markdown_of_nothing_renders_empty(client: Quillet) -> None:
    assert render("[{{ body|quillet_markdown }}]", body=None) == "[]"
    assert render("[{{ body|quillet_markdown }}]", body="") == "[]"


def test_srcset_and_url_match_the_helpers(client: Quillet) -> None:
    doc = client.get("landing/hero")
    image = doc.content["image"]
    assert render("{{ asset|quillet_srcset }}", asset=image) == conditional_escape(srcset(image))
    assert render("{{ asset|quillet_url:640 }}", asset=image) == conditional_escape(
        asset_url(image, w=640)
    )
    assert render("{{ asset|quillet_url }}", asset=image) == conditional_escape(asset_url(image))


def test_url_of_an_asset_without_one_is_empty(client: Quillet) -> None:
    secret = client.get("landing/hero").content["secret"]
    assert render("[{{ asset|quillet_url:640 }}]", asset=secret) == "[]"
    assert render("[{{ asset|quillet_srcset }}]", asset=secret) == "[]"


def test_a_document_reads_in_a_template(client: Quillet) -> None:
    doc = client.get("landing/hero")
    assert isinstance(doc, Document)
    html = render("{{ doc.meta.version }} {{ doc.content.subtitle }}", doc=doc)
    assert html == "4 Welcome"
    assert render("{{ doc.content.title }}", doc=doc) == conditional_escape(doc.content["title"])


def test_the_app_is_labelled_quilletcms() -> None:
    config = apps.get_app_config("quilletcms")
    assert config.name == "quilletcms.django"
    assert render("{{ value|quillet_srcset }}", value={"url": "/media/x"}) == "/media/x"


@pytest.mark.parametrize(
    "value", [None, "", {}, {"url": None}, {"url": ""}, {"url": 5}, ["x"], "a string", 7]
)
def test_url_and_srcset_answer_nothing_for_what_is_not_an_asset(value: object) -> None:
    html = render("[{{ v|quillet_url:640 }}][{{ v|quillet_srcset }}]", v=value)
    assert html == "[][]"


def test_url_and_srcset_answer_nothing_for_a_missing_variable() -> None:
    assert render("[{{ nope|quillet_url:640 }}][{{ nope.image|quillet_srcset }}]") == "[][]"
