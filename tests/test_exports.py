import importlib.metadata
import subprocess
import sys

import quilletcms

PUBLIC = [
    "ASSET_ID_PATTERN",
    "AssetsConfig",
    "AsyncQuillet",
    "CacheEntry",
    "CacheStore",
    "Config",
    "ConfigError",
    "Document",
    "FallbackEvent",
    "Folder",
    "FolderMeta",
    "FolderNode",
    "KEY_PATTERN",
    "LAKE_NAME_PATTERN",
    "Lake",
    "LakeFieldMeta",
    "LakeMeta",
    "Listing",
    "ListingItem",
    "Meta",
    "MissingVariableError",
    "NetworkError",
    "NotFoundError",
    "PREFIX_PATTERN",
    "Quillet",
    "QuilletError",
    "QuilletTimeoutError",
    "RateLimitedError",
    "ResolveAssetUrl",
    "ResponseCache",
    "SearchHit",
    "SearchMeta",
    "SearchResult",
    "Status",
    "UnauthorizedError",
    "WALK_DEPTH",
    "WalkEntry",
    "__version__",
    "apply_vars",
    "asset_url",
    "heading_slug",
    "heading_slugs",
    "interpolate",
    "is_asset",
    "is_ref",
    "load_config",
    "load_snapshot",
    "render_markdown",
    "signed_url",
    "snapshot_key",
    "srcset",
    "walk_body",
    "write_snapshot",
]


def test_the_public_names_are_exactly_these() -> None:
    assert sorted(PUBLIC) == PUBLIC
    assert quilletcms.__all__ == PUBLIC


def test_every_public_name_resolves() -> None:
    for name in PUBLIC:
        assert getattr(quilletcms, name) is not None, name


def test_the_version_is_the_installed_distribution_s() -> None:
    assert importlib.metadata.version("quilletcms") == quilletcms.__version__


def test_importing_the_package_imports_no_framework() -> None:
    # In a fresh interpreter: this run has already imported Django for tests/django/.
    code = (
        "import sys, quilletcms, quilletcms.client, quilletcms.aclient, quilletcms.markdown, "
        "quilletcms.proxy, quilletcms.snapshot, quilletcms.__main__; "
        "print(sorted(m for m in sys.modules if m.split('.')[0] in ('django', 'starlette', "
        "'fastapi')))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert out.strip() == "[]"
