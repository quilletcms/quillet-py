"""`quilletcms` (and `python -m quilletcms`): the command line. Its one command, `snapshot`,
writes the file a client's `snapshot` setting names."""

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NoReturn

import httpx

from quilletcms._core.config import load_config
from quilletcms._core.errors import QuilletError
from quilletcms.client import Quillet
from quilletcms.snapshot import write_snapshot

USAGE = """\
usage: quilletcms snapshot --out <file> [--lake <name>]... [--key <key>]... [--locale <tag>]...

snapshot reads each --lake and --key once per --locale (the configured locale
when there is none) with the delivery key and the config's refs, and writes the
answers to <file>, the file the snapshot setting (fallback.snapshot in
.quilletrc) names so that a client can answer from it while Quillet is down.
It needs at least one --lake or --key. A relative <file> is taken from the
working directory. If any read fails, nothing is written and the exit code is 1."""


class _Unusable(Exception):
    """The command line cannot be read: the usage is printed and the exit code is 1."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _Unusable(message)


def _parser() -> _Parser:
    parser = _Parser(prog="quilletcms snapshot", add_help=False, allow_abbrev=False)
    parser.add_argument("-h", "--help", action="store_true")
    parser.add_argument("--out")
    parser.add_argument("--lake", action="append", default=[])
    parser.add_argument("--key", action="append", default=[])
    parser.add_argument("--locale", action="append", default=[])
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    _cwd: Path | None = None,
    _environ: Mapping[str, str] | None = None,
    _http_client: httpx.Client | None = None,
) -> int:
    """Runs the command line `argv` (default `sys.argv[1:]`) and returns the exit code: 0
    when the snapshot was written, 1 for everything else. `--help` prints the usage on
    stdout and returns 0; a command line that cannot be read prints it on stderr."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    if not args or args[0] != "snapshot":
        print(USAGE, file=sys.stderr)
        return 1
    try:
        flags = _parser().parse_args(args[1:])
    except _Unusable:
        flags = None
    if flags is not None and flags.help:
        print(USAGE)
        return 0
    if (
        flags is None
        or not flags.out
        or not (flags.lake or flags.key)
        or "" in [*flags.lake, *flags.key, *flags.locale]
    ):
        print(USAGE, file=sys.stderr)
        return 1

    cwd = Path.cwd() if _cwd is None else _cwd
    try:
        # The snapshot this command writes may not exist yet: the client does not load it.
        config = dataclasses.replace(load_config(cwd=cwd, environ=_environ), snapshot=None)
        with Quillet.from_config(config, http_client=_http_client, cache=None) as client:
            out = Path(os.path.abspath(cwd / flags.out))
            count = write_snapshot(
                client, out=out, lakes=flags.lake, keys=flags.key, locales=flags.locale
            )
    except (QuilletError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"wrote {out} ({'1 entry' if count == 1 else f'{count} entries'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
