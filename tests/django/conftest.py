"""Django is configured for the tests under `tests/django/` only, when pytest collects them."""

import os
from collections.abc import Callable, Iterator
from typing import Any

import django
import pytest

os.environ["DJANGO_SETTINGS_MODULE"] = "tests.django.settings"
django.setup()

from django.urls import clear_url_caches, path  # noqa: E402

import quilletcms.django  # noqa: E402
from tests.django import urls  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_clients() -> Iterator[None]:
    """Every test starts and ends with no process clients."""
    quilletcms.django._reset()
    yield
    quilletcms.django._reset()


@pytest.fixture
def route() -> Iterator[Callable[[Callable[..., Any]], None]]:
    """`route(view)`: serves `view` at `/media/<asset_id>` for one test."""
    default = list(urls.urlpatterns)

    def install(view: Callable[..., Any]) -> None:
        urls.urlpatterns[:] = [path("media/<str:asset_id>", view)]
        clear_url_caches()

    yield install
    urls.urlpatterns[:] = default
    clear_url_caches()
