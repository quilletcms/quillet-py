"""Copies the CMS's openapi.json into this repository.

Usage: uv run python scripts/api_sync.py <path to quillet-cms/openapi.json>
"""

import shutil
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(
            "usage: uv run python scripts/api_sync.py <path to quillet-cms/openapi.json>",
            file=sys.stderr,
        )
        return 1
    shutil.copyfile(Path(argv[1]).resolve(), Path("openapi.json").resolve())
    print("openapi.json refreshed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
