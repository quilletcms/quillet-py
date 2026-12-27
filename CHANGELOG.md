# Changelog

## 1.1.0

- A read times out. `timeout` (seconds, `0` for none) is httpx's timeout for each phase of a
  request. Unset, the `httpx` client the SDK builds gets 10 seconds, and an `http_client`
  handed in keeps its own timeouts: the SDK passes none of its own on a read. Set, by argument,
  the Django `QUILLET` setting or `.quilletrc` (`0` included), it is the timeout of the client
  the SDK builds and is passed with each read on one handed in. A read that runs out of time
  raises `QuilletTimeoutError` (code `timeout`), a `NetworkError` that is not retried, naming
  the timeout that applied. Before, the client the SDK built had httpx's default of 5 seconds,
  and a timeout was a plain `NetworkError`.
- An outage can be answered from the last good copy. An outage is a `NetworkError` (a timeout
  included) or an answer of 500 or above once the retries are spent; a 4xx is an answer, raised
  as ever. With `fallback_stale=True` the client keeps the last good answer of each read in
  memory (at most 1000) and answers it during an outage; `invalidate()` leaves these alone.
  For `fallback_backoff` seconds after an outage (default 30), a read that has a fallback is
  answered from it without trying the network.
- `snapshot` names a snapshot file, read and checked when the client is built, answered from
  when a read has no last good answer. Its keys carry no origin (`snapshot_key(url)`), so a
  snapshot taken against one CMS address serves a client configured with another. A file that
  does not exist or cannot be read, is not JSON, is not of format 1, was taken for another
  project or environment, or has no `entries` object is a `ConfigError`, in the JavaScript
  SDK's words.
- A read Quillet itself answers 401, 403, 404 or 410 is withdrawn: its last good copy is
  dropped and its snapshot entry is not used until it next answers well. Quillet's own answer
  is one whose body is its error envelope, a JSON object with a string `error`. The same status
  with any other body (an HTML page from a proxy or an ingress in front of Quillet, an empty
  body, one cut off before it could be read) is raised as ever and withdraws nothing. Any
  answer below 500 ends an outage. Reads with `at` or `preview` never fall back.
- `on_fallback` is called with a `FallbackEvent` (`source`, `url`, `error`) for each answer
  served from a fallback; what it raises is ignored. It is called synchronously, by the async
  client too, so a coroutine function (`async def`) is refused with a `ConfigError`. `client.status()` returns a `Status`
  (`degraded`, `since`, `last_error`).
- `.quilletrc` takes `timeout` and `fallback: {stale, backoff, snapshot}`, the JavaScript SDK's
  keys; a relative `fallback.snapshot` there is taken from the directory of that file. A
  relative `snapshot` given in code or in the Django setting is taken from the working
  directory, and an absolute one is used as it is. The Django `QUILLET` setting takes
  `timeout`, `fallback_stale`, `fallback_backoff`, `snapshot` and `on_fallback` by name.
- `quilletcms snapshot --out <file> [--lake <name>]... [--key <key>]... [--locale <tag>]...`
  (also `python -m quilletcms snapshot`) writes the file `snapshot` names. It reads each lake
  and key once per `--locale` (the configured locale when there is none) with the delivery key
  and the configured `refs`, and needs at least one `--lake` or `--key`. If any read fails it
  prints the error, writes nothing and exits 1; otherwise it prints
  `wrote <file> (<n> entries)`. The file is written beside `<file>` and renamed over it, so a
  reader never sees half of one. It takes the flags of the JavaScript SDK's
  `quillet-sdk snapshot`, and for the JSON the CMS sends the same answers give the same bytes,
  except that Python and JavaScript write very small and very large fractional numbers
  differently.
- `write_snapshot(client, out=, lakes=, keys=, locales=)` is the command as a function and
  returns how many entries it wrote; a `str` given for `lakes`, `keys` or `locales` is one
  name. `load_snapshot(path, project=, env=)` returns the whole snapshot (`format`,
  `project`, `env`, `createdAt` and `entries`), as the JavaScript SDK's `loadSnapshot` does,
  refused as the `snapshot` setting refuses it.
- An error answer whose body the network cuts off is read by its status alone.
- `httpx` 0.28.1 and later is accepted.

## 1.0.1

- `quilletcms.django.asset_view` is typed per client: given a `Quillet` it is a sync view,
  given an `AsyncQuillet` or nothing an async view returning a coroutine. With `django-stubs`
  installed, `path("…", asset_view())`, `path("…", asset_view(get_client()))` and the same
  wrapped in `login_required` now type-check under pyright and mypy; before, the view was typed
  as a union of the two and `path()` refused it. What the view does is unchanged.
- The README is exact about a preview `walk`, which the CMS refuses with 401 at the first
  document that is not the token's own; a listing item's `published_at`; the retry wait, where
  `Retry-After` counts only as a number of seconds and is capped at five seconds too; the
  proxy's bare answers, `Cache-Control: no-store`, with `Allow` on the 405; the async client's
  `aclose()`; and the `cwd` and `environ` keywords.
- The source archive's `.gitignore` lists only what the project's own tools leave behind.

## 1.0.0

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
