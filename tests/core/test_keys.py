import re

import pytest

from quilletcms._core.errors import QuilletError
from quilletcms._core.keys import (
    KEY_PATTERN,
    LAKE_NAME_PATTERN,
    PREFIX_PATTERN,
    assert_key,
    assert_lake_name,
    assert_prefix,
)


@pytest.mark.parametrize(
    "key",
    [
        "intro",
        "docs/guides/intro",
        "a1/b_2/c-3",
        "a.b_c-d",
        "docs/v1.2/intro",
        "_singletons/footer",
    ],
)
def test_accepts_slash_separated_lower_case_segments(key: str) -> None:
    assert_key(key)


@pytest.mark.parametrize(
    "key",
    [
        "",
        "Docs",
        "Docs/intro",
        "a//b",
        "/a",
        "a/",
        "docs/in tro",
        "-x",
        "docs/../x",
        "_singletons",
        "_schemas/x",
        "_index",
        "docs/_index",
    ],
)
def test_refuses_anything_else_as_a_key(key: str) -> None:
    with pytest.raises(QuilletError) as caught:
        assert_key(key)
    assert caught.value.code == "invalid_key"
    assert caught.value.status == 0


@pytest.mark.parametrize("prefix", ["", "docs/", "a/b/", "docs/guides/", "_singletons/"])
def test_accepts_empty_slash_terminated_and_singletons_prefixes(prefix: str) -> None:
    assert_prefix(prefix)


@pytest.mark.parametrize(
    "prefix",
    ["docs", "/docs/", "Docs/", "docs//", "_singletons", "_singletons/x/", "_schemas/"],
)
def test_refuses_a_prefix_without_its_slash_or_with_bad_segments(prefix: str) -> None:
    with pytest.raises(QuilletError) as caught:
        assert_prefix(prefix)
    assert caught.value.code == "invalid_prefix"
    assert caught.value.status == 0


@pytest.mark.parametrize("name", ["checkout-errors", "checkout.v2", "a_b", "0"])
def test_accepts_one_key_segment_as_a_lake_name(name: str) -> None:
    assert_lake_name(name)


@pytest.mark.parametrize(
    "name",
    ["", "A", "Checkout", "a/b", "_lakes/checkout-errors", "_a", ".a", "a b"],
)
def test_refuses_anything_else_as_a_lake_name(name: str) -> None:
    with pytest.raises(QuilletError) as caught:
        assert_lake_name(name)
    assert caught.value.code == "invalid_lake_name"
    assert caught.value.status == 0


def test_a_trailing_newline_is_not_part_of_a_key() -> None:
    for check in (assert_key, assert_lake_name):
        with pytest.raises(QuilletError):
            check("intro\n")
    with pytest.raises(QuilletError):
        assert_prefix("docs/\n")


@pytest.mark.parametrize(
    "pattern,valid_head",
    [(KEY_PATTERN, "docs"), (PREFIX_PATTERN, "docs/"), (LAKE_NAME_PATTERN, "checkout")],
)
@pytest.mark.parametrize("tail", ["/../x", " x", "!", "\n"])
def test_the_exported_patterns_check_the_whole_string(
    pattern: re.Pattern[str], valid_head: str, tail: str
) -> None:
    assert pattern.fullmatch(valid_head)
    assert pattern.match(valid_head + tail) is None
    assert pattern.search(valid_head + tail) is None
