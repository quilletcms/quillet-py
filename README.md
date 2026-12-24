# quilletcms

The Python read client for [Quillet](https://quillet.kozakov.dev), a self-hosted headless CMS. A
Django or FastAPI site uses it to read what content managers have published: documents, data
lakes, files, search results and, when asked, a draft. It also fills `{{ variables }}`, renders
Markdown to sanitised HTML and serves private files from your own site, from sync and async code
alike.

**Documentation: [quillet.kozakov.dev/docs/python](https://quillet.kozakov.dev/docs/python/)**

## Install

```bash
pip install quilletcms
pip install "quilletcms[django]"     # for a Django site: Django 5.2 or later
pip install "quilletcms[fastapi]"    # for FastAPI or Starlette: installs Starlette
```

It needs Python 3.11 or later. The core needs no web framework.

## Quick start

Make a delivery key in the dashboard, under **Settings** → **Keys** → **New key** with Kind set
to **Delivery**, and set five variables where your code runs:

```bash
export QUILLET_API_URL=https://cms.example.com
export QUILLET_PROJECT=<project>
export QUILLET_ENV=prod
export QUILLET_KEY_ID=<keyId>
export QUILLET_KEY_SECRET=<secret>
```

Then read a published document and render it:

```python
from quilletcms import Quillet

q = Quillet()

page = q.get("docs/intro")  # a Markdown document
html = q.render_markdown(page.content)
```

`AsyncQuillet` has the same methods for async code, such as FastAPI and async Django views. Create
a client once and reuse it, and keep it on the server: a delivery key must not reach a browser.

## Guides

- [Overview and install](https://quillet.kozakov.dev/docs/python/overview/)
- [Configure the SDK](https://quillet.kozakov.dev/docs/python/configure/)
- [Reading content](https://quillet.kozakov.dev/docs/python/reading-content/)
- [Data lakes](https://quillet.kozakov.dev/docs/python/data-lakes/)
- [Variables and Markdown](https://quillet.kozakov.dev/docs/python/variables-and-markdown/)
- [Assets](https://quillet.kozakov.dev/docs/python/assets/)
- [Search](https://quillet.kozakov.dev/docs/python/search/)
- [Previewing drafts](https://quillet.kozakov.dev/docs/python/previewing-drafts/)
- [Django](https://quillet.kozakov.dev/docs/python/django/)
- [FastAPI and Starlette](https://quillet.kozakov.dev/docs/python/fastapi/)

## Changelog and contributing

[CHANGELOG.md](https://github.com/quilletcms/quillet-py/blob/main/CHANGELOG.md) lists what each
release changed, and
[CONTRIBUTING.md](https://github.com/quilletcms/quillet-py/blob/main/CONTRIBUTING.md) covers
development and releases.

## Licence

MIT
