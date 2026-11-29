# Quillet Python SDK — design

Date: 2026-11-29. Status: awaiting approval.

## 1. What this is

A Python package that reads published content from a Quillet CMS's delivery API and gets it ready to render in a Django or FastAPI site. It is the Python sibling of `@quilletcms/sdk` (`quillet-js`), whose design (`quillet-js/docs/superpowers/specs/2026-09-18-quillet-js-sdk-design.md`) and source are the reference for every behaviour not restated here.

**Why now.** The first consumer is a Django application served over ASGI, on Python 3.14, that already ships `httpx`. It needs CMS-managed copy, pages and translation sets rendered server-side. Nothing in Python exists for Quillet today.

**Who it is for.** A developer rendering Quillet content from a Python web app: fetch a document or a data lake in a view, fill `{{ variables }}`, turn Markdown into safe HTML, and serve private files through the site's own host.

### 1.1 Goals

- Everything the JS core client reads: `get`, `list`, `walk`, `tree`, `search`, `lake`, `invalidate`, with the same options, defaults, validation, caching, retries and errors.
- Usable from both sync code (classic Django views, management commands, templates) and async code (FastAPI, async Django views), without either wrapping the other.
- `{{ variables }}` interpolation and Markdown rendering that agree with the CMS: sanitised by default, heading ids equal to the anchors search returns.
- Asset helpers and a proxy for private files, with ready-made mounts for Django and for FastAPI/Starlette.
- The same `.quilletrc` file and `QUILLET_*` environment variables as the JS SDK and the CLI, so one project can share them.
- Published to PyPI, typed (`py.typed`), tested without a network.

### 1.2 Non-goals (this release)

- Writes of any kind; the management API; a CLI.
- Generating Python types from schemas. The JS `types` command receives TypeScript from the CMS; a Python equivalent needs its own design. `content` and lake `fields` are typed as plain JSON for now.
- A webhook receiver. `invalidate()` exists; wiring a webhook to it is the site's own view for now.
- A shared (Redis/Django-cache) response store. The store is behind a small protocol so one can be added later without changing the client.
- `quillet.config.{js,mjs,ts}` module configs — they are JavaScript. Only `.quilletrc` / `.quilletrc.json` are read.
- Byte-identical HTML with the JS renderer. The contract is the same Markdown features, the same sanitising policy and the same heading ids — not the same whitespace or attribute order.
- Docs-site pages. The README is in scope; the `sdk/python` section of the docs site is a follow-up once the package is released.

### 1.3 Anti-goals

- A sync API that secretly runs an event loop, or an async API that blocks one. Either would misbehave inside an ASGI Django worker.
- A heading id that differs from the CMS's anchor for any heading. A page with shifted ids is worse than a page with none.
- The key secret appearing in a `repr`, an exception message, a log line or a config file.
- Importing Django, Starlette or FastAPI from the core package. A FastAPI site must not need Django installed, and the reverse.
- Naming any private consumer in this repository.

## 2. Approaches considered

**A. Hand-written port with a shared sans-IO core and two thin clients (chosen).** All logic that does not touch the network — URL building, key validation, the cache, retry timing, error mapping, asset conversion, interpolation, tree building, Markdown — is written once as plain functions. `Quillet` (sync, over `httpx.Client`) and `AsyncQuillet` (async, over `httpx.AsyncClient`) each add only the request loop. Costs: two small request loops and two `walk` implementations to keep in step; a shared test suite parametrised over both keeps them honest.

**B. Generate a client from `openapi.json` and wrap it.** Rejected: the OpenAPI document is ten thousand lines and mostly the management API; the delivery surface is six routes. A generator would add a large dependency and generated code for everything the SDK refuses to do, and none of what makes the SDK useful (cache, assets, interpolation, Markdown) comes from it.

**C. One async client, with sync methods that call `asyncio.run` / `async_to_sync`.** Rejected: a sync call made from a thread that already has a running loop — exactly what a sync Django view under ASGI is adjacent to — either raises or hops threads per call. It is the first anti-goal.

**D. Sync only.** Rejected: FastAPI is a named target, and a blocking read in an async route stalls the loop.

Chosen by the author of this document on the user's standing instruction to take the recommended option; the user approves it by approving this document.

## 3. Package

| | |
|---|---|
| Repository | `quilletcms/quillet-py` |
| PyPI distribution | `quilletcms` |
| Import name | `quilletcms` |
| First version | `1.0.0` |
| Licence | MIT, as the JS SDK |
| Python | `>=3.11`; developed on 3.15; CI on 3.11 and 3.15 |

**The name.** `quillet` on PyPI belongs to an unrelated package (a Flask newsletter app) that also installs a top-level `quillet` module, so neither the distribution name nor the import name can be `quillet`. `quilletcms` matches the npm scope `@quilletcms` and the GitHub organisation. `quillet-sdk`, `quilletcms-sdk` and `quillet-py` are also free; they were passed over because a distribution name that differs from its import name is a standing source of confusion.

**Runtime dependencies** (latest at the time of writing; the plan re-verifies each against PyPI before pinning a floor):

- `httpx` (0.29) — the only HTTP library that offers matching sync and async clients, streaming, and an injectable transport for tests.
- `markdown-it-py` (4.3) with `mdit-py-plugins` (0.7) and `linkify-it-py` (2.2) — CommonMark plus the GFM pieces remark-gfm provides: tables, strikethrough, task lists, autolinks, footnotes.
- `nh3` (0.3.8) — the sanitiser, a binding to the Rust `ammonia` library, shipped as wheels.

Django and Starlette are **not** dependencies. `quilletcms.django` and `quilletcms.fastapi` import their framework at module import and are never imported by the core.

**Layout**

```
src/quilletcms/
  __init__.py        public names
  py.typed
  _core/             sans-IO: urls, keys, cache, retry, errors, assets, body,
                     interpolate, tree, config, models
  client.py          Quillet        (sync)
  aclient.py         AsyncQuillet   (async)
  markdown.py        render_markdown, heading_slug, heading_slugs
  proxy.py           the asset proxy's request/response logic, framework-free
  django/            asset view, settings-based client, template tags
  fastapi.py         asset endpoint for Starlette and FastAPI
tests/
  fixtures/          document.json, listing.json, lake.json, heading-slugs.json
openapi.json         copied from quillet-cms by scripts/api_sync.py
```

**Tooling.** `hatchling` build backend; `uv` for the environment and lockfile (needs `uv` installed once on the development machine); `ruff` for lint and format; `pyright` in strict mode; `pytest` with `anyio` for the async half; `httpx.MockTransport` for every HTTP test, so no mocking library is needed.

## 4. Configuration

Same sources, same precedence, same names as the JS SDK §3: **code over environment over file over defaults**, validated together with every problem reported in one `ConfigError`.

- File: `QUILLET_CONFIG` if set (must exist), else the first `.quilletrc` or `.quilletrc.json` found walking up from the working directory. JSON. Keys: `apiUrl`, `project`, `env`, `locale`, `refs`, `cache.ttl`, `assets.{mode,path,proxyPublic,maxAge}`, `retry.attempts`. The CLI's `sync` key is accepted and ignored. A `key` in the file is refused. Unknown keys are refused. `${VAR}` is substituted in any string, except `${QUILLET_KEY_ID}`, `${QUILLET_KEY_SECRET}` and `${QUILLET_MANAGEMENT_KEY}`, which are refused.
- Environment: `QUILLET_API_URL`, `QUILLET_PROJECT`, `QUILLET_ENV`, `QUILLET_LOCALE`, `QUILLET_KEY_ID`, `QUILLET_KEY_SECRET`.
- Defaults: `refs` 3, `cache.ttl` 0, `assets` `proxy` / `/media` / `proxyPublic` false / `maxAge` 300, `retry.attempts` 2.
- Validation rules are the JS ones verbatim (origin-only `apiUrl`, slug `project` and `env`, `refs` 0–5, and so on). An invalid `apiUrl` is never echoed in the message.

The file keeps its camelCase keys because it is shared with the JS SDK and the CLI. In Python code the same settings are snake_case keyword arguments and attributes:

```python
from quilletcms import Quillet, AsyncQuillet

q = Quillet()                                   # file + environment
q = Quillet(env="staging", cache_ttl=60)        # code wins
q = Quillet(assets={"proxy_public": True})
```

The resolved configuration is a frozen dataclass, `q.config`. Its `repr` and `public_dict()` omit the key secret (`dataclasses.asdict` cannot).

A client owns an `httpx` client and is meant to be created once per process and reused; `close()` / `aclose()` and the context-manager forms release it. An `http_client=` argument accepts a caller's own `httpx.Client` / `httpx.AsyncClient` (timeouts, proxies, a test transport), which the SDK then does not close.

## 5. Reading

```python
doc   = q.get("landing/hero", locale="de-DE", vars={"user_name": "Ada"})
nav   = q.list("docs/", depth=2)
tree  = q.tree("docs/")
hits  = q.search("promotion", prefix="docs/", tags=["guide"], limit=5)
copy  = q.lake("checkout-errors", locale="uk-UA", vars={"name": "Ada"})
for entry in q.walk("docs/"):
    entry.item, entry.document

doc = await aq.get("landing/hero")
async for entry in aq.walk("docs/"): ...
```

Both clients have the same methods with the same signatures; the async ones are coroutines and `walk` is an async iterator.

| Method | Options | Notes |
|---|---|---|
| `get(key)` | `locale`, `at`, `preview`, `refs`, `vars`, `missing` | `at` takes a `datetime` (must be timezone-aware; sent as UTC ISO-8601) or a string |
| `list(prefix="")` | `locale`, `at`, `preview`, `depth`, `tags` | |
| `search(q)` | `locale`, `prefix`, `tags`, `limit`, `offset` | no `at`, no `preview` |
| `lake(name)` | `locale`, `vars`, `missing` | no `at`, `preview` or `refs` |
| `walk(prefix="")` | list options + `refs`, `concurrency` (4), `vars`, `missing` | yields in listing order |
| `tree(prefix="")` | list options | |
| `invalidate(key=None)` | | a key also drops every cached lake |

Behaviour is the JS client's: key, prefix and lake-name grammar checked before any request; `locale` and `refs` default from the configuration; `walk` and `tree` reach every level, following a folder that sits exactly ten levels down with a further listing, unless a `depth` is given; `tree` nodes carry no trailing slash and children sort by `order` then path. Paths are compared by code point, where JS uses `localeCompare`; folder segments are lower-case ASCII letters, digits, `.`, `_` and `-` by the key grammar, so the two orders can differ only between siblings with no `order` whose names differ at one of those three punctuation characters. That difference is accepted and documented rather than bought with an ICU dependency.

`walk` concurrency: the sync client fetches documents on a small thread pool (an `httpx.Client` is thread-safe); the async client uses tasks. Both start requests in listing order, keep at most `concurrency` in flight, and yield in listing order. An error surfaces at the entry it belongs to.

### 5.1 What comes back

Envelopes are frozen dataclasses with snake_case attributes; the JSON inside them is left exactly as the CMS sent it.

- `Document`: `key`, `locale`, `type`, `content`, `meta`
- `Meta`: `resolved_locale`, `fallback_locale`, `fallbacks`, `version`, `published_at`, `content_hash`, `refs`, `refs_truncated`, `preview`, `assets`, `assets_truncated`
- `Listing`: `prefix`, `locale`, `folder`, `folders`, `items`; `ListingItem`, `Folder`, `FolderMeta` likewise
- `FolderNode`: `path`, `title`, `description`, `order`, `items`, `children`
- `SearchResult`: `hits`, `total`, `meta`; `SearchHit`: `key`, `title`, `heading`, `anchor`, `snippet`, `score`, `locale`, `fallback_locale`
- `Lake`: `name` and the route's other top-level fields, `fields`, `meta`; `meta.fields[name]` is a `LakeFieldMeta`
- `WalkEntry`: `item`, `document`

Two reasons for dataclasses rather than raw dictionaries. The wire's `_meta` cannot be reached from a Django template, which refuses any attribute beginning with an underscore — `{{ doc.meta.version }}` works, `{{ doc._meta.version }}` is a syntax error. And attribute access is what a type checker and an editor can follow.

`content` and lake `fields` stay plain `dict` / `list` / `str` values: they are the author's own shapes, and a template reads `{{ doc.content.title }}` from a dictionary without help. Timestamps stay the ISO strings the API sent. An unknown field on the wire is ignored rather than an error, so a newer CMS does not break an older SDK. A test compares each dataclass's fields with the matching schema in `openapi.json`, so a field the API gains is noticed when the file is synced.

Every value handed to a caller is the caller's own copy; mutating it cannot corrupt the cache.

### 5.2 Cache

One entry per request URL in an in-memory LRU bounded at 1000 entries, per client. `cache_ttl` seconds of freshness (0 by default: every read revalidates); a stale entry is revalidated with `If-None-Match` and a 304 answers from the store. Reads with `at` or `preview` are never stored. `vars` are applied after the store, so a caller's values never enter it. The store is guarded by a lock, since the sync client is used from several threads.

The store implements a three-method protocol (`get`, `set`, `delete_where` plus `clear`); `cache=None` turns caching off, `cache=<object>` supplies another.

### 5.3 Transport, retries, errors

Basic auth with `key_id:key_secret`. `GET` only. Retries on 429 and 503, `retry.attempts` times, waiting `Retry-After` when sent, else 250 ms doubling, both capped at five seconds. Redirects are not followed.

Errors, all subclasses of `QuilletError` with `status`, `code` and `details`: `NotFoundError` (404), `UnauthorizedError` (401, 403), `RateLimitedError` (429, with `retry_after`), `NetworkError` (connection failure; names the origin only), `ConfigError`, `MissingVariableError`. The API's error envelope supplies `code` and the message; the secret is redacted from both and from `details`.

## 6. Assets

An inlined asset in `content` is a dictionary as delivered, and the client adds `originUrl` and rewrites `url` by the JS rule (§5.1 there): in `proxy` mode a private file — and a public one when `proxy_public` is set — gets `<assets.path>/<id>`; otherwise `url` is the API's own. The key stays `originUrl`, in the wire's spelling, because it sits among wire fields and the same documentation then describes both SDKs.

Helpers, as functions in `quilletcms` and as `q.assets.*`:

- `asset_url(asset, w=None, f=None)`
- `signed_url(asset)`
- `srcset(asset, widths=None, format=None)`
- `q.assets.resolve_markdown_url(ref)`

Body helpers: `is_asset(value)`, `is_ref(value)`, `walk_body(content, visitor)`.

### 6.1 The proxy

`quilletcms.proxy` holds the framework-free part: given a method, a path, a query and request headers it produces the upstream request, and given the upstream status and headers it produces the status and headers to answer with. The rules are the JS handler's: `GET` and `HEAD` only (405 otherwise); a malformed id answers 404 without an upstream call; `w` and `f` pass through; `Range`, `If-None-Match` and `If-Range` are forwarded; 200/206/304/416 pass through with the allow-listed headers; 401/403/404 all become 404; anything else is 502 and logged once per status through the `quilletcms` logger; `Cache-Control` is the upstream's when public, else `private, max-age=<max_age>`. Bytes are streamed, never buffered.

Deciding whether *this reader* may see the file is the site's job, before the proxy is called.

**Django** — `quilletcms.django`:

```python
# urls.py
from quilletcms.django import asset_view
urlpatterns = [path("media/<str:asset_id>", asset_view())]
```

`asset_view(client=None)` returns an **async** view when given an `AsyncQuillet` or nothing, and a **sync** view when given a `Quillet`. With no argument it uses `get_async_client()`. Both answer a `StreamingHttpResponse`. Wrap it in the site's own decorator (`login_required`, a permission check) to decide who may read.

The view must match the server, because Django only streams when the two agree: an async view streams under ASGI and a sync view streams under WSGI. An async view under WSGI reads the file into memory and answers a plain response; a sync view under ASGI is buffered by Django, with its own warning. So the default (async) is right for an ASGI deployment, and a WSGI site passes `asset_view(get_client())`. The README says this in the Django section. Adapter tests cover the async view over ASGI and the sync view over WSGI, each asserting the body is streamed.

`quilletcms.django.get_client()` builds one sync client per process, lazily, from an optional `QUILLET = {...}` dictionary in Django settings (the snake_case keyword arguments of §4) on top of the file and the environment. `get_async_client()` does the same but keeps one client **per running event loop**, because an `httpx.AsyncClient` cannot be shared across loops: under ASGI there is one loop and so one client; under WSGI, where Django gives each async view a fresh loop, each call gets a fresh client and the shared cache is lost — correct, but a reason to use the sync client there.

Template tags, `{% load quillet %}`: `{{ body|quillet_markdown }}` (marked safe; rendered with the client's asset resolver and `heading_ids` on), `{{ asset|quillet_srcset }}`, `{{ asset|quillet_url:640 }}`.

Supported: Django 5.2 LTS and later.

**FastAPI / Starlette** — `quilletcms.fastapi`:

```python
from quilletcms.fastapi import asset_route
app.add_api_route("/media/{asset_id}", asset_route(aq), methods=["GET", "HEAD"])
```

`asset_route(client)` returns an async endpoint taking a Starlette `Request` and answering a `StreamingResponse`; it needs an `AsyncQuillet`. It uses only Starlette, so it mounts in a plain Starlette app too. Guard it with the site's own dependency.

## 7. Variables and Markdown

`interpolate(text, vars, missing="keep")` and `apply_vars(document, vars, missing="keep")` follow the JS rules exactly: `{{ name }}` and `{{ a.b }}`, `\{{` escapes, `missing` is `keep`, `empty` or `throw`, every string at any depth of a body is visited, an asset's fields never are. A boolean is written `true` / `false`, as JavaScript writes it, so one document renders the same from either SDK.

`render_markdown(text, allow_html=False, heading_ids=False, resolve_asset_url=None)` is a plain synchronous function; `q.render_markdown(text, **options)` fills in the client's resolver.

- **Features**: CommonMark, tables, strikethrough, task lists, autolinked URLs, footnotes.
- **Raw HTML**: with `allow_html=False`, raw HTML in the source is removed before rendering — not escaped and not kept — so a variable's value cannot become markup, and the output is then passed through the sanitiser with an allow-list modelled on GitHub's (the schema `rehype-sanitize` uses). With `allow_html=True` raw HTML is kept and sanitising is off entirely; this is for trusted content only and the docstring says so.
- **Heading ids**: off by default. On, every top-level `h2` and `h3` gets `id="<slug>"`, written after sanitising, where the slug is `heading_slug` of the heading's Markdown text — text, inline code and raw inline HTML contribute their characters; image alt text and footnote references contribute nothing; whitespace is collapsed — and repeats are suffixed `-1`, `-2` in document order by `heading_slugs`. Headings inside a blockquote or list item get no id and consume no suffix. `tests/fixtures/heading-slugs.json` is the JS repository's file, byte-identical, and a test asserts both the slug pairs and the renderer's ids against it. The cases the JS source documents (`## Heading[^1]`, `## A <b>x</b> B`, a quoted `## Overview` ahead of a real one) are tests here too.

  The shared fixture only proves the text-to-slug step. The riskier step is reading a heading's text out of `markdown-it-py` tokens the way `mdast-util-to-string` reads it from the CMS's tree: entities, backslash escapes, emphasis, links, autolinks, hard breaks, setext headings, inline code, raw HTML, footnote references, image alt. That is covered by a second fixture, `tests/fixtures/heading-markdown.json`: a list of Markdown documents each with the ids expected on its headings, where the expected ids are **generated by running `quillet-js`'s `renderMarkdown(…, { headingIds: true })`** over the same inputs (a small script in `scripts/`, run by hand when cases are added, its output committed). This file lives only in this repository; nothing changes in `quillet-js` or `quillet-cms` for this release.
- **Asset references**: a `/d/v1/<slug>/assets/<id>` path (optional query) in an image, a link or a reference definition is handed to `resolve_asset_url({"id", "path"})`, and the query is put back on the answer. Everything else is left as written.

`heading_slug` uses Unicode letter and number classes. Python's `re` has no `\p{L}`; the implementation uses `str.isalnum`-equivalent Unicode category checks (`L*` and `N*`) so no extra dependency is needed, and the fixture is what proves it right.

## 8. Testing

No test touches the network. A fake transport (`httpx.MockTransport`) records requests and plays responses.

- Client tests are written once and run against both `Quillet` and `AsyncQuillet`: the URL for each method and option, auth header, grammar checks made before any request, 304 from the store, `ttl`, `at` and `preview` never stored, `invalidate` by key and wholesale and its effect on lakes, LRU eviction, retries with and without `Retry-After`, each error class with the secret redacted, copies handed out rather than the stored value, `walk` order and concurrency bound and error placement, `tree` nesting and the ten-level follow.
- Config: the JS cases — precedence, `${VAR}`, credential variables refused, search order and `QUILLET_CONFIG`, a key in the file refused, the CLI's `sync` ignored, all problems reported together, secret absent from `repr`.
- Assets and proxy: the six mode-by-visibility cells; `srcset` variants; the proxy's status and header table; streaming verified by a body that is never fully read.
- Interpolation and Markdown as §7, including the shared fixture.
- Django and FastAPI adapters, each against the real framework's test client, in CI jobs that install that framework.
- Models against `openapi.json`.
- A smoke suite against a live CMS, run only when `QUILLET_SMOKE_*` variables are set (the JS names), skipped otherwise.

CI (GitHub Actions): ruff, pyright, pytest on Python 3.11 and 3.15, plus the two adapter jobs. Runs on pushes to `main` and on pull requests.

## 9. Release

A tag `v<version>` publishes to PyPI through **trusted publishing** — GitHub's OIDC identity, no stored token, so there is nothing to expire. This needs the repository owner to register `quilletcms/quillet-py` as a pending publisher for the project `quilletcms` on pypi.org once, before the first release. Publishing is never done without being asked.

The README covers install, configuration, each read method, assets and the two proxies, variables, Markdown, and errors.

## 10. Decisions made by the author, for the reader to check

1. Approach A: one sans-IO core, separate `Quillet` and `AsyncQuillet`.
2. PyPI and import name `quilletcms`, because `quillet` is taken.
3. Envelopes are dataclasses with a `meta` attribute; `content` stays plain JSON; assets keep the wire's `originUrl`.
4. No Python type generation, webhook receiver, shared cache backend or docs-site pages in this release.
5. Markdown and sanitiser libraries are required dependencies, not an optional extra.
6. Python 3.11 floor; Django 5.2+.
7. `uv`, `hatchling`, `ruff`, `pyright`, `pytest`.
8. First version `1.0.0`; PyPI trusted publishing.
9. Django extras: a settings-based client and three template filters. FastAPI gets the asset route only.
10. The Django asset view is async by default (right for ASGI); a WSGI site passes the sync client. The async settings client is kept per event loop.
11. `tree` sorts paths by code point rather than matching `localeCompare`.
12. Markdown heading parity is proved by a Python-only fixture generated from the JS renderer, with no changes to the other two repositories.

## 11. Left to the builder

- Internal module boundaries inside `_core`, and how the sync and async request loops share code.
- The exact sanitiser allow-list, provided it follows GitHub's schema and the tests in §8 pass.
- Which `markdown-it-py` plugins and options produce the feature list in §7.
- The precise top-level fields of `Lake` and `SearchResult.meta`, read from `openapi.json`.
- Dependency version floors, verified against PyPI when the project file is written.
