import dataclasses
import decimal
from typing import Any

import pytest

from quilletcms._core.errors import MissingVariableError
from quilletcms._core.interpolate import apply_vars, interpolate, interpolate_value
from quilletcms._core.models import Document
from tests.helpers import fixture


def test_replaces_placeholders_with_or_without_inner_whitespace():
    assert interpolate("hello {{user_name}}!", {"user_name": "Iegor"}) == "hello Iegor!"
    assert interpolate("hello {{  user_name }}!", {"user_name": "Iegor"}) == "hello Iegor!"


def test_walks_dotted_paths_and_stringifies_numbers_and_booleans():
    text = "{{ user.name }} is {{ user.age }}, {{ ok }}"
    assert interpolate(text, {"user": {"name": "A", "age": 3}, "ok": True}) == "A is 3, true"


@pytest.mark.parametrize(
    "value,text",
    [(True, "true"), (False, "false"), (3, "3"), (1.0, "1"), (1.5, "1.5"), ("x", "x")],
)
def test_values_are_written_as_javascript_writes_them(value: Any, text: str):
    assert interpolate("{{ v }}", {"v": value}) == text


def test_a_mapping_value_or_an_unknown_name_is_missing():
    assert interpolate("{{ user }}", {"user": {"name": "A"}}) == "{{ user }}"
    assert interpolate("a {{ nope }} b", {}) == "a {{ nope }} b"
    assert interpolate("a {{ nope }} b", {}, "empty") == "a  b"
    with pytest.raises(MissingVariableError):
        interpolate("a {{ nope }} b", {}, "throw", key="k", path="p")


def test_missing_throw_carries_the_variable_key_path_and_message():
    with pytest.raises(MissingVariableError) as e:
        interpolate("{{ nope }}", {}, "throw", key="landing/hero", path="title")
    assert (e.value.variable, e.value.key, e.value.path) == ("nope", "landing/hero", "title")
    assert e.value.code == "missing_variable"
    assert str(e.value) == "Variable {{ nope }} is not set (landing/hero at title)"


def test_none_is_a_missing_variable():
    assert interpolate("a {{ v }}", {"v": None}) == "a {{ v }}"  # pyright: ignore[reportArgumentType]
    assert interpolate("a {{ v }}", {"v": None}, "empty") == "a "  # pyright: ignore[reportArgumentType]


def test_none_on_the_path_is_missing_instead_of_crashing():
    vars: Any = {"user": None}
    assert interpolate("{{ user.name }}", vars) == "{{ user.name }}"
    assert interpolate("{{ user }}", vars) == "{{ user }}"
    with pytest.raises(MissingVariableError):
        interpolate("{{ user.name }}", vars, "throw")


def test_a_scalar_on_the_path_is_missing():
    assert interpolate("{{ user.name }}", {"user": "A"}) == "{{ user.name }}"


def test_an_escaped_brace_pair_is_literal_and_malformed_placeholders_are_left_alone():
    assert interpolate("use \\{{ name }} literally", {"name": "x"}) == "use {{ name }} literally"
    assert interpolate("{{ 1bad }} {{ a-b }} {{ }}", {"a": "x"}) == "{{ 1bad }} {{ a-b }} {{ }}"


def test_missing_throw_names_key_and_path():
    with pytest.raises(MissingVariableError) as e:
        interpolate_value({"blocks": [{"title": "{{ nope }}"}]}, {}, "throw", key="landing/hero")
    assert (e.value.variable, e.value.key, e.value.path) == (
        "nope",
        "landing/hero",
        "blocks.0.title",
    )


def test_interpolate_value_walks_any_value_and_reports_paths_from_where_it_starts():
    assert interpolate_value({"a": ["x {{ n }}"], "b": None}, {"n": 1}) == {"a": ["x 1"], "b": None}
    with pytest.raises(MissingVariableError) as e:
        interpolate_value({"a": ["{{ m }}"]}, {}, "throw", key="k")
    assert (e.value.variable, e.value.key, e.value.path) == ("m", "k", "a.0")
    with pytest.raises(MissingVariableError) as e:
        interpolate_value(["{{ m }}"], {}, "throw", path="blocks")
    assert e.value.path == "blocks.0"


def test_interpolate_value_leaves_an_assets_fields_alone():
    asset = fixture("document.json")["content"]["image"]
    touched = {**asset, "alt": "{{ name }}"}
    assert interpolate_value({"image": touched}, {"name": "x"}) == {"image": touched}


def test_interpolate_value_returns_a_new_value():
    body = {"a": ["{{ n }}"]}
    out = interpolate_value(body, {"n": 1})
    assert out == {"a": ["1"]}
    assert body == {"a": ["{{ n }}"]}


def _doc() -> Document:
    return Document.from_wire(fixture("document.json"))


def test_apply_vars_rewrites_a_json_body_and_leaves_assets_refs_and_meta_alone():
    doc = _doc()
    out = apply_vars(doc, {"user": {"name": "Iegor"}, "user_name": "Iegor"})
    assert out.content["title"] == "Hallo Iegor"
    assert out.content["blocks"][0]["body"] == "Hi Iegor!"
    assert out.content["image"] == doc.content["image"]
    assert out.content["cta"] == {"$ref": "components/cta"}
    assert out.meta is doc.meta
    assert (out.key, out.locale, out.type) == (doc.key, doc.locale, doc.type)
    assert doc.content["title"] == "Hallo {{ user.name }}"


@pytest.mark.parametrize("kind", ["md", "text"])
def test_apply_vars_rewrites_the_body_string_of_md_and_text_documents(kind: str):
    doc = dataclasses.replace(_doc(), type=kind, content="# Hi {{ name }}")
    assert apply_vars(doc, {"name": "there"}).content == "# Hi there"


def test_apply_vars_names_the_document_and_path_when_told_to_throw():
    with pytest.raises(MissingVariableError) as e:
        apply_vars(_doc(), {}, "throw")
    assert (e.value.variable, e.value.key, e.value.path) == ("user.name", "landing/hero", "title")


# Each expectation is what `node -e 'console.log(String(x))'` prints.
JS_NUMBERS = [
    (0.00001, "0.00001"),
    (0.000001, "0.000001"),
    (1e-7, "1e-7"),
    (1.5e-7, "1.5e-7"),
    (1e21, "1e+21"),
    (123e18, "123000000000000000000"),
    (123456789.125, "123456789.125"),
    (-0.5, "-0.5"),
    (-0.0, "0"),
    (0.1 + 0.2, "0.30000000000000004"),
    (1.5e300, "1.5e+300"),
    (2e-300, "2e-300"),
    (1.7976931348623157e308, "1.7976931348623157e+308"),
    (5e-324, "5e-324"),
    (float("nan"), "NaN"),
    (float("-inf"), "-Infinity"),
]


@pytest.mark.parametrize(("value", "written"), JS_NUMBERS)
def test_floats_are_written_as_javascript_writes_them(value: float, written: str):
    assert interpolate("{{ n }}", {"n": value}) == written


@pytest.mark.parametrize("setting", ["precision", "inexact"])
@pytest.mark.parametrize(("value", "written"), JS_NUMBERS)
def test_floats_ignore_the_thread_s_decimal_context(setting: str, value: float, written: str):
    with decimal.localcontext() as context:
        if setting == "precision":
            context.prec = 3
        else:
            context.traps[decimal.Inexact] = True
        assert interpolate("{{ n }}", {"n": value}) == written
