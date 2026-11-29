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
        return _js_number(value)
    return str(value)


def _js_number(value: float) -> str:
    """A finite float as JavaScript's `Number.prototype.toString` writes it (ECMA-262
    Number::toString): the shortest round-trip digits, in fixed notation from 1e-6 up to
    1e21 and in exponent form (`1e-7`, `1.5e+300`) outside it."""
    if value == 0:
        return "0"  # -0 included
    # `repr` is the shortest round-trip form, as JavaScript's is; it is read as text, so
    # nothing depends on the thread's `decimal` context.
    mantissa, _, power = repr(abs(value)).partition("e")
    whole, _, fraction = mantissa.partition(".")
    significant = (whole + fraction).lstrip("0")
    digits = significant.rstrip("0")
    exponent = int(power or 0) - len(fraction) + len(significant) - len(digits)
    k = len(digits)
    n = k + exponent  # the decimal point sits after the n-th digit
    out = "-" if value < 0 else ""
    if k <= n <= 21:
        return out + digits + "0" * (n - k)
    if 0 < n <= 21:
        return f"{out}{digits[:n]}.{digits[n:]}"
    if -6 < n <= 0:
        return f"{out}0.{'0' * -n}{digits}"
    e = n - 1
    mantissa = digits if k == 1 else f"{digits[0]}.{digits[1:]}"
    return f"{out}{mantissa}e{'+' if e > 0 else '-'}{abs(e)}"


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
