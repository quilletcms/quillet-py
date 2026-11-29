# Quillet Python SDK Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A PyPI package, `quilletcms`, that reads a Quillet CMS's delivery API from sync and async Python and renders its content in Django and FastAPI sites.

**Architecture:** A sans-IO core (`quilletcms._core`) holds every rule that does not touch the network; `Quillet` (over `httpx.Client`) and `AsyncQuillet` (over `httpx.AsyncClient`) add only the request loop and `walk`. Markdown, the asset proxy and the two framework adapters sit beside the clients and never import each other's framework.

**Tech Stack:** Python ≥3.11 (developed on 3.15), httpx, markdown-it-py + mdit-py-plugins + linkify-it-py, nh3, hatchling, uv, ruff, pyright (strict), pytest + anyio.

**Spec:** `docs/superpowers/specs/2026-11-29-quillet-py-sdk-design.md`. Read it first.

**Reference implementation:** `../quillet-js` (read-only). Each task names the JS file it ports. Where this plan and the spec are silent, the JS behaviour is the answer; port its tests' cases as well as its code. Translate names to snake_case; keep wire keys and `.quilletrc` keys camelCase.

## Global Constraints

- Distribution name and import name: `quilletcms`. Never `quillet`.
- `requires-python = ">=3.11"`. Runtime dependencies: `httpx`, `markdown-it-py`, `mdit-py-plugins`, `linkify-it-py`, `nh3` only. Floors are the current minor of each, read from PyPI (`pip index versions <pkg>`) when `pyproject.toml` is written — never recalled.
- `quilletcms`, `quilletcms._core`, `quilletcms.client`, `quilletcms.aclient`, `quilletcms.markdown` and `quilletcms.proxy` must import with neither Django nor Starlette installed.
- The key secret never appears in a `repr`, an exception message, `details`, or a log line.
- No test touches the network: every HTTP test uses `httpx.MockTransport`.
- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` and `uv run pytest` all pass at the end of every task.
- Commits: conventional prefix (`feat:`, `test:`, `docs:`, `chore:`, `ci:`), a plain sentence, **no AI attribution or co-author trailer**.
- Never name any private consumer or downstream project in code, docs, commits or tests.
- Work on branch `feat/sdk`. Push nothing and publish nothing.
- Defaults (spec §4): `refs` 3, `cache_ttl` 0, assets `mode="proxy"`, `path="/media"`, `proxy_public=False`, `max_age=300`, `retry_attempts` 2. Cache bound 1000. Walk depth 10, walk concurrency 4. Retry delay 250 ms doubling, cap 5 s.

## Review Focus

1. A variable that is a whole-number float (`1.0`) or `None`: renders `1` as JavaScript does; `None` is a missing variable, not the text `None`. (Task 5)
2. A 200 or an error answer that is not JSON (an HTML page from a proxy in front of the CMS): a `QuilletError`, never a `JSONDecodeError`. (Task 6)
3. An `httpx` timeout or any other `httpx.TransportError`: a `NetworkError` naming only the origin. (Task 6)
4. One sync client read from many threads at once: no lost updates or exceptions from the cache. (Task 6)
5. A `walk` abandoned after its first entry: no leaked threads, tasks or unretrieved-exception warnings. (Tasks 6 and 7)

## File Structure

```
pyproject.toml  uv.lock  README.md  LICENSE  .python-version  .gitignore
.github/workflows/ci.yml  publish.yml
openapi.json                         copied from quillet-cms via scripts/api_sync.py
scripts/api_sync.py                  copies openapi.json
scripts/heading_fixture.mjs          regenerates tests/fixtures/heading-markdown.json from quillet-js
src/quilletcms/
  __init__.py                        public names, __version__
  py.typed
  _core/errors.py                    QuilletError family, error_from_response, redact
  _core/keys.py                      grammar and assert_* functions
  _core/urls.py                      delivery_url, basic_auth, retry_delay
  _core/cache.py                     ResponseCache, CacheStore protocol
  _core/config.py                    Config, AssetsConfig, load_config
  _core/models.py                    envelope dataclasses and from_wire constructors
  _core/body.py                      is_asset, is_ref, walk_body
  _core/assets.py                    to_asset, convert_assets, asset_url, signed_url, srcset
  _core/interpolate.py               interpolate, interpolate_value, apply_vars
  _core/tree.py                      build_tree, boundary_folders
  _core/engine.py                    Engine: URLs, cache decisions, response handling, shaping
  client.py                          Quillet
  aclient.py                         AsyncQuillet
  markdown.py                        render_markdown, heading_slug, heading_slugs
  proxy.py                           plan_request, plan_response
  fastapi.py                         asset_route
  django/__init__.py                 asset_view, get_client, get_async_client
  django/templatetags/quillet.py     quillet_markdown, quillet_srcset, quillet_url
tests/
  conftest.py  helpers.py            fake transport, config factory, fixture loader
  fixtures/                          document.json listing.json lake.json heading-slugs.json
                                     heading-markdown.cases.json heading-markdown.json
  core/  test_client.py  test_walk.py  test_markdown.py  test_proxy.py
  test_fastapi.py  django/  test_exports.py  test_smoke.py
```

---

### Task 1: Project scaffold and errors

**Ports:** `quillet-js/src/core/errors.ts`, `test/core/errors.test.ts`.

**Files:**
- Create: `pyproject.toml`, `.python-version` (`3.15`), `.gitignore`, `LICENSE` (copy `../quillet-js/LICENSE`), `README.md` (title and one line; Task 11 fills it), `.github/workflows/ci.yml`, `openapi.json` (copy `../quillet-js/openapi.json`), `scripts/api_sync.py`, `src/quilletcms/__init__.py`, `src/quilletcms/py.typed`, `src/quilletcms/_core/__init__.py`, `src/quilletcms/_core/errors.py`
- Copy byte-identical from `../quillet-js/test/fixtures/` to `tests/fixtures/`: `document.json`, `listing.json`, `lake.json`, `heading-slugs.json`
- Test: `tests/core/test_errors.py`, `tests/helpers.py`, `tests/conftest.py`

**Interfaces — produces:**

```python
# quilletcms._core.errors
class QuilletError(Exception):
    status: int; code: str; details: dict[str, Any]
    def __init__(self, message: str, *, status: int, code: str, details: dict[str, Any] | None = None) -> None
class NotFoundError(QuilletError)
class UnauthorizedError(QuilletError)
class RateLimitedError(QuilletError):     retry_after: float
class NetworkError(QuilletError)          # status 0, code "network"; __init__(message)
class ConfigError(QuilletError)           # status 0, code "config"; __init__(message, details=None)
class MissingVariableError(QuilletError)  # status 0, code "missing_variable"; .variable, .key, .path
def redact(text: str, secret: str | None) -> str
def error_from_response(status: int, headers: Mapping[str, str], body: bytes, secret: str | None = None) -> QuilletError

# tests/helpers.py
def fixture(name: str) -> Any                       # parsed tests/fixtures/<name>
def json_response(body: Any, status: int = 200, headers: dict[str, str] | None = None) -> httpx.Response
class Recorder:                                     # httpx.MockTransport handler
    calls: list[httpx.Request]
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None
    def __call__(self, request: httpx.Request) -> httpx.Response
```

- [ ] **Step 1:** `brew install uv` if `uv --version` fails. `git checkout -b feat/sdk`.
- [ ] **Step 2:** Write `pyproject.toml`: hatchling backend; `name = "quilletcms"`, `version = "0.1.0"`, MIT, `requires-python = ">=3.11"`; the five runtime dependencies with floors read from PyPI now; `[dependency-groups] dev` = ruff, pyright, pytest, anyio, django, starlette, fastapi; `[tool.hatch.build.targets.wheel] packages = ["src/quilletcms"]`; ruff line length 100 with rule sets `E,F,I,UP,B,SIM`; pyright `strict`, `include = ["src"]`; pytest `testpaths = ["tests"]`. `__version__ = "0.1.0"` in `__init__.py`.
- [ ] **Step 3:** `uv sync`; expected: a `.venv` and `uv.lock`.
- [ ] **Step 4:** Write `tests/core/test_errors.py` porting every case of `errors.test.ts`, including:

```python
def test_envelope_supplies_code_message_and_details():
    err = error_from_response(404, {}, b'{"error":"not_found","message":"No such document","key":"a/b"}')
    assert isinstance(err, NotFoundError)
    assert (err.status, err.code, str(err), err.details) == (404, "not_found", "No such document", {"key": "a/b"})

def test_secret_is_redacted_from_message_and_details():
    err = error_from_response(400, {}, b'{"error":"bad","message":"key s3cr3t refused","hint":["s3cr3t"]}', "s3cr3t")
    assert "s3cr3t" not in str(err) and err.details == {"hint": ["[redacted]"]}

def test_non_json_body_keeps_the_fallback():
    err = error_from_response(502, {}, b"<html>Bad gateway</html>")
    assert (type(err), err.code, str(err)) == (QuilletError, "http_502", "Quillet answered 502")

def test_429_carries_retry_after():
    assert error_from_response(429, {"retry-after": "7"}, b"").retry_after == 7
```

Also 401 and 403 → `UnauthorizedError`; `MissingVariableError("x", key="a", path="b")` message `Variable {{ x }} is not set (a at b)`.
- [ ] **Step 5:** Run `uv run pytest tests/core/test_errors.py`; expected: import error.
- [ ] **Step 6:** Implement `_core/errors.py` and `tests/helpers.py`.
- [ ] **Step 7:** `scripts/api_sync.py <path to quillet-cms/openapi.json>` copies the file to `./openapi.json` and prints one line; exits 1 with a usage line when no argument.
- [ ] **Step 8:** `ci.yml`: on push to `main` and on pull requests; matrix Python `3.11`, `3.15`; steps `astral-sh/setup-uv`, `uv sync`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`.
- [ ] **Step 9:** Run the four checks; expected: all pass.
- [ ] **Step 10:** Commit `chore: the project, its checks, and the error classes`.

---

### Task 2: Keys, URLs, retry timing, cache

**Ports:** `keys.ts`, `transport.ts` (`deliveryUrl`, `retryDelay`), `auth.ts`, `cache.ts` and their tests.

**Files:** Create `src/quilletcms/_core/keys.py`, `urls.py`, `cache.py`. Test `tests/core/test_keys.py`, `test_urls.py`, `test_cache.py`.

**Interfaces — produces:**

```python
# keys
KEY_PATTERN: re.Pattern[str]; PREFIX_PATTERN: re.Pattern[str]; LAKE_NAME_PATTERN: re.Pattern[str]
def assert_key(key: str) -> None          # QuilletError(status=0, code="invalid_key")
def assert_prefix(prefix: str) -> None    # code "invalid_prefix"
def assert_lake_name(name: str) -> None   # code "invalid_lake_name"

# urls
Query = Mapping[str, str | int | bool | None]
def delivery_url(api_url: str, project: str, env: str, path: str, query: Query | None = None) -> str
def basic_auth(key_id: str, secret: str) -> str                    # "Basic <base64>"
def retry_delay(retry_after: str | None, attempt: int) -> float    # seconds

# cache
@dataclass
class CacheEntry: body: Any; etag: str | None; stored_at: float
class CacheStore(Protocol):
    def get(self, url: str) -> CacheEntry | None
    def set(self, url: str, body: Any, etag: str | None) -> CacheEntry
    def is_fresh(self, entry: CacheEntry, ttl: float) -> bool
    def delete_where(self, predicate: Callable[[str], bool]) -> None
    def clear(self) -> None
class ResponseCache:  # implements CacheStore; __init__(max_entries=1000, now=time.monotonic); __len__
```

- [ ] **Step 1:** Write the three test files, porting the JS cases. Pin:

```python
def test_url_skips_none_and_empty_and_encodes():
    assert delivery_url("https://cms.example.com/", "site", "prod", "/list",
        {"prefix": "docs/", "locale": None, "at": "", "depth": 2}) \
        == "https://cms.example.com/d/v1/site/prod/list?prefix=docs%2F&depth=2"

def test_booleans_are_written_lower_case():
    assert delivery_url("https://c", "p", "e", "/x", {"a": True}).endswith("?a=true")

@pytest.mark.parametrize("header,attempt,seconds", [(None, 0, 0.25), (None, 1, 0.5), (None, 9, 5.0), ("2", 0, 2.0), ("60", 0, 5.0), ("soon", 2, 1.0), ("0", 0, 0.25)])
def test_retry_delay(header, attempt, seconds): assert retry_delay(header, attempt) == seconds
```

Keys: `docs/guides/intro`, `a.b_c-d`, `_singletons/footer` are keys; `Docs`, `a//b`, `/a`, `a/`, `_schemas/x`, `_index` are not. Prefixes: `""`, `docs/`, `a/b/`, `_singletons/` yes; `docs`, `_schemas/` no. Lake names: `checkout.v2`, `a_b` yes; `a/b`, `A`, `_a`, `.a` no. Cache: LRU order refreshed by `get`, eviction past the bound, `is_fresh` false at ttl 0, `delete_where`, `clear`.
- [ ] **Step 2:** Run; expected: import errors.
- [ ] **Step 3:** Implement. URL query encoding must match what JS `URLSearchParams` writes for the characters keys and prefixes can hold (`/` → `%2F`, `,` → `%2C`, space → `+`). `ResponseCache` holds a `threading.Lock` around every method.
- [ ] **Step 4:** Run the checks; expected: pass.
- [ ] **Step 5:** Commit `feat: key grammar, delivery URLs, retry timing and the response store`.

---

### Task 3: Configuration

**Ports:** `quillet-js/src/node/config.ts`, `test/node/config.test.ts` (JSON file cases only; no module configs). Spec §4.

**Files:** Create `src/quilletcms/_core/config.py`. Test `tests/core/test_config.py`.

**Interfaces — produces:**

```python
@dataclass(frozen=True)
class AssetsConfig: mode: Literal["proxy", "signed"] = "proxy"; path: str = "/media"; proxy_public: bool = False; max_age: int = 300
@dataclass(frozen=True)
class Config:
    api_url: str; project: str; env: str; key_id: str
    key_secret: str = field(repr=False)
    locale: str | None = None; refs: int = 3; cache_ttl: float = 0
    assets: AssetsConfig = AssetsConfig(); retry_attempts: int = 2
    def public_dict(self) -> dict[str, Any]     # everything but key_secret
CONFIG_FILES = (".quilletrc", ".quilletrc.json")
def find_config_file(cwd: Path, environ: Mapping[str, str]) -> Path | None
def load_config(*, api_url=None, project=None, env=None, locale=None, refs=None, key_id=None, key_secret=None,
                cache_ttl=None, assets: Mapping[str, Any] | AssetsConfig | None = None, retry_attempts=None,
                cwd: Path | None = None, environ: Mapping[str, str] | None = None) -> Config
```

The file's keys are camelCase (`apiUrl`, `cache.ttl`, `assets.proxyPublic`, `assets.maxAge`, `retry.attempts`); the `assets` keyword takes snake_case keys. Error sentences are the JS ones with the Python names of the call (`check QUILLET_API_URL or the Quillet() call`).

- [ ] **Step 1:** Write tests porting the JS cases, each with `tmp_path` as `cwd` and an explicit `environ`:
  - code over env over file over defaults, per field
  - the file found by walking up; `.quilletrc` wins over `.quilletrc.json`; `QUILLET_CONFIG` used, and a missing one is a `ConfigError` naming the path
  - `${VAR}` substituted; unset is an error; `${QUILLET_KEY_SECRET}`, `${QUILLET_KEY_ID}`, `${QUILLET_MANAGEMENT_KEY}` refused
  - a `key` in the file refused; unknown keys refused; `sync` accepted and its `${VAR}`s never resolved
  - invalid JSON and a non-object file are `ConfigError`s
  - every missing field and every invalid value reported in one error, `details["problems"]` a list
  - an invalid `api_url` is never echoed in the message
  - `"s3cr3t" not in repr(config)` and `"key_secret" not in config.public_dict()`
- [ ] **Step 2:** Run; expected: import error.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the checks; expected: pass.
- [ ] **Step 5:** Commit `feat: configuration from code, the environment and .quilletrc`.

---

### Task 4: Models, body helpers, assets

**Ports:** `types.ts`, `body.ts`, `assets.ts` and their tests. Spec §5.1, §6.

**Files:** Create `src/quilletcms/_core/models.py`, `body.py`, `assets.py`. Test `tests/core/test_models.py`, `test_body.py`, `test_assets.py`.

**Interfaces — produces:**

```python
# models — all @dataclass(frozen=True, slots=True); each has @classmethod from_wire(cls, raw: Mapping[str, Any]) -> Self
Json = Any
class Meta:        resolved_locale: str; fallback_locale: str | None; fallbacks: list[str]; version: int; published_at: str | None
                   content_hash: str; refs: list[dict[str, Any]]; assets: list[dict[str, Any]]
                   refs_truncated: bool = False; preview: bool = False; assets_truncated: bool = False
class Document:    key: str; locale: str; type: str; content: Json; meta: Meta
class ListingItem: key; locale; type; title; order; tags; schema; version; published_at; content_hash
class FolderMeta:  title: str | None; description: str | None; order: float | None
class Folder(FolderMeta fields + path: str)
class Listing:     prefix: str; locale: str; folder: FolderMeta | None; folders: list[Folder]; items: list[ListingItem]
class FolderNode:  path; title; description; order; items: list[ListingItem]; children: list[FolderNode]   # not frozen
class SearchHit:   key; title; heading: str | None; anchor: str | None; snippet: str; score: float; locale: str; fallback_locale: str | None = None
class SearchMeta:  q: str; locale: str; limit: int; offset: int
class SearchResult: hits: list[SearchHit]; total: int; meta: SearchMeta
class LakeFieldMeta: key: str; locale: str | None = None; version: int | None = None; fallbacks: list[str] | None = None; missing: bool = False
class LakeMeta:    fields: dict[str, LakeFieldMeta]; plus the other properties of ResolvedLakeMeta in openapi.json
class Lake:        name: str; locale: str; fields: dict[str, Json]; meta: LakeMeta
class WalkEntry:   item: ListingItem; document: Document

# body
ASSET_ID_PATTERN: re.Pattern[str]          # ^[a-z2-7]{26}$
def is_asset(value: object) -> bool
def is_ref(value: object) -> bool
def walk_body(content: Json, visitor: Callable[[Json, str], None]) -> None

# assets
def to_asset(inlined: Mapping[str, Any], assets: AssetsConfig) -> dict[str, Any]   # adds "originUrl", rewrites "url"
def convert_assets(content: Json, assets: AssetsConfig) -> Json                    # new value; idempotent
def proxy_path(assets: AssetsConfig, asset_id: str) -> str
def append_query(url: str, params: Mapping[str, str | int | None]) -> str
def asset_url(asset: Mapping[str, Any], w: int | None = None, f: str | None = None) -> str | None
def signed_url(asset: Mapping[str, Any]) -> str | None
def srcset(asset: Mapping[str, Any], widths: Sequence[int] | None = None, format: str | None = None) -> str
```

`from_wire` maps camelCase and `_meta` to the attributes, ignores unknown wire keys, and fills an absent optional key with the default.

- [ ] **Step 1:** Write tests. Models: `Document.from_wire(fixture("document.json"))`, `Listing.from_wire(fixture("listing.json"))`, `Lake.from_wire(fixture("lake.json"))` round-trip every fixture value; an unknown wire key is ignored. Drift guard:

```python
@pytest.mark.parametrize("model,schema", [(Meta, "ResolvedMeta"), (ListingItem, "DeliveryItem"), (Folder, "DeliveryFolder"),
    (FolderMeta, "DeliveryFolderMeta"), (SearchHit, "SearchHit"), (LakeMeta, "ResolvedLakeMeta")])
def test_model_fields_match_openapi(model, schema):
    wire = set(openapi["components"]["schemas"][schema]["properties"])
    assert {to_camel(f.name) for f in dataclasses.fields(model)} == wire
```

(`Document`, `Listing`, `SearchResult`, `Lake` checked the same way with `meta` ↔ `_meta`.) Body and assets: port `body.test.ts` and `assets.test.ts`, including the six mode × visibility cells of `to_asset` (a null `url` stays null in every cell), `srcset` with an existing query, with a subset of widths, and on an asset with no widths.
- [ ] **Step 2:** Run; expected: import errors.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the checks; expected: pass.
- [ ] **Step 5:** Commit `feat: the answer models, body helpers and asset URLs`.

---

### Task 5: Interpolation

**Ports:** `interpolate.ts`, `test/core/interpolate.test.ts`. Spec §7.

**Files:** Create `src/quilletcms/_core/interpolate.py`. Test `tests/core/test_interpolate.py`.

**Interfaces — produces:**

```python
Missing = Literal["keep", "empty", "throw"]
Vars = Mapping[str, "str | int | float | bool | Vars"]
def interpolate(text: str, vars: Vars, missing: Missing = "keep", *, key: str | None = None, path: str | None = None) -> str
def interpolate_value(value: Json, vars: Vars, missing: Missing = "keep", *, key: str | None = None, path: str = "") -> Json
def apply_vars(document: Document, vars: Vars, missing: Missing = "keep") -> Document   # new Document, meta untouched
```

- [ ] **Step 1:** Write tests porting the JS cases, plus:

```python
@pytest.mark.parametrize("value,text", [(True, "true"), (False, "false"), (3, "3"), (1.0, "1"), (1.5, "1.5"), ("x", "x")])
def test_values_are_written_as_javascript_writes_them(value, text):
    assert interpolate("{{ v }}", {"v": value}) == text

def test_none_is_a_missing_variable():
    assert interpolate("a {{ v }}", {"v": None}) == "a {{ v }}"
    assert interpolate("a {{ v }}", {"v": None}, "empty") == "a "

def test_missing_throw_names_key_and_path():
    with pytest.raises(MissingVariableError) as e:
        interpolate_value({"blocks": [{"title": "{{ nope }}"}]}, {}, "throw", key="landing/hero")
    assert (e.value.variable, e.value.key, e.value.path) == ("nope", "landing/hero", "blocks.0.title")
```

Also: `\{{` → `{{`; `{{ a.b }}` through nested mappings; a mapping as the final value is missing; an asset's fields are never interpolated; `apply_vars` over `md`, `text` and `json` documents.
- [ ] **Step 2:** Run; expected: import error.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the checks; expected: pass.
- [ ] **Step 5:** Commit `feat: {{ variables }} in strings, bodies and documents`.

---

### Task 6: The engine and the sync client

**Ports:** `client.ts`, `transport.ts` (`requestWithRetry`), `test/core/client.test.ts`, `client-vars.test.ts`, `client-lake.test.ts`. Spec §5.

**Files:** Create `src/quilletcms/_core/tree.py`, `_core/engine.py`, `client.py`. Test `tests/core/test_tree.py`, `tests/test_client.py`, `tests/test_walk.py`, `tests/conftest.py` (client fixture).

**Interfaces — consumes:** everything from Tasks 1–5.

**Interfaces — produces:**

```python
# _core/tree.py
WALK_DEPTH = 10
def boundary_folders(listing: Listing, prefix: str) -> list[str]   # folder paths exactly WALK_DEPTH below prefix
def build_tree(listings: Sequence[Listing]) -> FolderNode          # first listing is the root's

# _core/engine.py — no I/O
At = datetime | str | None
class Engine:
    config: Config
    def __init__(self, config: Config, cache: CacheStore | None) -> None
    # URLs; each validates its key/prefix/name first. cacheable is False when at or preview is given.
    def get_request(self, key: str, *, locale=None, at: At = None, preview=None, refs=None) -> tuple[str, bool]
    def list_request(self, prefix: str = "", *, locale=None, at: At = None, preview=None, depth=None, tags=None) -> tuple[str, bool]
    def search_request(self, q: str, *, locale=None, prefix=None, tags=None, limit=None, offset=None) -> tuple[str, bool]
    def lake_request(self, name: str, *, locale=None) -> tuple[str, bool]
    # the read cycle
    def begin(self, url: str, cacheable: bool) -> tuple[Json | None, dict[str, str]]   # (copy of a fresh stored body, or None; headers to send)
    def retry_after(self, status: int, headers: Mapping[str, str], attempt: int) -> float | None  # seconds to wait, None = do not retry
    def finish(self, url: str, cacheable: bool, status: int, headers: Mapping[str, str], body: bytes) -> Json  # stores, answers a copy, or raises
    def network_error(self, url: str, cause: BaseException) -> NetworkError
    # shaping
    def document(self, raw: Json, vars: Vars | None, missing: Missing) -> Document
    def lake(self, raw: Json, name: str, vars: Vars | None, missing: Missing) -> Lake
    def invalidate(self, key: str | None = None) -> None
    def resolve_markdown_url(self, ref: Mapping[str, str]) -> str

# client.py
class Quillet:
    config: Config
    assets: AssetHelpers          # .url, .signed_url, .srcset, .resolve_markdown_url
    def __init__(self, *, http_client: httpx.Client | None = None, cache: CacheStore | None | Default = DEFAULT, **settings) -> None  # settings = load_config's keywords
    @classmethod
    def from_config(cls, config: Config, *, http_client=None, cache=DEFAULT) -> Quillet
    def get(self, key, *, locale=None, at=None, preview=None, refs=None, vars=None, missing="keep") -> Document
    def list(self, prefix="", *, locale=None, at=None, preview=None, depth=None, tags=None) -> Listing
    def search(self, q, *, locale=None, prefix=None, tags=None, limit=None, offset=None) -> SearchResult
    def lake(self, name, *, locale=None, vars=None, missing="keep") -> Lake
    def walk(self, prefix="", *, locale=None, at=None, preview=None, depth=None, tags=None, refs=None, concurrency=4, vars=None, missing="keep") -> Iterator[WalkEntry]
    def tree(self, prefix="", *, locale=None, at=None, preview=None, depth=None, tags=None) -> FolderNode
    def invalidate(self, key: str | None = None) -> None
    def stream(self, method: str, url: str, headers: Mapping[str, str]) -> ContextManager[httpx.Response]  # for the proxy: no retries, no redirects, auth not added
    def close(self) -> None; __enter__/__exit__
```

`cache=None` turns the store off; the default is a new `ResponseCache`. A client that created its own `httpx.Client` closes it; one handed in is left open. Requests send `Authorization` (basic) and `Accept: application/json`, follow no redirects. `at` as a naive `datetime` raises `ValueError("at must be timezone-aware")`; an aware one is sent as UTC ISO-8601 with a `Z`. `render_markdown` is added to the client in Task 8.

Sync `walk`: a `ThreadPoolExecutor(max_workers=max(1, concurrency))` created per walk; submit in listing order, at most `concurrency` outstanding, yield in listing order; on generator close or error, cancel what has not started and shut the pool down.

- [ ] **Step 1:** `tests/core/test_tree.py`: port the `tree` cases of `client.test.ts` against `build_tree` — nesting, a root with no trailing slash (`docs/` → `docs`, `""` → `""`), children by `order` then path (code point), a boundary listing keeping its folder's title, `boundary_folders` returning only folders exactly ten below.
- [ ] **Step 2:** `tests/conftest.py`: a `make_client(handler, **settings)` fixture building `Quillet.from_config(config, http_client=httpx.Client(transport=httpx.MockTransport(recorder)))` with `api_url="https://cms.example.com"`, `project="site"`, `env="prod"`, `key_id="app_1"`, `key_secret="s3cr3t"`, and no real sleeping (inject `sleep` — a constructor keyword `_sleep` — so retry tests record delays instead of waiting).
- [ ] **Step 3:** `tests/test_client.py`: port the three JS client test files. Every test takes the `make_client` fixture and is written so Task 7 can run it against the async client unchanged (call through a small `run(client.get, ...)` helper that awaits when the result is awaitable). Cases, at minimum:
  - the URL and headers of each method and each option; `locale` and `refs` default from config; `tags` joined with commas
  - grammar errors raised with zero requests made
  - `If-None-Match` sent on the second read; a 304 answers the stored body
  - `cache_ttl=60` answers without a request; `at` and `preview` reads are never stored
  - `invalidate("a/b")` drops that document's entries and every lake; `invalidate()` drops everything
  - a returned document mutated by the caller does not change the next read
  - 429 then 200 retried once, waiting the `Retry-After`; 503 three times with `retry_attempts=2` raises; a 404 is not retried
  - each error class by status, with `s3cr3t` absent from `str(err)` and `err.details`
  - assets in `content` and in lake `fields` converted; `vars` applied after the store (a second read with other vars sees its own values); a missing lake variable reports key `_lakes/<name>`
  - **Review Focus 2:** `httpx.Response(200, content=b"<html>")` raises `QuilletError` with `code == "invalid_response"`; `httpx.Response(502, content=b"<html>")` raises `QuilletError` with `code == "http_502"`
  - **Review Focus 3:** a handler raising `httpx.ReadTimeout` and one raising `httpx.ConnectError` both raise `NetworkError` whose message is `Could not reach https://cms.example.com`
  - a naive `datetime` for `at` raises `ValueError`; an aware one in `+02:00` is sent as its UTC instant
  - **Review Focus 4** (sync only): 16 threads each doing 50 `get`s over 5 keys with a 304-answering handler finish without an exception and `len(cache) == 5`
- [ ] **Step 4:** `tests/test_walk.py`: order equals listing order when later documents answer first; never more than `concurrency` requests in flight (handler tracks the high-water mark); an error surfaces at its own entry after earlier entries were yielded; an unbounded walk follows a folder ten levels down with a second listing and a `depth=2` walk does not; `vars` applied to every document. **Review Focus 5:** taking one entry then closing the generator leaves no live worker threads (`threading.active_count()` back to its starting value) and emits no warnings (`pytest.warns(None)`-style check with `warnings.catch_warnings(record=True)`).
- [ ] **Step 5:** Run; expected: import errors.
- [ ] **Step 6:** Implement `tree.py`, `engine.py`, `client.py`.
- [ ] **Step 7:** Run the checks; expected: pass.
- [ ] **Step 8:** Export from `quilletcms/__init__.py`: `Quillet`, the error classes, the models, `Config`, `AssetsConfig`, `load_config`, `ResponseCache`, `CacheStore`, the asset and body helpers, `interpolate`, `apply_vars`, `KEY_PATTERN`, `PREFIX_PATTERN`, `LAKE_NAME_PATTERN`, `ASSET_ID_PATTERN`, `WALK_DEPTH`. Commit `feat: the sync client — get, list, search, lake, walk, tree`.

---

### Task 7: The async client

**Files:** Create `src/quilletcms/aclient.py`. Modify `tests/conftest.py`, `tests/test_client.py`, `tests/test_walk.py`, `src/quilletcms/__init__.py`.

**Interfaces — consumes:** `Engine` (Task 6).

**Interfaces — produces:**

```python
class AsyncQuillet:   # the same constructor, from_config, attributes and method names as Quillet
    async def get(...) -> Document; async def list(...) -> Listing; async def search(...) -> SearchResult
    async def lake(...) -> Lake; async def tree(...) -> FolderNode
    def walk(...) -> AsyncIterator[WalkEntry]
    def invalidate(self, key: str | None = None) -> None
    def stream(self, method: str, url: str, headers: Mapping[str, str]) -> AsyncContextManager[httpx.Response]
    async def aclose(self) -> None; __aenter__/__aexit__
```

`http_client` is an `httpx.AsyncClient`. Async `walk`: tasks started in listing order, at most `concurrency` outstanding, yielded in listing order; when the iterator is closed early or a document fails, every outstanding task is cancelled and awaited.

- [ ] **Step 1:** Parametrise the `make_client` fixture over `["sync", "async"]` so every test in `test_client.py` and `test_walk.py` (except the thread test) runs against both; async cases run under `anyio` with the asyncio backend.
- [ ] **Step 2:** Add to `test_walk.py`, async only — **Review Focus 5:** after taking one entry and calling `aclose()` on the iterator, `asyncio.all_tasks()` holds only the test's own task, and no "Task exception was never retrieved" is logged when a later document's request fails.
- [ ] **Step 3:** Run; expected: the async half fails on import.
- [ ] **Step 4:** Implement `aclient.py`. No logic that `Engine` already holds is repeated.
- [ ] **Step 5:** Run the checks; expected: pass, with each shared test reported twice.
- [ ] **Step 6:** Export `AsyncQuillet`. Commit `feat: the async client, held to the sync client's tests`.

---

### Task 8: Markdown

**Ports:** `markdown.ts`, `test/core/markdown.test.ts`. Spec §7.

**Files:** Create `src/quilletcms/markdown.py`, `scripts/heading_fixture.mjs`, `tests/fixtures/heading-markdown.cases.json`, `tests/fixtures/heading-markdown.json`. Modify `client.py`, `aclient.py`, `__init__.py`. Test `tests/test_markdown.py`.

**Interfaces — produces:**

```python
ResolveAssetUrl = Callable[[Mapping[str, str]], str]     # receives {"id": ..., "path": ...}
def heading_slug(text: str) -> str
def heading_slugs(texts: Sequence[str]) -> list[str]
def render_markdown(text: str, *, allow_html: bool = False, heading_ids: bool = False,
                    resolve_asset_url: ResolveAssetUrl | None = None) -> str
# on both clients (a plain method, not a coroutine, on AsyncQuillet too):
def render_markdown(self, text: str, **options) -> str   # resolve_asset_url defaults to self.assets.resolve_markdown_url
```

Decisions the implementer cannot infer:
- Parser: `MarkdownIt("commonmark", {"html": True, "linkify": True})` with `table` and `strikethrough` enabled and the `tasklists` and `footnote` plugins. With `allow_html=False`, `html_block` tokens and `html_inline` children are **deleted from the token stream** before rendering (raw HTML is dropped, not escaped), then the HTML is passed through `nh3.clean` with tags, attributes and URL schemes following GitHub's schema (`hast-util-sanitize`'s `defaultSchema`: read it in `../quillet-js/node_modules/hast-util-sanitize/lib/schema.js`). With `allow_html=True` neither the deletion nor `nh3` runs.
- Heading text for a slug is read from the tokens **before** raw HTML is deleted: for each top-level (`level == 0`) `heading_open` of `h2`/`h3`, concatenate over its inline children — `text` and `code_inline` content, `html_inline` content, a soft or hard break as a newline; `image` and `footnote_ref` contribute nothing; everything nested contributes its own children's text — then collapse whitespace runs to one space and strip.
- Ids are written after sanitising, on the i-th top-level `h2`/`h3` of the output; if the count of such headings in the output differs from the count of slugs, write none.
- Asset references: rewrite `src` of `image` tokens and `href` of `link_open` tokens (reference-style links and images resolve to these same tokens) matching `^(/d/v1/[^/]+/assets/([a-z2-7]{26}))(\?[^\s)]*)?$`.
- `heading_slug`: lower-case, strip, drop every character that is not a Unicode letter (`L*`), number (`N*`), whitespace or `-`, replace each whitespace character with `-`, and answer `section` when the result is empty. Use `unicodedata.category`.

- [ ] **Step 1:** Write `tests/fixtures/heading-markdown.cases.json`: a JSON list of at least 25 Markdown documents covering entities (`## Q&amp;A`), backslash escapes, emphasis and strong, links, autolinks, inline code, hard breaks, setext `h2`, raw inline HTML (`## A <b>x</b> B`), footnote references (`## Heading[^1]` then `## Heading`), image alt, a heading in a blockquote ahead of a real one of the same text, a heading in a list item, `h1` and `h4` beside `h2`/`h3`, repeated headings, non-Latin scripts, punctuation-only headings, trailing `#`s, and a heading holding a table-like pipe.
- [ ] **Step 2:** Write `scripts/heading_fixture.mjs <path to quillet-js>`: imports `<path>/dist/core/index.js`, renders each case with `{ headingIds: true }`, collects the `id` of every `<h2`/`<h3` in output order, and writes `tests/fixtures/heading-markdown.json` as `[{ "markdown": …, "ids": […] }]`. Run it: `node scripts/heading_fixture.mjs ../quillet-js` (run `npm run build` in `../quillet-js` first if `dist/` is stale; change nothing else there). Commit the output.
- [ ] **Step 3:** Write `tests/test_markdown.py`:

```python
def test_slug_pairs_match_the_shared_fixture():
    for pair in fixture("heading-slugs.json")["pairs"]:
        assert heading_slug(pair["text"]) == pair["slug"]

def test_duplicates_match_the_shared_fixture():
    d = fixture("heading-slugs.json")["duplicates"]
    assert heading_slugs(d["texts"]) == d["slugs"]

@pytest.mark.parametrize("case", fixture("heading-markdown.json"))
def test_rendered_ids_match_the_js_renderer(case):
    html = render_markdown(case["markdown"], heading_ids=True)
    assert re.findall(r'<h[23] id="([^"]*)"', html) == case["ids"]

def test_the_shared_fixture_is_byte_identical():
    assert Path("tests/fixtures/heading-slugs.json").read_bytes() == Path("../quillet-js/test/fixtures/heading-slugs.json").read_bytes()
```

(The last test skips when `../quillet-js` is absent.) Also port the JS cases: tables, task lists, strikethrough, autolinks, footnotes render; no ids by default; `<script>alert(1)</script>` and `<b onclick=x>` absent by default and present with `allow_html=True`; `javascript:` links lose their `href`; an image, a link and a reference-style image at `/d/v1/site/assets/<id>?w=640` are each rewritten through the resolver with the query kept; absolute URLs and `/images/x.png` untouched; `render_markdown("")` is `""`; `client.render_markdown` uses the client's resolver and an explicit `resolve_asset_url` wins, for `proxy_public` set and unset.
- [ ] **Step 4:** Run; expected: import error.
- [ ] **Step 5:** Implement.
- [ ] **Step 6:** Run the checks; expected: pass. If a generated case cannot be matched, the Python heading-text rule is wrong — fix the rule, never the fixture.
- [ ] **Step 7:** Commit `feat: Markdown to safe HTML, with the CMS's heading anchors`.

---

### Task 9: The asset proxy and the FastAPI route

**Ports:** `asset-handler.ts`, `test/core/asset-handler.test.ts`. Spec §6.1.

**Files:** Create `src/quilletcms/proxy.py`, `src/quilletcms/fastapi.py`. Test `tests/test_proxy.py`, `tests/test_fastapi.py`.

**Interfaces — consumes:** `Config`, `basic_auth`, `ASSET_ID_PATTERN`, `AsyncQuillet.stream`.

**Interfaces — produces:**

```python
# proxy.py — no I/O
@dataclass(frozen=True)
class Upstream: method: str; url: str; headers: dict[str, str]
@dataclass(frozen=True)
class Answer:   status: int; headers: dict[str, str]; send_body: bool
def plan_request(config: Config, method: str, asset_id: str, query: Mapping[str, str], headers: Mapping[str, str]) -> Upstream | Answer
def plan_response(config: Config, method: str, asset_id: str, status: int, headers: Mapping[str, str]) -> Answer
BAD_GATEWAY: Answer    # 502, cache-control: no-store, no body — for a transport failure

# fastapi.py
def asset_route(client: AsyncQuillet) -> Callable[[starlette.requests.Request], Awaitable[starlette.responses.Response]]
```

The adapter takes the asset id from the route's `asset_id` path parameter (not from the mount path, unlike JS). `plan_request` answers 405 with `Allow: GET, HEAD` for other methods and 404 for a malformed id; otherwise the upstream is `{api_url}/d/v1/{project}/assets/{id}` with `w`/`f` passed through, `Authorization`, and `Range`, `If-None-Match`, `If-Range` forwarded. `plan_response` applies the JS status table, header allow-list, `Content-Length` dropped on 304, and the `Cache-Control` rule; an unexpected status is logged once per status per process with `logging.getLogger("quilletcms").warning("quillet asset proxy: upstream answered %s for %s", status, asset_id)`. `send_body` is false for `HEAD` and 304. Every bare answer carries `cache-control: no-store`.

`asset_route` raises `TypeError` at call time when given a `Quillet`. The upstream response is closed when the body finishes or the reader disconnects.

- [ ] **Step 1:** Write `tests/test_proxy.py` porting the JS handler cases against the two functions: method and id refusals make no upstream; query and header forwarding; each status in {200, 206, 304, 416} passes with only allow-listed headers; 401/403/404 → 404; 500 → 502 logged once across two calls (`caplog`); `cache-control: public, max-age=31536000` kept, anything else `private, max-age=300`; `HEAD` has no body.
- [ ] **Step 2:** Write `tests/test_fastapi.py` with `starlette.testclient.TestClient` over a Starlette app and over a FastAPI app (`app.add_api_route("/media/{asset_id}", asset_route(aq), methods=["GET", "HEAD"])`), the `AsyncQuillet` built on a `MockTransport`: a `Range` request answers 206 with the bytes and `Content-Range`; a private file's upstream 403 answers 404; a transport error answers 502; streaming — the upstream body is an async generator that yields three chunks and records how many were pulled, and the test reads the response with `client.stream(...)` and asserts chunks arrive before the generator is exhausted; `asset_route(Quillet(...))` raises `TypeError`.
- [ ] **Step 3:** Run; expected: import errors.
- [ ] **Step 4:** Implement.
- [ ] **Step 5:** Run the checks; expected: pass. Confirm `python -c "import quilletcms, quilletcms.proxy"` works in an environment without Starlette or Django (`uv run --no-dev --isolated python -c …`).
- [ ] **Step 6:** Commit `feat: the private-file proxy, and its FastAPI and Starlette route`.

---

### Task 10: The Django adapter

Spec §6.1 (Django).

**Files:** Create `src/quilletcms/django/__init__.py`, `src/quilletcms/django/templatetags/__init__.py`, `src/quilletcms/django/templatetags/quillet.py`. Test `tests/django/settings.py`, `tests/django/urls.py`, `tests/django/test_views.py`, `tests/django/test_clients.py`, `tests/django/test_tags.py`, `tests/django/conftest.py`.

**Interfaces — consumes:** `proxy.plan_request`, `plan_response`, `BAD_GATEWAY`, `Quillet`, `AsyncQuillet`, `render_markdown`, `srcset`, `asset_url`.

**Interfaces — produces:**

```python
# quilletcms.django   (add "quilletcms.django" to INSTALLED_APPS for the template tags)
def get_client() -> Quillet                  # one per process, built lazily from settings.QUILLET (optional dict of load_config keywords)
def get_async_client() -> AsyncQuillet       # one per running event loop
def asset_view(client: Quillet | AsyncQuillet | None = None) -> Callable[..., HttpResponseBase]
    # None or AsyncQuillet -> async view; Quillet -> sync view. View signature: (request, asset_id: str)
# templatetags/quillet.py   ({% load quillet %})
quillet_markdown(value) -> SafeString        # render_markdown(heading_ids=True) with get_client()'s resolver; None or "" -> ""
quillet_srcset(asset) -> str
quillet_url(asset, width=None) -> str        # "" when the asset has no url
```

No pytest-django: `tests/django/conftest.py` sets `DJANGO_SETTINGS_MODULE=tests.django.settings` and calls `django.setup()`; the settings module declares `SECRET_KEY`, `ROOT_URLCONF`, `INSTALLED_APPS = ["quilletcms.django"]`, a `TEMPLATES` entry with `APP_DIRS`, and `QUILLET` with test values. Tests replace the process clients through a `quilletcms.django._reset(client=None, async_client=None)` test hook. `get_async_client()` stores clients in a `weakref.WeakKeyDictionary` keyed by the running loop.

- [ ] **Step 1:** `test_views.py`:
  - async view through `django.test.AsyncClient` (ASGI): 200 with bytes and forwarded headers, `Range` → 206, upstream 403 → 404, `POST` → 405, malformed id → 404 with no upstream call, transport error → 502
  - streaming over ASGI: `response.streaming` is true, `response.is_async` is true, and no `Warning` is raised while the body is consumed (`warnings.simplefilter("error")`)
  - sync view (`asset_view(Quillet(...))`) through `django.test.Client` (WSGI): the same status cases, `response.streaming` true and `response.is_async` false, no warning
  - a view wrapped in a decorator that returns 403 never reaches upstream
- [ ] **Step 2:** `test_clients.py`: `get_client()` returns the same object twice and reads `settings.QUILLET` over the environment; `get_async_client()` returns the same object twice inside one loop and a different one in a second `asyncio.run`; a missing `QUILLET` setting falls back to file and environment.
- [ ] **Step 3:** `test_tags.py` rendering real templates with `django.template.engines["django"].from_string`: `{{ body|quillet_markdown }}` emits unescaped HTML with heading ids and the client's asset URLs, and drops a `<script>` in the body; `None` renders empty; `{{ asset|quillet_srcset }}` and `{{ asset|quillet_url:640 }}` match `srcset(asset)` and `asset_url(asset, w=640)`; `{{ doc.meta.version }}` and `{{ doc.content.title }}` resolve on a `Document`.
- [ ] **Step 4:** Run; expected: import errors.
- [ ] **Step 5:** Implement.
- [ ] **Step 6:** Run the checks; expected: pass.
- [ ] **Step 7:** Commit `feat: Django — the asset view, clients from settings, template filters`.

---

### Task 11: README, exports, smoke suite, publish workflow

**Ports:** `quillet-js/README.md` (structure and facts), `test/exports.test.ts`, `test/smoke/delivery.smoke.test.ts`.

**Files:** Modify `README.md`, `src/quilletcms/__init__.py`. Create `tests/test_exports.py`, `tests/test_smoke.py`, `.github/workflows/publish.yml`, `CHANGELOG.md`.

- [ ] **Step 1:** `tests/test_exports.py`: `quilletcms.__all__` equals an explicit sorted list written in the test (every public name from Tasks 1–8, plus `__version__`); every name resolves; `importlib.metadata.version("quilletcms") == quilletcms.__version__`; importing `quilletcms` leaves neither `django` nor `starlette` in `sys.modules` (run in a subprocess).
- [ ] **Step 2:** `tests/test_smoke.py`: skipped with one reason line unless `QUILLET_SMOKE_URL`, `QUILLET_SMOKE_PROJECT`, `QUILLET_SMOKE_ENV`, `QUILLET_SMOKE_KEY_ID`, `QUILLET_SMOKE_KEY_SECRET` are all set; then, for both clients: `list("")`, `get` of the first item, a second `get` answered by a 304 (count requests with an `httpx` event hook), and `walk` over the first folder limited to three entries.
- [ ] **Step 3:** Run; fix `__all__` until `test_exports.py` passes.
- [ ] **Step 4:** Write `README.md` with these sections, every code sample run by hand against a `MockTransport` before it is committed: Install (`pip install quilletcms`); Configure (file, environment variables, keyword arguments, precedence, the secret rules); Read (`get`, `list`, `walk`, `tree`, with sync and async forms and what `meta` holds); Search; Data lakes; Preview drafts; Private files (FastAPI route; Django view, including the paragraph that an async view streams under ASGI and a WSGI site passes `get_client()`; that deciding who may read is the site's job); Variables and Markdown (the escaping warning, `allow_html` warning, `heading_ids`, asset references); Django templates (`INSTALLED_APPS`, the three filters); Errors; Differences from the JavaScript SDK (no type generation, no module config files, `tree` sorts by code point, HTML not byte-identical). Facts come from the spec and the JS README; do not describe anything the package does not do.
- [ ] **Step 5:** `CHANGELOG.md` with a `0.1.0` entry listing what ships.
- [ ] **Step 6:** `.github/workflows/publish.yml`: `workflow_dispatch` with a `tag` input; checks out the tag; fails unless the tag equals `v` + the version in `pyproject.toml`; runs the four checks; `uv build`; publishes with `pypa/gh-action-pypi-publish` under `permissions: id-token: write` and `environment: pypi` (trusted publishing, no token). A comment at the top says the PyPI project must have this repository and workflow registered as a trusted publisher first.
- [ ] **Step 7:** `uv build` then `uv run --isolated --no-project --with dist/quilletcms-0.1.0-py3-none-any.whl python -c "import quilletcms; print(quilletcms.__version__)"`; expected: `0.1.0`, and `py.typed` is in the wheel (`unzip -l`).
- [ ] **Step 8:** Run the checks; expected: pass. Commit `docs: the README, the changelog and the publish workflow`.
