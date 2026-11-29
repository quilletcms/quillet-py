"""The README's Django URL patterns, checked with `django-stubs` by pyright and mypy.

Never run: only type-checked. Each `asset_view(...)` form must be accepted by `path()`,
bare and wrapped in `login_required`, and `assert_type` pins which view each one is.
"""

from collections.abc import Callable, Coroutine
from typing import Any, assert_type

from django.contrib.auth.decorators import login_required
from django.http.response import HttpResponseBase
from django.urls import URLPattern, path

from quilletcms import AsyncQuillet, Quillet
from quilletcms.django import asset_view, get_async_client, get_client

AsyncView = Callable[..., Coroutine[Any, Any, HttpResponseBase]]
SyncView = Callable[..., HttpResponseBase]

# ASGI: no client, or an async one, makes an async view.
assert_type(asset_view(), AsyncView)
assert_type(asset_view(None), AsyncView)
assert_type(asset_view(AsyncQuillet()), AsyncView)
assert_type(asset_view(get_async_client()), AsyncView)
assert_type(asset_view(client=AsyncQuillet()), AsyncView)

# WSGI: a sync client makes a sync view.
assert_type(asset_view(get_client()), SyncView)
assert_type(asset_view(Quillet()), SyncView)
assert_type(asset_view(client=Quillet()), SyncView)

urlpatterns: list[URLPattern] = [
    path("media/<str:asset_id>", asset_view()),
    path("media/<str:asset_id>", asset_view(AsyncQuillet())),
    path("media/<str:asset_id>", asset_view(get_client())),
    path("media/<str:asset_id>", login_required(asset_view())),
    path("media/<str:asset_id>", login_required(asset_view(AsyncQuillet()))),
    path("media/<str:asset_id>", login_required(asset_view(get_client()))),
]


def either(client: Quillet | AsyncQuillet | None) -> SyncView | AsyncView:
    """A client of either kind, unknown until run time, still makes a view."""
    return asset_view(client)
