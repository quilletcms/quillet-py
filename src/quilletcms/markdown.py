"""Markdown to HTML, with the CMS's heading anchors (spec §7).

`render_markdown` follows quillet-js's `renderMarkdown`: CommonMark with tables,
strikethrough, task lists, autolinked URLs and footnotes; raw HTML removed and the result
sanitised with GitHub's allow-list unless `allow_html`; and, when asked, an `id` on every
top-level `h2` and `h3` that is the anchor the CMS's search returns for that section.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TypedDict

import nh3
from markdown_it import MarkdownIt
from markdown_it.rules_block import (
    StateBlock,
    blockquote,
    fence,
    heading,
    hr,
    html_block,
    list_block,
    table,
)
from markdown_it.rules_core import StateCore
from markdown_it.token import Token
from mdit_py_plugins.footnote import footnote_plugin
from mdit_py_plugins.tasklists import tasklists_plugin

ResolveAssetUrl = Callable[[Mapping[str, str]], str]
"""Where a Markdown body's asset reference points: handed `{"id": ..., "path": ...}`."""


class MarkdownOptions(TypedDict, total=False):
    """`render_markdown`'s keywords, as the clients take them."""

    allow_html: bool
    heading_ids: bool
    resolve_asset_url: ResolveAssetUrl | None


# JavaScript's `\s`, which is what the CMS's slug and collapse rules are written in.
# Python's `str.isspace` disagrees with it (U+001C–U+001F, U+0085 and U+FEFF).
_JS_SPACE = "\t\n\v\f\r                  　﻿"
_JS_SPACE_RUN = re.compile(f"[{_JS_SPACE}]+")


def heading_slug(text: str) -> str:
    """The anchor a heading gets, shared with the CMS (delivery search spec §4.2).

    Lower-cased and trimmed; every character but a letter or number of any script,
    whitespace and `-` dropped; each whitespace character turned into `-`. A heading
    with nothing left is `section`, never an empty fragment.
    """
    kept: list[str] = []
    for char in text.lower().strip(_JS_SPACE):
        if char in _JS_SPACE:
            kept.append("-")
        elif char == "-" or unicodedata.category(char)[0] in "LN":
            kept.append(char)
    return "".join(kept) or "section"


def heading_slugs(texts: Sequence[str]) -> list[str]:
    """One document's slugs in document order, repeats suffixed `-1`, `-2`, …"""
    seen: dict[str, int] = {}
    slugs: list[str] = []
    for text in texts:
        base = heading_slug(text)
        count = seen.get(base, 0)
        seen[base] = count + 1
        slugs.append(base if count == 0 else f"{base}-{count}")
    return slugs


# --- the parser -------------------------------------------------------------------------------


def _any_link(url: str) -> bool:
    """Every link is parsed as a link, as remark parses it; the sanitiser judges its URL."""
    return True


# The blocks a GFM table's header row cannot be: in GFM the row is a paragraph's line, while
# markdown-it tries `table` first and would read `## a | b` over a delimiter row as one.
_NOT_A_TABLE_HEAD = (fence, blockquote, hr, list_block, html_block, heading)


def _gfm_table(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    if any(rule(state, start, end, True) for rule in _NOT_A_TABLE_HEAD):
        return False
    return table(state, start, end, silent)


@dataclass
class _Run:
    """One render's options and findings, carried through the parse in `env`."""

    strip_html: bool
    heading_texts: list[str] = field(default_factory=lambda: [])


_RUN = "quillet"


def _read_and_strip(state: StateCore) -> None:
    """Reads the headings' text, then deletes raw HTML, ahead of the task-list rule, whose
    checkboxes are `html_inline` tokens of its own."""
    run = state.env.get(_RUN)
    if not isinstance(run, _Run):
        return
    run.heading_texts = _heading_texts(state.tokens)
    if run.strip_html:
        state.tokens[:] = _without_raw_html(state.tokens)


def _parser() -> MarkdownIt:
    md = (
        MarkdownIt("commonmark", {"html": True, "linkify": True})
        .enable(["table", "strikethrough", "linkify"])
        .use(tasklists_plugin)
        # GFM has no inline `^[…]` footnotes; remark reads one as plain text.
        .use(footnote_plugin, inline=False)
    )
    md.block.ruler.at("table", _gfm_table, {"alt": ["paragraph", "reference"]})
    md.core.ruler.before("github-tasklists", "quillet_read_and_strip", _read_and_strip)
    md.validateLink = _any_link
    return md


# --- reading a heading as the CMS does --------------------------------------------------------


def _inline_text(children: Sequence[Token]) -> str:
    """`mdast-util-to-string` without image alt: what a heading's text is to the CMS.

    Text, inline code and raw inline HTML are their characters; a soft break is a newline;
    a hard break, an image and a footnote reference are nothing. Markup tokens (emphasis,
    links) are nothing, and the text between them is the text inside them.
    """
    parts: list[str] = []
    for child in children:
        # `text_special` is an entity or a backslash escape, not yet joined into `text`.
        if child.type in ("text", "text_special", "code_inline", "html_inline"):
            parts.append(child.content)
        elif child.type == "softbreak":
            parts.append("\n")
    return "".join(parts)


def _is_boundary(token: Token) -> bool:
    """A top-level `h2` or `h3`: a section the CMS indexes. One that raw HTML wraps
    (`<div>` … `## A` … `</div>`) is still top-level, in markdown-it as in remark."""
    return token.type == "heading_open" and token.level == 0 and token.tag in ("h2", "h3")


def _heading_texts(tokens: Sequence[Token]) -> list[str]:
    """The whitespace-collapsed text of each top-level `h2` and `h3`, in order."""
    texts: list[str] = []
    for index, token in enumerate(tokens):
        if _is_boundary(token):
            text = _inline_text(tokens[index + 1].children or [])
            texts.append(_JS_SPACE_RUN.sub(" ", text).strip(_JS_SPACE))
    return texts


# --- passes over the tokens -------------------------------------------------------------------

# `\Z` rather than `$`, which would let a trailing newline through.
_ASSET_REF = re.compile(r"^(/d/v1/[^/]+/assets/([a-z2-7]{26}))(\?[^\s)]*)?\Z")


def _resolve_assets(tokens: Sequence[Token], resolve: ResolveAssetUrl) -> None:
    """Hands each image `src` and link `href` that is a delivery asset path to `resolve`,
    and puts the query back on its answer."""
    for token in tokens:
        for child in token.children or []:
            attr = "src" if child.type == "image" else "href" if child.type == "link_open" else None
            url = child.attrGet(attr) if attr else None
            match = _ASSET_REF.match(url) if isinstance(url, str) else None
            if attr and match:
                resolved = resolve({"id": match[2], "path": match[1]})
                child.attrSet(attr, f"{resolved}{match[3] or ''}")


def _without_raw_html(tokens: Sequence[Token]) -> list[Token]:
    """The tokens with every raw HTML block and inline span deleted."""
    for token in tokens:
        if token.children:
            token.children = [child for child in token.children if child.type != "html_inline"]
    return [token for token in tokens if token.type != "html_block"]


_ALIGN = re.compile(r"^text-align:(left|right|center)$")


def _align_cells(tokens: Sequence[Token]) -> None:
    """A column's alignment as `align`, which the schema keeps, rather than `style`."""
    for token in tokens:
        style = token.attrGet("style") if token.type in ("th_open", "td_open") else None
        match = _ALIGN.match(style) if isinstance(style, str) else None
        if match:
            del token.attrs["style"]
            token.attrSet("align", match[1])


# --- the sanitiser: hast-util-sanitize's defaultSchema ----------------------------------------

_ARIA = {"aria-describedby", "aria-label", "aria-labelledby"}

_TAGS = {
    *("a", "b", "blockquote", "br", "code", "dd", "del", "details", "div", "dl", "dt", "em"),
    *("h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "input", "ins", "kbd", "li"),
    *("ol", "p", "picture", "pre", "q", "rp", "rt", "ruby", "s", "samp", "section", "source"),
    *("span", "strike", "strong", "sub", "summary", "sup", "table", "tbody", "td", "tfoot"),
    *("th", "thead", "tr", "tt", "ul", "var"),
}

_ATTRIBUTES: dict[str, set[str]] = {
    "a": {*_ARIA, "data-footnote-backref", "data-footnote-ref", "class", "href"},
    "blockquote": {"cite"},
    "code": {"class"},
    "del": {"cite"},
    "div": {"itemscope", "itemtype"},
    "dl": {*_ARIA},
    "h2": {"class"},
    "hr": {"class"},
    "img": {*_ARIA, "longdesc", "src"},
    "ins": {"cite"},
    "li": {"class"},
    "ol": {*_ARIA, "class"},
    "q": {"cite"},
    "section": {"data-footnotes", "class"},
    "source": {"srcset"},
    "summary": {*_ARIA},
    "sup": {"class"},
    "table": {*_ARIA},
    "ul": {*_ARIA, "class"},
    "*": {
        *("abbr", "accept", "accept-charset", "accesskey", "action", "align", "alt", "axis"),
        *("border", "cellpadding", "cellspacing", "char", "charoff", "charset", "checked"),
        *("clear", "colspan", "color", "cols", "compact", "coords", "datetime", "dir"),
        *("enctype", "frame", "hspace", "headers", "height", "hreflang", "for", "id"),
        *("ismap", "itemprop", "label", "lang", "maxlength", "media", "method", "multiple"),
        *("name", "nohref", "noshade", "nowrap", "open", "prompt", "readonly", "rev"),
        *("rowspan", "rows", "rules", "scope", "selected", "shape", "size", "span", "start"),
        *("summary", "tabindex", "title", "usemap", "valign", "value", "width"),
    },
}

# The schema's classes, plus the ones the footnote plugin writes where remark writes the
# schema's: `footnote-ref`, `footnotes-sep`, `footnotes-list`, `footnote-item`,
# `footnote-backref`.
_CLASSES: dict[str, set[str]] = {
    "a": {"data-footnote-backref", "footnote-backref"},
    "h2": {"sr-only"},
    "hr": {"footnotes-sep"},
    "li": {"task-list-item", "footnote-item"},
    "ol": {"contains-task-list", "footnotes-list"},
    "section": {"footnotes"},
    "sup": {"footnote-ref"},
    "ul": {"contains-task-list"},
}
_CODE_CLASS = re.compile(r"^language-.")

_PROTOCOLS: dict[str, tuple[str, ...]] = {
    "cite": ("http", "https"),
    "href": ("http", "https", "irc", "ircs", "mailto", "xmpp"),
    "longdesc": ("http", "https"),
    "src": ("http", "https"),
}


def _safe_protocol(url: str, protocols: tuple[str, ...]) -> bool:
    """hast-util-sanitize's rule: no colon ahead of the first `/`, `?` or `#` is no
    protocol at all; otherwise the protocol must be one of `protocols`."""
    colon = url.find(":")
    if colon < 0 or any(-1 < url.find(mark) < colon for mark in "/?#"):
        return True
    return url[:colon] in protocols


def _keep_attribute(tag: str, attr: str, value: str) -> str | None:
    if attr == "class":
        allowed = _CLASSES.get(tag, set())
        kept = [
            name
            for name in value.split()
            if name in allowed or (tag == "code" and _CODE_CLASS.match(name))
        ]
        return " ".join(kept) or None
    protocols = _PROTOCOLS.get(attr)
    if protocols is not None and not _safe_protocol(value, protocols):
        return None
    return value


_CLEANER = nh3.Cleaner(
    tags=_TAGS,
    clean_content_tags={"script"},
    attributes=_ATTRIBUTES,
    attribute_filter=_keep_attribute,
    link_rel=None,
    # A task list's checkbox, and only that: `required` in the schema.
    tag_attribute_values={"input": {"type": {"checkbox"}, "disabled": {"", "disabled"}}},
    set_tag_attribute_values={"input": {"type": "checkbox", "disabled": ""}},
    url_schemes={scheme for schemes in _PROTOCOLS.values() for scheme in schemes},
)

# --- heading ids, written on the output -------------------------------------------------------

_VOID = {
    *("area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source"),
    *("track", "wbr"),
}


class _TopLevelHeadings(HTMLParser):
    """Where each top-level `<h2` and `<h3` start tag begins, as `(line, column)`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.open: list[str] = []
        self.found: list[tuple[int, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self.open and tag in ("h2", "h3"):
            self.found.append(self.getpos())
        if tag not in _VOID:
            self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in self.open:
            while self.open.pop() != tag:
                pass


def _write_ids(html: str, slugs: Sequence[str]) -> str:
    """The i-th top-level `h2`/`h3` gets the i-th slug; on a count mismatch, none do."""
    parser = _TopLevelHeadings()
    parser.feed(html)
    parser.close()
    if len(parser.found) != len(slugs):
        return html
    # `getpos` counts lines by `\n` alone, which `str.splitlines` does not.
    line_starts = [0, *(index + 1 for index, char in enumerate(html) if char == "\n")]
    for (line, column), slug in reversed(list(zip(parser.found, slugs, strict=True))):
        at = line_starts[line - 1] + column + len("<h2")
        html = f'{html[:at]} id="{slug}"{html[at:]}'
    return html


_MD = _parser()

# --- the renderer -----------------------------------------------------------------------------


def render_markdown(
    text: str,
    *,
    allow_html: bool = False,
    heading_ids: bool = False,
    resolve_asset_url: ResolveAssetUrl | None = None,
) -> str:
    """Markdown to HTML, sanitised with GitHub's allow-list.

    `allow_html=True` keeps raw HTML from the source and turns the sanitiser off: use it
    for trusted content only, never for text that holds a visitor's or a variable's value.
    `heading_ids=True` puts the CMS's anchor on every top-level `h2` and `h3`, so a search
    hit's `anchor` lands on its section. `resolve_asset_url` is handed each
    `/d/v1/<slug>/assets/<id>` reference; left out, every URL is rendered as written.
    """
    run = _Run(strip_html=not allow_html)
    env: dict[str, object] = {_RUN: run}
    tokens = _MD.parse(text, env)
    if resolve_asset_url is not None:
        _resolve_assets(tokens, resolve_asset_url)
    _align_cells(tokens)
    slugs = heading_slugs(run.heading_texts) if heading_ids else None
    if allow_html:
        # No sanitiser runs, so the ids go on the Markdown headings' own tokens. Counting
        # `<h2>`s in the output would count raw HTML's too, and could shift an id onto one.
        if slugs is not None:
            boundaries = [token for token in tokens if _is_boundary(token)]
            for token, slug in zip(boundaries, slugs, strict=True):
                token.attrSet("id", slug)
        return _MD.renderer.render(tokens, _MD.options, env)
    # Raw HTML is gone, so the output's top-level headings are exactly the Markdown ones.
    html = _CLEANER.clean(_MD.renderer.render(tokens, _MD.options, env))
    return html if slugs is None else _write_ids(html, slugs)


def render_with_default_resolver(
    text: str, resolve_asset_url: ResolveAssetUrl, options: MarkdownOptions
) -> str:
    """`render_markdown` with `resolve_asset_url` filled in; one named in `options` wins."""
    merged: MarkdownOptions = {"resolve_asset_url": resolve_asset_url, **options}
    return render_markdown(text, **merged)
