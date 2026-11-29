# Quillet Python client — nested data lake paths Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `q.lake("site")` hands back a lake whose `fields` is the nested dictionary of its dotted paths (`copy.fields["errors"]["card-declined"]`), with `meta.fields` keyed by full path, and `vars` and asset conversion proven at every depth.

**Architecture:** The wire change is only that `fields` is a nested object and `_meta.fields` is keyed by full dotted path; a lake of one-segment paths answers as before. `Lake.fields` is already `dict[str, Json]` — the JSON object as sent, groups included — and `LakeMeta.fields` already `dict[str, LakeFieldMeta]` keyed by whatever the wire names (`src/quilletcms/_core/models.py:273-311`). The engine already converts and interpolates at every depth: `Engine.lake` runs `convert_assets` over `fields` (`_core/engine.py:323-327`, walker `_core/assets.py:49-62`) and `Engine.lake_vars` runs `interpolate_value` (`_core/engine.py:329-335`, walker `_core/interpolate.py:107-133`). So the work is proof, docstrings and words; no behaviour changes.

**Tech Stack:** Python ≥3.11 (developed on 3.15, `.python-version`), httpx, uv, ruff, pyright (strict, `src` only), pytest + anyio (every client test runs against `Quillet` and `AsyncQuillet`).

**Spec:** `/Users/iegorkozakov/projects/Quillet/quillet-cms/.claude/worktrees/nested-lakes/docs/superpowers/specs/2026-11-29-quillet-nested-lake-paths-design.md` — this plan implements §9 and the Python line of §12, and consumes the answer of §4.

## Global Constraints

- Work in `/Users/iegorkozakov/projects/Quillet/quillet-py/.claude/worktrees/nested-lakes`, on the branch it is on, `feat/nested-lake-paths`. Never the repository's main checkout. Local commits only: **no push, no pull request, nothing published to PyPI**.
- Commit subjects `feat:` / `test:` / `docs:` / `chore:`; **no `Co-Authored-By`, no session link, no AI attribution of any kind**.
- Never the system Python: every command goes through uv and the project's `.venv` — `uv sync --locked` once, then `uv run …`. `brew install uv` if `uv --version` fails.
- **No version bump.** `pyproject.toml` stays `0.1.0`, which is unreleased (spec §9: this ships with the first release); the changelog entry goes into the existing `## 0.1.0` section.
- Never name a consuming application or company anywhere — code, tests, fixtures, docs, commit messages. Describe consumers generically ("a site", "an application").
- Probe and scratch files only in the session scratchpad; delete only what you created; never glob the system temp directory.
- A flat lake (every path one segment) is answered byte for byte as CMS 1.4.0 answers it (spec §4): `tests/fixtures/lake.json` and every test that reads it stay as they are.
- **Verification per task:** `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest`, all green.

## Review Focus

- A missing variable inside a nested copy must be reported against `_lakes/<name>` at its full path from `fields` (`errors.card-declined`), the same string `meta.fields` is keyed by — Task 1's `missing` test.
- A `None` leaf inside a group (`errors.expired`) must stay `None` through `vars` and asset conversion — Task 1's vars test.
- A `json` copy and a group are both dicts in `fields`; a site tells them apart only by whether the path is a key of `meta.fields` (spec §4) — Task 1 asserts `page.home.hero` is a key and `page.home` and `page` are not.
- A branch handed to a template and mutated there must not change the next read from the store — Task 1's mutation test.
- A segment that is a dict method's name or a Python oddity (`constructor`, `toString`, `items`) is an ordinary key — the fixture's `constructor.toString` path round-trips through `from_wire` and `to_wire`.

---

### Task 1: A nested lake — fixture, proof at depth, docstrings, README and changelog

**Files:**
- Create: `tests/fixtures/lake-nested.json`
- Modify: `tests/core/test_models.py:81-86` (round-trip parameters), after `:134` (new test)
- Modify: `tests/test_client.py` (a `LAKE_NESTED` fixture and handler beside `:32`/`:57-66`; new tests after `:643` and `:692`)
- Modify: `src/quilletcms/_core/models.py:1-6` (module docstring), `:273-311` (`LakeMeta`, `Lake` docstrings)
- Modify: `README.md:186-205` (`## Data lakes`)
- Modify: `CHANGELOG.md` (`## 0.1.0`)

**Interfaces:**
- Unchanged: `Lake(name: str, locale: str, fields: dict[str, Json], meta: LakeMeta)`, `LakeMeta.fields: dict[str, LakeFieldMeta]`, `Quillet.lake(name, *, locale=None, vars=None, missing="keep") -> Lake` and its async twin. `Json` (`= Any`) already types a group, a leaf string, a merged `json` object or `None`; no new type is added.

- [ ] **Step 1: Write the fixture `tests/fixtures/lake-nested.json`** — the same file, byte for byte, as `quillet-js`'s `test/fixtures/lake-nested.json`:

`name: "site"`, `locale: "uk-UA"`, `fields` in this order:
`errors: { "card-declined": "Картку відхилено, {{ user.name }}", "expired": null }`,
`page: { "home": { "hero": { "title": "Hi {{ user.name }}", "image": <the fields.banner.image object of tests/fixtures/lake.json, verbatim> } } }`,
`constructor: { "toString": "Готово" }`,
`done: "Готово"`.
`_meta`: `version: 8`, `publishedAt: "2026-11-29T10:00:00.000Z"`, `contentHash: "h-lake-8"`, `fields` in this order:
`"errors.card-declined" → { key: "errors/card-declined", locale: "uk-UA", version: 3, fallbacks: [] }`,
`"errors.expired" → { key: "errors/expired", missing: true }`,
`"page.home.hero" → { key: "landing/hero", locale: "uk-UA", version: 2, fallbacks: [] }`,
`"constructor.toString" → { key: "misc/to-string", locale: "uk-UA", version: 1, fallbacks: [] }`,
`"done" → { key: "common/done", locale: "uk-UA", version: 2, fallbacks: [] }`;
`assets: [{ "path": "page.home.hero.image", "id": "pub7aaaaaaaaaaaaaaaaaaaaaa" }]`.

- [ ] **Step 2: Write the tests**

`tests/core/test_models.py` — add `(Lake, "lake-nested.json")` to `test_from_wire_round_trips_every_fixture_value`'s parameters, and:
```python
def test_a_nested_lake_keeps_its_tree_and_keys_its_meta_by_full_path():
    lake = Lake.from_wire(fixture("lake-nested.json"))
    assert list(lake.fields) == ["errors", "page", "constructor", "done"]
    assert lake.fields["errors"]["card-declined"] == "Картку відхилено, {{ user.name }}"
    assert lake.fields["errors"]["expired"] is None
    assert lake.fields["constructor"] == {"toString": "Готово"}
    assert list(lake.meta.fields) == [
        "errors.card-declined", "errors.expired", "page.home.hero", "constructor.toString", "done",
    ]
    assert lake.meta.fields["errors.card-declined"] == LakeFieldMeta(
        key="errors/card-declined", locale="uk-UA", version=3, fallbacks=[]
    )
    assert lake.meta.fields["errors.expired"] == LakeFieldMeta(key="errors/expired", missing=True)
    assert "page.home.hero" in lake.meta.fields
    assert "page.home" not in lake.meta.fields and "page" not in lake.meta.fields
    assert lake.meta.assets == [{"path": "page.home.hero.image", "id": "pub7aaaaaaaaaaaaaaaaaaaaaa"}]
```

`tests/test_client.py` — `LAKE_NESTED = fixture("lake-nested.json")` beside `LAKE`, and `def nested(request: httpx.Request) -> httpx.Response: return json_response(LAKE_NESTED, headers=ETAG)`:
```python
async def test_a_nested_lake_converts_an_asset_under_groups(make_client: MakeClient):
    h = make_client(nested, assets={"proxy_public": True})
    lake = await run(h.client.lake, "site")
    image = lake.fields["page"]["home"]["hero"]["image"]
    assert image["url"] == f"/media/{PUBLIC_ID}"
    assert image["originUrl"] == LAKE_NESTED["fields"]["page"]["home"]["hero"]["image"]["url"]
    assert lake.fields["errors"]["expired"] is None
    assert lake.meta.fields["errors.expired"].missing is True


async def test_nested_lake_vars_reach_every_depth_after_the_store(make_client: MakeClient):
    h = make_client(nested, cache_ttl=60, assets={"proxy_public": True})
    a = await run(h.client.lake, "site", vars={"user": {"name": "Iegor"}})
    b = await run(h.client.lake, "site")
    assert len(h.calls) == 1
    assert a.fields["errors"]["card-declined"] == "Картку відхилено, Iegor"
    assert a.fields["page"]["home"]["hero"]["title"] == "Hi Iegor"
    assert a.fields["errors"]["expired"] is None
    assert a.fields["constructor"]["toString"] == "Готово"
    assert a.fields["page"]["home"]["hero"]["image"]["url"] == f"/media/{PUBLIC_ID}"
    assert b.fields["errors"]["card-declined"] == "Картку відхилено, {{ user.name }}"


async def test_a_missing_variable_in_a_nested_lake_names_its_full_path(make_client: MakeClient):
    h = make_client(nested)
    with pytest.raises(MissingVariableError) as err:
        await run(h.client.lake, "site", vars={}, missing="throw")
    assert (err.value.variable, err.value.key, err.value.path) == (
        "user.name", "_lakes/site", "errors.card-declined",
    )
    emptied = await run(h.client.lake, "site", vars={}, missing="empty")
    assert emptied.fields["page"]["home"]["hero"]["title"] == "Hi "


async def test_a_nested_branch_mutated_does_not_change_the_next_read(make_client: MakeClient):
    h = make_client(nested, cache_ttl=600)
    first = await run(h.client.lake, "site")
    first.fields["errors"]["card-declined"] = "mutated"
    first.fields["page"]["home"]["hero"]["title"] = "mutated"
    del first.meta.fields["errors.card-declined"]
    again = await run(h.client.lake, "site")
    assert len(h.calls) == 1
    assert again.fields["errors"]["card-declined"] == LAKE_NESTED["fields"]["errors"]["card-declined"]
    assert again.fields["page"]["home"]["hero"]["title"] == "Hi {{ user.name }}"
    assert again.meta.fields["errors.card-declined"].key == "errors/card-declined"
```

- [ ] **Step 3: Run them**

Run: `uv run pytest tests/core/test_models.py tests/test_client.py -k "nested or round_trips"`
Expected: PASS, for the sync and the async client — the walkers already reach every depth. A failure is the bug spec §9 guards against: fix it in `_core/assets.py`, `_core/interpolate.py` or `_core/engine.py`, never by changing the test.

- [ ] **Step 4: Docstrings** in `src/quilletcms/_core/models.py`: `Lake` — `fields` is the lake's tree as sent: each path split on `.`, a group a `dict` of its own paths, a leaf the copy's content or `None`; a lake of one-segment paths is flat. `LakeMeta` — `fields` is flat, keyed by the full dotted path, and a path present there is a copy, which is how a `json` copy is told from a group; `assets[]["path"]` runs through the groups. The module docstring's "a lake's `fields` is left exactly as the CMS sent it" stays true and gains "nested by its paths".

- [ ] **Step 5: Rewrite `## Data lakes`** in `README.md`, with this example:

```python
copy = q.lake("site", locale="uk-UA", vars={"name": "Ada"})
copy.fields["done"]  # "Готово"
copy.fields["errors"]["card-declined"]  # "Картку відхилено"
copy.meta.fields["errors.card-declined"]  # LakeFieldMeta(key='errors/card-declined', locale='uk-UA', ...)

errors = copy.fields["errors"]  # a branch is a plain dict: hand it to the template that shows it
```

and these paragraphs, keeping the existing one on options, caching and `invalidate`:
1. A lake's field is a path — dotted segments, prefilled from the copy's key (`errors/card-declined` → `errors.card-declined`). `fields` is the nested dictionary those paths make: a group is a dict holding its own paths, a leaf what `get` would answer as `content` with `refs=0` (a string for `text` and `md`, the merged object for `json`), or `None`. Segments keep the key's spelling (`card-declined`). A lake whose paths are all one segment is the flat dict it always was.
2. `meta.fields` stays flat, keyed by the full path. A path present there is a copy, which is how a site tells a `json` copy from a group; `missing` is `True` for a `None` leaf. `meta.assets[]["path"]` runs through the groups (`page.home.hero.image`).
3. `vars` and asset URLs apply at every depth; a missing variable is reported against `_lakes/<name>` at its full path (`errors.card-declined`).

- [ ] **Step 6: Changelog** — in `CHANGELOG.md`'s `## 0.1.0`, the client bullet that lists `lake` gains: "`lake` returns a lake's `fields` as the nested dictionary of its dotted paths, with `meta.fields` keyed by full path; `vars` and asset URLs apply at every depth." No new version heading.

- [ ] **Step 7: Verify**

Run: `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest`
Expected: all green (`uv run ruff format .` and re-check if the format check complains).

- [ ] **Step 8: Commit**

```bash
git add tests/fixtures/lake-nested.json tests/core/test_models.py tests/test_client.py src/quilletcms/_core/models.py README.md CHANGELOG.md
git commit -m "feat: a nested data lake keeps its tree, keys its field meta by full path, and takes vars and assets at every depth"
```

---

### Task 2: Refresh `openapi.json` from the CMS (last)

**This task is correct only once the API half of the spec (§11 step 1) has landed in the CMS worktree**, so its `openapi.json` describes the nested lake. Do it last; if the prerequisite check fails, stop and leave the task open — never sync from an older file.

**Files:**
- Modify: `openapi.json` (copied by `scripts/api_sync.py`, never by hand)

**Interfaces:**
- Consumes: `tests/core/test_models.py::test_model_fields_match_openapi`, which must still pass — spec §5 changes the lake schemas' descriptions, not their properties.

- [ ] **Step 1: Check the prerequisite**

```bash
uv run python -I -c 'import json,re,sys; s=json.load(open(sys.argv[1]))["components"]["schemas"]; print(s["ResolvedLake"].get("description")); print(s["ResolvedLakeMeta"].get("description")); sys.exit(0 if re.search("path", json.dumps([s["ResolvedLake"], s["ResolvedLakeMeta"]]), re.I) else 1)' /Users/iegorkozakov/projects/Quillet/quillet-cms/.claude/worktrees/nested-lakes/openapi.json
```
Expected: exit `0`, and the descriptions speak of paths and groups. Exit `1` while the printed text still reads "each field holds its copy’s content … in the order the lake stores them": stop — the API half has not landed.

- [ ] **Step 2: Refresh**

Run: `uv run python scripts/api_sync.py /Users/iegorkozakov/projects/Quillet/quillet-cms/.claude/worktrees/nested-lakes/openapi.json`
Expected: `openapi.json refreshed`; `git diff --stat` touches only `openapi.json`. The diff may carry other CMS changes since the last sync; keep them — the model tests decide whether any breaks a model.

- [ ] **Step 3: Verify**

Run: `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest`
Expected: all green, `test_model_fields_match_openapi` included.

- [ ] **Step 4: Commit**

```bash
git add openapi.json
git commit -m "chore: sync openapi.json, which now describes nested lake paths"
```
