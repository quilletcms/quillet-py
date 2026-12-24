# Contributing to quilletcms

The guides for people who use the SDK are at
[quillet.kozakov.dev/docs/python](https://quillet.kozakov.dev/docs/python/). This file is for work
on the package itself.

## Development

```bash
uv sync --locked
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run mypy
uv run pytest   # set QUILLET_SMOKE_URL/_PROJECT/_ENV/_KEY_ID/_KEY_SECRET to run the smoke suite too
```

`tests/typecheck` holds the route examples the Django and FastAPI guides show. They are never
run, only type-checked, so change them together with the guides.

## Releasing

Add the release's entry to `CHANGELOG.md` and set the version in `pyproject.toml`. A release is
then published from a tag by the `publish` workflow, run by hand:

```bash
gh workflow run publish.yml -f tag=v1.0.1
```

It checks that the tag is `v` plus the version in `pyproject.toml`, runs the checks and builds in
one job, and publishes the built files to PyPI through trusted publishing in a second job that
does nothing else.

The README is what PyPI shows on the project's page, and PyPI takes it from the published
version, so a change to it reaches PyPI with the next release.
