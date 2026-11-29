# Changelog

## 0.1.0

The first release.

- `Quillet` (sync, over `httpx.Client`) and `AsyncQuillet` (async, over `httpx.AsyncClient`)
  read the delivery API with the same methods: `get`, `list`, `walk`, `tree`, `search`, `lake`
  and `invalidate`. `walk` and `tree` cover a prefix's whole subtree unless given a `depth`;
  `get`, `list`, `walk` and `tree` take a `preview` token to read drafts, never cached.
  `lake` returns a lake's `fields` as the nested dictionary of its dotted paths, with
  `meta.fields` keyed by full path; `vars` and asset URLs apply at every depth.
- Configuration from keyword arguments, the `QUILLET_*` environment variables and the
  `.quilletrc` file the JavaScript SDK and the CLI share, validated together into one
  `ConfigError`. Keys never come from the file, and the secret stays out of `repr`,
  `Config.public_dict()`, error messages and logs.
- An in-memory response cache per client, revalidated with `If-None-Match`; `429` and `503`
  are retried with `Retry-After` or a doubling delay.
- Answers are dataclasses — `Document`, `Meta`, `Listing`, `FolderNode`, `SearchResult`,
  `Lake`, `WalkEntry` and their parts — all frozen but `FolderNode`, with `content` and lake
  `fields` left as plain JSON.
- Errors: `QuilletError` and `NotFoundError`, `UnauthorizedError`, `RateLimitedError`,
  `NetworkError`, `ConfigError`, `MissingVariableError`; every error from a read or from the
  configuration is a `QuilletError`, and every one pickles and copies.
- Assets: `url` rewritten to the site's own `/media/<id>` for private files (`assets.mode`,
  `assets.proxyPublic`), `asset_url`, `signed_url`, `srcset`, and the body helpers `is_asset`,
  `is_ref` and `walk_body`.
- The private-file proxy, streaming with the delivery key: `quilletcms.fastapi.asset_route` for
  FastAPI and Starlette, and `quilletcms.django.asset_view` for Django, async for ASGI and sync
  for WSGI.
- `quilletcms.django`: `get_client()` and `get_async_client()` from the `QUILLET` setting, and
  the template filters `quillet_markdown`, `quillet_srcset` and `quillet_url`.
- `interpolate` and `apply_vars` fill `{{ variables }}`; `render_markdown` renders GFM to HTML
  sanitised with GitHub's allow-list, with `heading_ids` matching the anchors search returns
  (`heading_slug`, `heading_slugs`) and `resolve_asset_url` for asset paths in the body.
- Typed (`py.typed`); Python 3.11 and later. Two extras install the frameworks the adapters
  import: `quilletcms[django]` (Django 5.2 and later) and `quilletcms[fastapi]` (Starlette 1.10
  and later).
