"""`{{ variable }}` interpolation in strings, delivered bodies and whole documents (spec §7)."""

from __future__ import annotations

import dataclasses
import math
import re
from collections.abc import Mapping
from typing import Literal, cast

from quilletcms._core.body import is_asset
from quilletcms._core.errors import MissingVariableError
from quilletcms._core.models import Document, Json

Missing = Literal["keep", "empty", "throw"]
"""What an unknown name becomes: left as written, removed, or an error."""

Vars = Mapping[str, "str | int | float | bool | Vars"]

_PLACEHOLDER = re.compile(
    r"\\\{\{|\{\{\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s*\}\}"
)
"""`\\{{` (escaped, first alternative) or `{{ name.path }}` (second). Names are letters,
digits and underscores, dot-separated, and nothing else."""


def _lookup(vars: Vars, name: str) -> str | int | float | bool | None:
    current: object = vars
    for part in name.split("."):
        if not isinstance(current, Mapping):
            return None  # a missing, None or scalar step is a missing variable, never a crash
        current = cast(Mapping[str, object], current).get(part)
    if isinstance(current, str | int | float):  # bool is an int
        return current
    return None  # None, a mapping or anything else is missing


def _js_string(value: str | int | float | bool) -> str:
    """The value as JavaScript's `String(value)` writes it."""
    if isinstance(value, bool):  # before int: a bool is an int
        return "true" if value else "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        if value.is_integer() and abs(value) < 1e21:
            return str(int(value))
        return repr(value)
    return str(value)


def interpolate(
    text: str,
    vars: Vars,
    missing: Missing = "keep",
    *,
    key: str | None = None,
    path: str | None = None,
) -> str:
    """`hello {{ user_name }}!` with `{"user_name": "Iegor"}` is `hello Iegor!`.

    `key` and `path` only feed the `MissingVariableError` raised when `missing="throw"`.
    """

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name is None:
            return "{{"
        value = _lookup(vars, name)
        if value is not None:
            return _js_string(value)
        if missing == "keep":
            return match.group(0)
        if missing == "empty":
            return ""
        raise MissingVariableError(name, key=key, path=path)

    return _PLACEHOLDER.sub(replace, text)


def interpolate_value(
    value: Json,
    vars: Vars,
    missing: Missing = "keep",
    *,
    key: str | None = None,
    path: str = "",
) -> Json:
    """Interpolation over any delivered value: every string at any depth, never an inlined
    asset's fields. `path` is where the value sits, so an error names the path from there.
    Returns a new value.
    """

    def apply(value: Json, path: str) -> Json:
        if isinstance(value, str):
            return interpolate(value, vars, missing, key=key, path=path)
        if is_asset(value):
            return value
        if isinstance(value, list):
            items = cast(list[Json], value)
            return [apply(v, f"{path}.{i}" if path else str(i)) for i, v in enumerate(items)]
        if isinstance(value, Mapping):
            entries = cast(Mapping[str, Json], value)
            return {k: apply(v, f"{path}.{k}" if path else k) for k, v in entries.items()}
        return value

    return apply(value, path)


def apply_vars(document: Document, vars: Vars, missing: Missing = "keep") -> Document:
    """Interpolation over a whole delivered document: the body string of an `md` or `text`
    document, every string at any depth of a `json` one. Never `meta`, never an inlined
    asset's fields. Returns a new document.
    """
    content = interpolate_value(document.content, vars, missing, key=document.key)
    return dataclasses.replace(document, content=content)
