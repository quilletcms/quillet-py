"""Copies the CMS's openapi.json into this repository.

Usage: uv run python scripts/api_sync.py <path to quillet-cms/openapi.json>
"""

import shutil
import sys
from pathlib import Path

# The repository root, wherever the script is run from.
ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(
            "usage: uv run python scripts/api_sync.py <path to quillet-cms/openapi.json>",
            file=sys.stderr,
        )
        return 1
    source = Path(argv[1]).resolve()
    if not source.is_file():
        print(f"{source} does not exist", file=sys.stderr)
        return 1
    shutil.copyfile(source, ROOT / "openapi.json")
    print("openapi.json refreshed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
