import json
import re
import threading
import typing
from pathlib import Path
from typing import Any

import pytest

from quilletcms._core.config import (
    CONFIG_FILES,
    AssetsConfig,
    Config,
    find_config_file,
    load_config,
)
from quilletcms._core.errors import ConfigError

KEY = {"QUILLET_KEY_ID": "app_1", "QUILLET_KEY_SECRET": "s3cr3t"}
FULL = {
    "QUILLET_API_URL": "https://cms.test",
    "QUILLET_PROJECT": "acme",
    "QUILLET_ENV": "main",
    **KEY,
}


def write(root: Path, name: str, content: str | dict[str, Any]) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


def problems(error: pytest.ExceptionInfo[ConfigError]) -> list[str]:
    return error.value.details["problems"]


# find_config_file


def test_config_files_are_the_two_json_names() -> None:
    assert CONFIG_FILES == (".quilletrc", ".quilletrc.json")


def test_searches_upward_and_stops_at_the_first_hit(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", "{}")
    write(tmp_path, "a/b/.quilletrc.json", "{}")
    assert find_config_file(tmp_path / "a" / "b", {}) == tmp_path / "a" / "b" / ".quilletrc.json"
    assert find_config_file(tmp_path / "a", {}) == tmp_path / ".quilletrc"


def test_quilletrc_wins_over_quilletrc_json(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", "{}")
    write(tmp_path, ".quilletrc.json", "{}")
    assert find_config_file(tmp_path, {}) == tmp_path / ".quilletrc"


def test_nothing_found_is_none(tmp_path: Path) -> None:
    assert find_config_file(tmp_path, {}) is None


def test_honours_quillet_config(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", "{}")
    custom = write(tmp_path, "custom.json", "{}")
    assert find_config_file(tmp_path, {"QUILLET_CONFIG": str(custom)}) == custom
    assert find_config_file(tmp_path, {"QUILLET_CONFIG": "custom.json"}) == custom


def test_says_so_when_quillet_config_points_at_nothing(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    with pytest.raises(
        ConfigError, match=r"QUILLET_CONFIG points at .*missing\.json, which does not exist"
    ):
        find_config_file(tmp_path, {"QUILLET_CONFIG": str(missing)})


def test_load_uses_quillet_config(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"project": "other"})
    custom = write(tmp_path, "custom.json", {"project": "named"})
    env = {**FULL, "QUILLET_PROJECT": "", "QUILLET_CONFIG": str(custom)}
    assert load_config(cwd=tmp_path, environ=env).project == "named"


# the file


def test_resolves_var_from_the_environment(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"apiUrl": "${CMS}", "assets": {"path": "${MEDIA}/files"}})
    env = {**FULL, "QUILLET_API_URL": "", "CMS": "https://file.test", "MEDIA": "/site"}
    config = load_config(cwd=tmp_path, environ=env)
    assert config.api_url == "https://file.test"
    assert config.assets.path == "/site/files"


def test_names_an_unresolved_variable_and_the_file(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"apiUrl": "${NOPE}"})
    with pytest.raises(ConfigError, match=r"\$\{NOPE\} in .*\.quilletrc is not set"):
        load_config(cwd=tmp_path, environ=FULL)


@pytest.mark.parametrize("name", ["QUILLET_KEY_SECRET", "QUILLET_KEY_ID", "QUILLET_MANAGEMENT_KEY"])
def test_refuses_a_credential_variable(tmp_path: Path, name: str) -> None:
    write(tmp_path, ".quilletrc", {"apiUrl": f"${{{name}}}"})
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ={**FULL, name: "s3cr3t"})
    assert re.search(
        rf"\$\{{{name}\}} in .*\.quilletrc is refused.*may not be substituted", str(error.value)
    )
    assert "s3cr3t" not in str(error.value)


def test_refuses_a_key_in_the_file(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"key": {"id": "x", "secret": "y"}})
    with pytest.raises(ConfigError, match="QUILLET_KEY_ID and QUILLET_KEY_SECRET"):
        load_config(cwd=tmp_path, environ=FULL)


def test_refuses_unknown_keys(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"apiURL": "x"})
    with pytest.raises(ConfigError, match=r"unknown keys: apiURL"):
        load_config(cwd=tmp_path, environ=FULL)


def test_accepts_sync_and_never_resolves_its_variables(tmp_path: Path) -> None:
    sync = {"contentDir": "${CLI_ONLY_VAR}", "scope": [{"prefix": "docs/"}]}
    write(tmp_path, ".quilletrc", {"project": "named", "sync": sync})
    assert load_config(cwd=tmp_path, environ={**FULL, "QUILLET_PROJECT": ""}).project == "named"


def test_sync_does_not_excuse_unknown_keys(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"sync": {"contentDir": "content"}, "nope": True})
    with pytest.raises(ConfigError, match="nope"):
        load_config(cwd=tmp_path, environ=FULL)


def test_invalid_json_is_a_config_error(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", "{ nope")
    with pytest.raises(ConfigError, match=r"\.quilletrc is not valid JSON"):
        load_config(cwd=tmp_path, environ=FULL)


@pytest.mark.parametrize("content", ["[]", '"text"', "3", "null"])
def test_a_non_object_file_is_a_config_error(tmp_path: Path, content: str) -> None:
    write(tmp_path, ".quilletrc", content)
    with pytest.raises(ConfigError, match=r"\.quilletrc must hold one object"):
        load_config(cwd=tmp_path, environ=FULL)


# precedence


def test_defaults_and_everything_from_the_environment(tmp_path: Path) -> None:
    config = load_config(cwd=tmp_path, environ=FULL)
    assert config == Config(
        api_url="https://cms.test",
        project="acme",
        env="main",
        key_id="app_1",
        key_secret="s3cr3t",
        locale=None,
        refs=3,
        cache_ttl=0,
        assets=AssetsConfig(mode="proxy", path="/media", proxy_public=False, max_age=300),
        retry_attempts=2,
    )


FILE = {
    "apiUrl": "https://file.test",
    "project": "file-project",
    "env": "file-env",
    "locale": "en-US",
    "refs": 1,
    "cache": {"ttl": 30},
    "assets": {"mode": "signed", "path": "/files", "proxyPublic": True, "maxAge": 60},
    "retry": {"attempts": 5},
}
ENV = {
    "QUILLET_API_URL": "https://env.test",
    "QUILLET_PROJECT": "env-project",
    "QUILLET_ENV": "env-env",
    "QUILLET_LOCALE": "de-DE",
    "QUILLET_KEY_ID": "env_id",
    "QUILLET_KEY_SECRET": "env_secret",
}


def test_the_file_over_the_defaults(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", FILE)
    config = load_config(cwd=tmp_path, environ=KEY)
    assert config.api_url == "https://file.test"
    assert config.project == "file-project"
    assert config.env == "file-env"
    assert config.locale == "en-US"
    assert config.refs == 1
    assert config.cache_ttl == 30
    assert config.assets == AssetsConfig(
        mode="signed", path="/files", proxy_public=True, max_age=60
    )
    assert config.retry_attempts == 5


def test_part_of_a_nested_section_keeps_the_other_defaults(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"assets": {"maxAge": 60}})
    assert load_config(cwd=tmp_path, environ=FULL).assets == AssetsConfig(max_age=60)


def test_the_environment_over_the_file(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", FILE)
    config = load_config(cwd=tmp_path, environ=ENV)
    assert config.api_url == "https://env.test"
    assert config.project == "env-project"
    assert config.env == "env-env"
    assert config.locale == "de-DE"
    assert config.key_id == "env_id"
    assert config.key_secret == "env_secret"


def test_an_empty_variable_is_unset(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", FILE)
    config = load_config(cwd=tmp_path, environ={**ENV, "QUILLET_ENV": "", "QUILLET_LOCALE": ""})
    assert config.env == "file-env"
    assert config.locale == "en-US"


def test_code_over_the_environment_over_the_file(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", FILE)
    config = load_config(
        api_url="https://code.test",
        project="code-project",
        env="code-env",
        locale="fr-FR",
        refs=0,
        key_id="code_id",
        key_secret="code_secret",
        cache_ttl=0,
        assets={"proxy_public": False},
        retry_attempts=0,
        cwd=tmp_path,
        environ=ENV,
    )
    assert config.api_url == "https://code.test"
    assert config.project == "code-project"
    assert config.env == "code-env"
    assert config.locale == "fr-FR"
    assert config.refs == 0
    assert config.key_id == "code_id"
    assert config.key_secret == "code_secret"
    assert config.cache_ttl == 0
    assert config.assets == AssetsConfig(
        mode="signed", path="/files", proxy_public=False, max_age=60
    )
    assert config.retry_attempts == 0


def test_an_assets_config_replaces_every_asset_setting(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", FILE)
    assets = AssetsConfig(path="/code")
    assert load_config(assets=assets, cwd=tmp_path, environ=ENV).assets == assets


def test_the_api_url_loses_its_trailing_slashes(tmp_path: Path) -> None:
    config = load_config(api_url="https://cms.test//", cwd=tmp_path, environ=FULL)
    assert config.api_url == "https://cms.test"


# validation


def test_reports_every_missing_field_in_one_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ={})
    assert re.search(
        r"apiUrl \(QUILLET_API_URL\).*project \(QUILLET_PROJECT\).*env \(QUILLET_ENV\)"
        r".*key\.id \(QUILLET_KEY_ID\).*key\.secret \(QUILLET_KEY_SECRET\)",
        str(error.value),
        re.S,
    )
    assert str(error.value).startswith("Quillet configuration is not usable — missing: ")
    assert error.value.details == {"file": None, "problems": problems(error)}
    assert len(problems(error)) == 1


def test_reports_every_invalid_value_in_one_error(tmp_path: Path) -> None:
    rc = write(tmp_path, ".quilletrc", {"assets": {"nope": 1}})
    with pytest.raises(ConfigError) as error:
        load_config(
            api_url="cms.test",
            project="Bad Slug",
            env="Main",
            refs=6,
            cache_ttl=-1,
            assets={"mode": "cdn", "path": "media/", "proxy_public": "false", "max_age": -1},
            retry_attempts=-1,
            cwd=tmp_path,
            environ=KEY,
        )
    assert problems(error) == [
        f"apiUrl must be an origin like https://cms.example.com — check {rc}",
        'project must be a slug of lowercase letters, digits and dashes, got "Bad Slug"',
        'env must be a slug of lowercase letters, digits and dashes, got "Main"',
        "refs must be an integer from 0 to 5, got 6",
        "cache.ttl must be zero or more seconds, got -1",
        'assets.mode must be proxy or signed, got "cdn"',
        'assets.path must start with / and not end with one, got "media/"',
        "assets.proxyPublic must be true or false, got false",
        "assets.maxAge must be zero or more seconds, got -1",
        "assets.nope is not an option",
        "retry.attempts must be zero or more, got -1",
    ]
    assert error.value.details["file"] == str(rc)
    assert str(error.value) == "Quillet configuration is not usable — " + "; ".join(problems(error))


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"refs": True}, "refs"),
        ({"refs": 1.5}, "refs"),
        ({"cache_ttl": float("nan")}, "cache.ttl"),
        ({"retry_attempts": 1.0}, "retry.attempts"),
        ({"assets": {"max_age": 1.5}}, "assets.maxAge"),
        ({"assets": {"maxAge": 1}}, "assets.maxAge is not an option"),
        ({"project": "../.."}, "project"),
    ],
)
def test_refuses_wrong_types_and_shapes(tmp_path: Path, kwargs: dict[str, Any], field: str) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(**kwargs, cwd=tmp_path, environ=FULL)
    assert len(problems(error)) == 1
    assert problems(error)[0].startswith(field)


def test_a_wrongly_typed_file_value_is_a_problem_not_a_crash(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"apiUrl": 5, "refs": "3", "assets": {"path": None}})
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ={**KEY, "QUILLET_PROJECT": "p", "QUILLET_ENV": "e"})
    assert [p.split(" ")[0] for p in problems(error)] == ["apiUrl", "refs", "assets.path"]


def test_accepts_the_edges(tmp_path: Path) -> None:
    config = load_config(
        project="a-1", refs=5, assets={"path": "/"}, cache_ttl=0.5, cwd=tmp_path, environ=FULL
    )
    assert (config.project, config.refs, config.assets.path, config.cache_ttl) == (
        "a-1",
        5,
        "/",
        0.5,
    )
    assert load_config(api_url="http://localhost:3000", cwd=tmp_path, environ=FULL).api_url == (
        "http://localhost:3000"
    )


def test_never_echoes_the_api_url_it_refuses(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(api_url="sup3rs3cret", cwd=tmp_path, environ=FULL)
    message = str(error.value)
    assert "apiUrl must be an origin like https://cms.example.com" in message
    assert "check QUILLET_API_URL or the Quillet() call" in message
    assert "sup3rs3cret" not in message
    assert "sup3rs3cret" not in repr(error.value.details)


# the secret


def test_the_secret_stays_out_of_repr_and_public_dict(tmp_path: Path) -> None:
    config = load_config(cwd=tmp_path, environ=FULL)
    assert "s3cr3t" not in repr(config)
    public = config.public_dict()
    assert "key_secret" not in public
    assert "s3cr3t" not in repr(public)
    assert public == {
        "api_url": "https://cms.test",
        "project": "acme",
        "env": "main",
        "key_id": "app_1",
        "locale": None,
        "refs": 3,
        "cache_ttl": 0,
        "assets": {"mode": "proxy", "path": "/media", "proxy_public": False, "max_age": 300},
        "retry_attempts": 2,
        "timeout": None,
        "fallback_stale": False,
        "fallback_backoff": 30.0,
        "snapshot": None,
    }


class _Metrics:
    """A listener's owner that cannot be copied, as one holding a lock cannot."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.seen: list[object] = []

    def on_fallback(self, event: object) -> None:
        with self.lock:
            self.seen.append(event)


def test_public_dict_leaves_a_bound_method_listener_alone(tmp_path: Path) -> None:
    metrics = _Metrics()
    config = load_config(
        on_fallback=metrics.on_fallback,
        snapshot="snapshot.json",
        cwd=tmp_path,
        environ=FULL,
    )
    public = config.public_dict()
    assert "on_fallback" not in public
    assert public["snapshot"] == str(tmp_path / "snapshot.json")
    assert config.on_fallback == metrics.on_fallback


def test_the_config_type_hints_resolve() -> None:
    hints = typing.get_type_hints(Config)
    assert hints["timeout"] == float | None
    assert "on_fallback" in hints


def test_the_config_is_frozen(tmp_path: Path) -> None:
    config = load_config(cwd=tmp_path, environ=FULL)
    with pytest.raises(AttributeError):
        config.refs = 1  # type: ignore[misc]


# every ConfigError carries its problems


@pytest.mark.parametrize(
    ("content", "environ"),
    [
        ({"apiUrl": "${NOPE}"}, FULL),
        ({"apiUrl": "${QUILLET_KEY_SECRET}"}, FULL),
        ({"key": {"id": "x"}}, FULL),
        ({"nope": 1}, FULL),
        ("{ nope", FULL),
        ("[]", FULL),
    ],
)
def test_a_file_level_problem_is_in_details_too(
    tmp_path: Path, content: str | dict[str, Any], environ: dict[str, str]
) -> None:
    rc = write(tmp_path, ".quilletrc", content)
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ=environ)
    assert error.value.details == {"file": str(rc), "problems": [str(error.value)]}


def test_a_missing_quillet_config_file_is_in_details_too(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ={**FULL, "QUILLET_CONFIG": "missing.json"})
    assert error.value.details == {
        "file": str(tmp_path / "missing.json"),
        "problems": [str(error.value)],
    }


def test_an_unreadable_file_is_in_details_too(tmp_path: Path) -> None:
    rc = tmp_path / ".quilletrc"
    rc.mkdir()  # exists, but reading it fails
    with pytest.raises(ConfigError, match="could not be loaded") as error:
        load_config(cwd=tmp_path, environ=FULL)
    assert error.value.details == {"file": str(rc), "problems": [str(error.value)]}


def test_a_locale_that_is_not_a_string_is_a_problem(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"locale": 5})
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ=FULL)
    assert problems(error) == ["locale must be a string, got 5"]


@pytest.mark.parametrize("section", ["assets", "cache", "retry"])
def test_a_section_that_is_not_an_object_is_a_problem(tmp_path: Path, section: str) -> None:
    write(tmp_path, ".quilletrc", {section: 60})
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ=FULL)
    assert problems(error) == [f"{section} must be an object, got 60"]


def test_an_assets_keyword_that_is_not_a_mapping_is_a_problem(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(assets=["proxy"], cwd=tmp_path, environ=FULL)  # pyright: ignore[reportArgumentType]
    assert problems(error) == ['assets must be an object, got ["proxy"]']


# the timeout and the outage fallback


def test_timeout_and_fallback_default(tmp_path: Path) -> None:
    config = load_config(cwd=tmp_path, environ=FULL)
    assert config.timeout is None
    assert config.fallback_stale is False
    assert config.fallback_backoff == 30.0
    assert config.snapshot is None
    assert config.on_fallback is None


def test_timeout_and_fallback_from_the_file(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"timeout": 2, "fallback": {"stale": True, "backoff": 5}})
    config = load_config(cwd=tmp_path, environ=FULL)
    assert config.timeout == 2.0
    assert isinstance(config.timeout, float)
    assert config.fallback_stale is True
    assert config.fallback_backoff == 5.0
    assert isinstance(config.fallback_backoff, float)


def test_an_unknown_fallback_key_is_a_config_error(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"fallback": {"bogus": 1}})
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ=FULL)
    assert problems(error) == ["fallback.bogus is not an option"]


@pytest.mark.parametrize("value", [True, "stale", [], [True], None, 5])
def test_a_fallback_that_is_not_an_object_is_a_config_error(tmp_path: Path, value: Any) -> None:
    write(tmp_path, ".quilletrc", {"fallback": value})
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ=FULL)
    shown = value if isinstance(value, str) else json.dumps(value)
    assert problems(error) == [f"fallback must be an object, got {shown}"]


def test_a_relative_snapshot_path_in_the_file_is_taken_from_the_file_s_directory(
    tmp_path: Path,
) -> None:
    write(tmp_path, ".quilletrc", {"fallback": {"snapshot": "snapshots/site.json"}})
    child = tmp_path / "app" / "web"
    child.mkdir(parents=True)
    config = load_config(cwd=child, environ=FULL)
    assert config.snapshot == tmp_path / "snapshots" / "site.json"


def test_a_relative_snapshot_path_in_quillet_config_is_taken_from_that_file_s_directory(
    tmp_path: Path,
) -> None:
    write(tmp_path, "conf/quillet.json", {"fallback": {"snapshot": "site.json"}})
    config = load_config(cwd=tmp_path, environ={**FULL, "QUILLET_CONFIG": "conf/quillet.json"})
    assert config.snapshot == tmp_path / "conf" / "site.json"


def test_a_relative_snapshot_path_in_code_is_taken_from_the_working_directory(
    tmp_path: Path,
) -> None:
    write(tmp_path, ".quilletrc", {"fallback": {"snapshot": "snapshots/site.json"}})
    child = tmp_path / "app"
    child.mkdir()
    config = load_config(snapshot="snapshots/site.json", cwd=child, environ=FULL)
    assert config.snapshot == child / "snapshots" / "site.json"


def test_an_absolute_snapshot_path_is_used_as_it_is(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere" / "site.json"
    write(tmp_path, ".quilletrc", {"fallback": {"snapshot": str(elsewhere)}})
    child = tmp_path / "app"
    child.mkdir()
    assert load_config(cwd=child, environ=FULL).snapshot == elsewhere
    assert load_config(snapshot=elsewhere, cwd=child, environ={**FULL}).snapshot == elsewhere


def test_code_wins_over_the_file_for_the_new_settings(tmp_path: Path) -> None:
    write(
        tmp_path,
        ".quilletrc",
        {"timeout": 2, "fallback": {"stale": False, "backoff": 5, "snapshot": "a.json"}},
    )
    seen: list[object] = []
    config = load_config(
        timeout=0,
        fallback_stale=True,
        fallback_backoff=0,
        snapshot=tmp_path / "b.json",
        on_fallback=seen.append,
        cwd=tmp_path,
        environ=FULL,
    )
    assert config.timeout == 0
    assert config.fallback_stale is True
    assert config.fallback_backoff == 0
    assert config.snapshot == tmp_path / "b.json"
    assert config.on_fallback == seen.append


def test_the_file_keeps_its_fallback_keys_that_code_does_not_set(tmp_path: Path) -> None:
    write(tmp_path, ".quilletrc", {"fallback": {"stale": True, "backoff": 5}})
    config = load_config(fallback_backoff=1, cwd=tmp_path, environ=FULL)
    assert config.fallback_stale is True
    assert config.fallback_backoff == 1


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ({"timeout": -1}, "timeout must be zero or more seconds, got -1"),
        ({"timeout": "10"}, "timeout must be zero or more seconds, got 10"),
        ({"timeout": True}, "timeout must be zero or more seconds, got true"),
        ({"timeout": None}, "timeout must be zero or more seconds, got null"),
        ({"fallback": {"stale": "yes"}}, "fallback.stale must be true or false, got yes"),
        ({"fallback": {"stale": 1}}, "fallback.stale must be true or false, got 1"),
        ({"fallback": {"backoff": -5}}, "fallback.backoff must be zero or more seconds, got -5"),
        (
            {"fallback": {"backoff": None}},
            "fallback.backoff must be zero or more seconds, got null",
        ),
        ({"fallback": {"snapshot": ""}}, "fallback.snapshot must be the path of a snapshot file"),
        ({"fallback": {"snapshot": 3}}, "fallback.snapshot must be the path of a snapshot file"),
        ({"fallback": {"snapshot": None}}, "fallback.snapshot must be the path of a snapshot file"),
        ({"onFallback": "log"}, None),
    ],
)
def test_a_bad_timeout_or_fallback_in_the_file_is_a_problem(
    tmp_path: Path, content: dict[str, Any], problem: str | None
) -> None:
    write(tmp_path, ".quilletrc", content)
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ=FULL)
    if problem is None:
        assert "has unknown keys: onFallback" in str(error.value)
    else:
        assert problems(error) == [problem]


@pytest.mark.parametrize(
    ("settings", "problem"),
    [
        ({"timeout": float("inf")}, "timeout must be zero or more seconds, got Infinity"),
        ({"timeout": float("nan")}, "timeout must be zero or more seconds, got NaN"),
        (
            {"fallback_backoff": float("inf")},
            "fallback.backoff must be zero or more seconds, got Infinity",
        ),
        ({"fallback_stale": 1}, "fallback.stale must be true or false, got 1"),
        ({"snapshot": ""}, "fallback.snapshot must be the path of a snapshot file"),
        ({"on_fallback": "log"}, "on_fallback must be callable, got log"),
    ],
)
def test_a_bad_timeout_or_fallback_keyword_is_a_problem(
    tmp_path: Path, settings: dict[str, Any], problem: str
) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ=FULL, **settings)
    assert problems(error) == [problem]


async def _async_listener(event: object) -> None:
    pass


class _AsyncCallable:
    async def __call__(self, event: object) -> None:
        pass


@pytest.mark.parametrize("listener", [_async_listener, _AsyncCallable()], ids=["def", "call"])
def test_a_coroutine_function_as_on_fallback_is_refused(tmp_path: Path, listener: Any) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(cwd=tmp_path, environ=FULL, on_fallback=listener)
    assert problems(error) == [
        "on_fallback must be a plain function, as it is called synchronously,"
        " got a coroutine function"
    ]
