"""The README's FastAPI and Starlette routes, checked by pyright and mypy.

Never run: only type-checked.
"""

from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.routing import Route

from quilletcms import AsyncQuillet
from quilletcms.fastapi import asset_route

aq = AsyncQuillet()

app = FastAPI()
app.add_api_route("/media/{asset_id}", asset_route(aq), methods=["GET", "HEAD"])

site = Starlette(routes=[Route("/media/{asset_id}", asset_route(aq), methods=["GET", "HEAD"])])
