import asyncio
import json
from pathlib import Path

import httpx
import pytest
from django.conf import settings
from django.test import override_settings

from quilletcms import AsyncQuillet
from quilletcms.django import get_async_client, get_client

ENVIRONMENT = (
    "QUILLET_CONFIG",
    "QUILLET_API_URL",
    "QUILLET_PROJECT",
    "QUILLET_ENV",
    "QUILLET_LOCALE",
    "QUILLET_KEY_ID",
    "QUILLET_KEY_SECRET",
)


@pytest.fixture(autouse=True)
def bare_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No Quillet variable and no `.quilletrc` reach a test unless it sets them."""
    for name in ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def test_get_client_is_built_once_from_settings_over_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QUILLET_PROJECT", "from-env")
    monkeypatch.setenv("QUILLET_LOCALE", "de-DE")
    client = get_client()
    try:
        assert get_client() is client
        assert client.config.project == "acme"
        assert client.config.api_url == "https://cms.test"
        # What the setting leaves out still comes from the environment.
        assert client.config.locale == "de-DE"
    finally:
        client.close()


def test_without_a_quillet_setting_the_client_reads_the_file_and_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".quilletrc").write_text(
        json.dumps({"apiUrl": "https://file.test", "project": "from-file", "env": "staging"})
    )
    monkeypatch.setenv("QUILLET_KEY_ID", "app_env")
    monkeypatch.setenv("QUILLET_KEY_SECRET", "env-secret")
    with override_settings():
        del settings.QUILLET
        client = get_client()
    try:
        assert client.config.api_url == "https://file.test"
        assert client.config.project == "from-file"
        assert client.config.env == "staging"
        assert client.config.key_id == "app_env"
    finally:
        client.close()


def test_get_async_client_is_one_per_running_loop() -> None:
    async def twice() -> AsyncQuillet:
        client = get_async_client()
        assert get_async_client() is client
        assert client.config.project == "acme"
        await client.aclose()
        return client

    first = asyncio.run(twice())
    second = asyncio.run(twice())
    assert first is not second


def test_get_async_client_needs_a_running_loop() -> None:
    with pytest.raises(RuntimeError):
        get_async_client()


def test_the_quillet_setting_without_a_timeout_leaves_it_unset() -> None:
    client = get_client()
    try:
        assert client.config.timeout is None
        assert client._http.timeout == httpx.Timeout(10.0)  # pyright: ignore[reportPrivateUsage]
    finally:
        client.close()


def test_the_quillet_setting_takes_the_timeout_and_fallback_settings_by_name() -> None:
    seen: list[object] = []
    named = {
        **settings.QUILLET,
        "timeout": 2,
        "fallback_stale": True,
        "fallback_backoff": 5,
        "on_fallback": seen.append,
    }
    with override_settings(QUILLET=named):
        client = get_client()
    try:
        assert client.config.timeout == 2.0
        assert client.config.fallback_stale is True
        assert client.config.fallback_backoff == 5.0
        assert client.config.on_fallback == seen.append
    finally:
        client.close()
