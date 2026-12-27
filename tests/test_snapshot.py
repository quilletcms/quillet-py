"""`quilletcms snapshot`, `write_snapshot` and `load_snapshot`: the file an outage is answered
from, written from the CMS's answers and read back by a client on any origin."""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from quilletcms import (
    AsyncQuillet,
    ConfigError,
    Quillet,
    QuilletError,
    load_config,
    load_snapshot,
    snapshot_key,
    write_snapshot,
)
from quilletcms.__main__ import main
from tests.helpers import FIXTURES, Recorder, fixture

JS_REPO = Path(__file__).resolve().parents[1].parent / "quillet-js"

DOC = fixture("document.json")
LAKE = fixture("lake.json")
KEY_ENV = {"QUILLET_ENV": "prod", "QUILLET_KEY_ID": "app_test", "QUILLET_KEY_SECRET": "s3cret"}
RC = {"apiUrl": "https://cms.example.com", "project": "handbook"}
ELSEWHERE = {**KEY_ENV, "QUILLET_API_URL": "http://quillet.internal:8080"}
FOUR = [
    "/content/guides/intro?locale=en-US&refs=3",
    "/content/guides/intro?locale=uk-UA&refs=3",
    "/lake/site?locale=en-US",
    "/lake/site?locale=uk-UA",
]
TWO_LOCALES = ["--lake", "site", "--key", "guides/intro", "--locale", "en-US", "--locale", "uk-UA"]

Handler = Callable[[httpx.Request], httpx.Response]


def answer(request: httpx.Request) -> httpx.Response:
    """The shared fixtures: a lake for a lake, the document for a document."""
    return httpx.Response(200, json=LAKE if "/lake/" in request.url.path else DOC)


def down(request: httpx.Request) -> httpx.Response:
    """Quillet cannot be reached."""
    raise httpx.ConnectError("down", request=request)


@pytest.fixture
def site(tmp_path: Path) -> Path:
    """A working directory holding a `.quilletrc` for project `handbook`."""
    (tmp_path / ".quilletrc").write_text(json.dumps(RC), encoding="utf-8")
    return tmp_path


def run(cwd: Path, *args: str, handler: Handler = answer, environ: Any = None) -> int:
    """`quilletcms snapshot <args>` in `cwd`, over a `MockTransport`."""
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        return main(
            ["snapshot", *args],
            _cwd=cwd,
            _environ=KEY_ENV if environ is None else environ,
            _http_client=http,
        )


def client(cwd: Path, handler: Handler, **settings: Any) -> Quillet:
    """A sync client of the `.quilletrc` in `cwd`, over a `MockTransport`."""
    http = httpx.Client(transport=httpx.MockTransport(handler))
    config = load_config(cwd=cwd, environ=settings.pop("environ", KEY_ENV), **settings)
    return Quillet.from_config(config, http_client=http, cache=None, _sleep=lambda s: None)


def lines(text: str) -> list[str]:
    return text.splitlines()


# --- the command ----------------------------------------------------------------------------


def test_writes_one_entry_per_lake_and_key_and_locale_keyed_without_the_origin(
    site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(site, "--out", "snap.json", *TWO_LOCALES) == 0
    file = json.loads((site / "snap.json").read_text(encoding="utf-8"))
    assert {k: file[k] for k in ("format", "project", "env")} == {
        "format": 1,
        "project": "handbook",
        "env": "prod",
    }
    assert sorted(file["entries"]) == FOUR
    out = capsys.readouterr()
    assert lines(out.out) == [f"wrote {site / 'snap.json'} (4 entries)"]
    assert out.err == ""
    assert sorted(p.name for p in site.iterdir()) == [".quilletrc", "snap.json"]


def test_reads_a_repeated_lake_key_or_locale_once(
    site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorder = Recorder(answer)
    code = run(
        site,
        *("--out", "snap.json", "--lake", "site", "--lake", "site"),
        *("--key", "guides/intro", "--key", "guides/intro", "--locale", "en-US"),
        *("--locale", "en-US"),
        handler=recorder,
    )
    assert code == 0
    assert [str(c.url) for c in recorder.calls] == [
        "https://cms.example.com/d/v1/handbook/prod/lake/site?locale=en-US",
        "https://cms.example.com/d/v1/handbook/prod/content/guides/intro?locale=en-US&refs=3",
    ]
    assert lines(capsys.readouterr().out) == [f"wrote {site / 'snap.json'} (2 entries)"]


def test_says_one_entry_for_one(site: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(site, "--out", "snap.json", "--lake", "site") == 0
    assert lines(capsys.readouterr().out) == [f"wrote {site / 'snap.json'} (1 entry)"]


def test_writes_nothing_when_one_read_fails(site: Path, capsys: pytest.CaptureFixture[str]) -> None:
    count = [0]

    def second_fails(request: httpx.Request) -> httpx.Response:
        count[0] += 1
        if count[0] == 2:
            return httpx.Response(500, json={"error": "boom", "message": "It broke"})
        return answer(request)

    code = run(
        site, "--out", "snap.json", "--lake", "site", "--key", "guides/intro", handler=second_fails
    )
    assert code == 1
    out = capsys.readouterr()
    assert lines(out.err) == ["It broke"]
    assert out.out == ""
    assert [p.name for p in site.iterdir()] == [".quilletrc"]


def test_leaves_an_earlier_snapshot_alone_when_a_read_fails(
    site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (site / "snap.json").write_text("earlier", encoding="utf-8")
    assert run(site, "--out", "snap.json", "--key", "guides/intro", handler=down) == 1
    assert lines(capsys.readouterr().err) == ["Could not reach https://cms.example.com"]
    assert (site / "snap.json").read_text(encoding="utf-8") == "earlier"
    assert sorted(p.name for p in site.iterdir()) == [".quilletrc", "snap.json"]


def test_needs_a_delivery_key(site: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = run(site, "--out", "snap.json", "--key", "guides/intro", environ={"QUILLET_ENV": "prod"})
    assert code == 1
    err = lines(capsys.readouterr().err)
    assert len(err) == 1
    assert "key.id (QUILLET_KEY_ID)" in err[0]
    assert not (site / "snap.json").exists()


def test_refuses_a_bad_name_before_any_read(site: Path, capsys: pytest.CaptureFixture[str]) -> None:
    recorder = Recorder(answer)
    assert run(site, "--out", "snap.json", "--lake", "Site", handler=recorder) == 1
    assert capsys.readouterr().err.startswith('Not a data lake name: "Site".')
    assert run(site, "--out", "snap.json", "--key", "/intro", handler=recorder) == 1
    assert capsys.readouterr().err.startswith('Not a document key: "/intro".')
    assert recorder.calls == []
    assert not (site / "snap.json").exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["snapshot", "--key", "guides/intro"],
        ["snapshot", "--out", "snap.json", "--key"],
        ["snapshot", "--out", "snap.json"],
        ["snapshot", "--out", "snap.json", "--key", "guides/intro", "--draft"],
        ["snapshot", "--out", "snap.json", "extra", "--key", "guides/intro"],
        ["snapshot", "--ou", "snap.json", "--key", "guides/intro"],
        ["snapshot", "--out", "snap.json", "--key", ""],
        ["snapshot", "--out", "", "--key", "guides/intro"],
        ["types"],
        [],
    ],
)
def test_prints_the_usage_for_anything_it_cannot_read(
    site: Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    recorder = Recorder(answer)
    with httpx.Client(transport=httpx.MockTransport(recorder)) as http:
        assert main(argv, _cwd=site, _environ=KEY_ENV, _http_client=http) == 1
    out = capsys.readouterr()
    assert out.err.startswith("usage: quilletcms snapshot --out <file> [--lake <name>]...")
    assert "If any read fails, nothing is written and the exit code is 1." in " ".join(
        out.err.split()
    )
    assert out.out == ""
    assert recorder.calls == []
    assert not (site / "snap.json").exists()


@pytest.mark.parametrize(
    "argv", [["--help"], ["-h"], ["snapshot", "--help"], ["snapshot", "--out", "x", "-h"]]
)
def test_help_prints_the_usage_on_stdout(
    site: Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    assert main(argv, _cwd=site, _environ=KEY_ENV) == 0
    out = capsys.readouterr()
    assert out.out.startswith("usage: quilletcms snapshot --out <file>")
    assert out.err == ""


def test_a_repeated_out_takes_the_last(site: Path) -> None:
    assert run(site, "--out", "first.json", "--out", "second.json", "--lake", "site") == 0
    assert not (site / "first.json").exists()
    assert (site / "second.json").exists()


def test_runs_while_the_snapshot_the_config_names_does_not_exist_yet(site: Path) -> None:
    (site / ".quilletrc").write_text(
        json.dumps({**RC, "fallback": {"snapshot": "snap.json", "stale": True}}), encoding="utf-8"
    )
    assert run(site, "--out", "snap.json", "--lake", "site") == 0
    snapshot = load_snapshot(site / "snap.json", project="handbook", env="prod")
    assert sorted(cast(dict[str, Any], snapshot["entries"])) == ["/lake/site"]


def test_python_dash_m_and_the_console_script_are_the_command(site: Path) -> None:
    (script,) = entry_points(group="console_scripts", name="quilletcms")
    assert script.value == "quilletcms.__main__:main"
    done = subprocess.run(
        [sys.executable, "-m", "quilletcms", "snapshot", "--out", "snap.json"],
        cwd=site,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if not k.startswith("QUILLET_")},
    )
    assert done.returncode == 1
    assert done.stderr.startswith("usage: quilletcms snapshot")


def test_the_real_entry_point_reads_the_environment_and_the_working_directory(
    tmp_path: Path,
) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "quilletcms", "snapshot", "--out", "snap.json"]
        + ["--key", "guides/intro"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if not k.startswith("QUILLET_")},
    )
    assert done.returncode == 1
    assert lines(done.stderr) == [
        "Quillet configuration is not usable — missing: apiUrl (QUILLET_API_URL), project"
        " (QUILLET_PROJECT), env (QUILLET_ENV), key.id (QUILLET_KEY_ID), key.secret"
        " (QUILLET_KEY_SECRET) — set those variables, or put apiUrl, project and env in the"
        " config file"
    ]
    assert done.stdout == ""
    assert list(tmp_path.iterdir()) == []


# --- the writer -----------------------------------------------------------------------------


def test_regenerates_the_shared_fixture_byte_for_byte(site: Path) -> None:
    shared = FIXTURES / "snapshot.json"
    expected = json.loads(shared.read_text(encoding="utf-8"))
    entries: dict[str, Any] = expected["entries"]

    def from_the_fixture(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=entries[snapshot_key(str(request.url))])

    at = datetime.fromisoformat(expected["createdAt"])
    with client(site, from_the_fixture) as q:
        count = write_snapshot(
            q,
            out=site / "snap.json",
            lakes=["site"],
            keys=["guides/intro"],
            locales=["en-US", "uk-UA"],
            _now=lambda: at,
        )
    assert count == 4
    written = (site / "snap.json").read_bytes()
    assert written == shared.read_bytes()
    # The rules the bytes follow, spelled out where a byte diff would hide them.
    assert written.endswith(b"}\n")
    assert not written.endswith(b"\n\n")
    assert written.split(b"\n")[1] == b'  "format": 1,'
    assert "Готово".encode() in written
    assert list(json.loads(written)) == ["format", "project", "env", "createdAt", "entries"]
    assert list(json.loads(written)["entries"]) == FOUR


def test_the_shared_fixture_is_byte_identical() -> None:
    theirs = JS_REPO / "test/fixtures/snapshot.json"
    if not theirs.exists():
        pytest.skip("quillet-js is not checked out beside this repository")
    assert (FIXTURES / "snapshot.json").read_bytes() == theirs.read_bytes()


def test_stores_each_answer_as_it_came_assets_unconverted(site: Path) -> None:
    with client(site, answer) as q:
        write_snapshot(q, out=site / "snap.json", lakes=[], keys=["guides/intro"], locales=[])
    file = json.loads((site / "snap.json").read_text(encoding="utf-8"))
    assert file["entries"] == {"/content/guides/intro?refs=3": DOC}


def test_reads_with_the_delivery_key_the_refs_and_the_configured_locale(site: Path) -> None:
    recorder = Recorder(answer)
    out = site / "out" / "snap.json"
    with client(site, recorder, refs=1, locale="de-DE") as q:
        count = write_snapshot(q, out=out, lakes=["site"], keys=["guides/intro"], locales=[])
    assert count == 2
    assert [str(c.url) for c in recorder.calls] == [
        "https://cms.example.com/d/v1/handbook/prod/lake/site?locale=de-DE",
        "https://cms.example.com/d/v1/handbook/prod/content/guides/intro?locale=de-DE&refs=1",
    ]
    assert recorder.calls[0].headers["authorization"] == "Basic YXBwX3Rlc3Q6czNjcmV0"
    assert list(json.loads(out.read_text(encoding="utf-8"))["entries"]) == [
        "/content/guides/intro?locale=de-DE&refs=1",
        "/lake/site?locale=de-DE",
    ]


def test_writes_created_at_as_javascript_does(site: Path) -> None:
    at = datetime(2026, 12, 27, 9, 5, 7, 123456, tzinfo=UTC)
    with client(site, answer) as q:
        write_snapshot(
            q, out=site / "snap.json", lakes=["site"], keys=[], locales=[], _now=lambda: at
        )
    file = json.loads((site / "snap.json").read_text(encoding="utf-8"))
    assert file["createdAt"] == "2026-12-27T09:05:07.123Z"
    with client(site, answer) as q:
        write_snapshot(q, out=site / "snap.json", lakes=["site"], keys=[], locales=[])
    now = json.loads((site / "snap.json").read_text(encoding="utf-8"))["createdAt"]
    assert len(now) == 24 and now.endswith("Z") and now[19] == "."


def test_orders_and_escapes_an_answer_as_javascript_writes_it(site: Path) -> None:
    body = '{"name": "site", "fields": {"b": 1, "10": 2, "2": 3, "01": 4, "a": "\\ud800 \\u00e9"}}'

    def raw(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body.encode(), headers={"content-type": "x"})

    with client(site, raw) as q:
        write_snapshot(q, out=site / "snap.json", lakes=["site"], keys=[], locales=[])
    text = (site / "snap.json").read_text(encoding="utf-8")
    assert list(json.loads(text)["entries"]["/lake/site"]["fields"]) == ["2", "10", "b", "01", "a"]
    assert '"a": "\\ud800 é"' in text


def test_takes_a_string_as_one_name_not_a_list_of_letters(site: Path) -> None:
    recorder = Recorder(answer)
    with client(site, recorder) as q:
        count = write_snapshot(
            q, out=site / "snap.json", lakes="site", keys="guides/intro", locales="uk"
        )
    assert count == 2
    assert [str(c.url) for c in recorder.calls] == [
        "https://cms.example.com/d/v1/handbook/prod/lake/site?locale=uk",
        "https://cms.example.com/d/v1/handbook/prod/content/guides/intro?locale=uk&refs=3",
    ]
    with client(site, recorder) as q:
        write_snapshot(q, out=site / "snap.json", lakes="site", keys="", locales="")
    assert str(recorder.calls[-1].url) == "https://cms.example.com/d/v1/handbook/prod/lake/site"
    assert len(recorder.calls) == 3


def test_writes_an_answer_with_a_key_of_more_digits_than_python_converts(site: Path) -> None:
    long = "1" * 5000
    body = json.dumps({"name": "site", "fields": {"b": 1, long: 2, "2": 3}})

    def raw(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body.encode(), headers={"content-type": "x"})

    with client(site, raw) as q:
        write_snapshot(q, out=site / "snap.json", lakes=["site"], keys=[], locales=[])
    text = (site / "snap.json").read_text(encoding="utf-8")
    assert list(json.loads(text)["entries"]["/lake/site"]["fields"]) == ["2", "b", long]


def test_needs_at_least_one_lake_or_key(site: Path) -> None:
    recorder = Recorder(answer)
    with client(site, recorder) as q, pytest.raises(ConfigError) as caught:
        write_snapshot(q, out=site / "snap.json", lakes=[], keys=[], locales=["en-US"])
    assert str(caught.value) == "A snapshot needs at least one lake or key."
    with client(site, recorder) as q, pytest.raises(QuilletError, match="Not a document key"):
        write_snapshot(q, out=site / "snap.json", lakes=["site"], keys=["/intro"], locales=[])
    assert recorder.calls == []
    assert not (site / "snap.json").exists()


def test_never_answers_a_read_from_the_client_s_own_fallback(site: Path) -> None:
    written = site / "first.json"
    with client(site, answer) as q:
        write_snapshot(q, out=written, lakes=["site"], keys=[], locales=[])
    with (
        client(site, down, snapshot=str(written), fallback_stale=True) as q,
        pytest.raises(QuilletError, match="Could not reach"),
    ):
        write_snapshot(q, out=site / "second.json", lakes=["site"], keys=[], locales=[])
    assert not (site / "second.json").exists()


def test_removes_the_temporary_file_when_the_rename_fails(
    site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(src: Any, dst: Any) -> None:
        raise PermissionError("refused")

    monkeypatch.setattr(os, "replace", refuse)
    with client(site, answer) as q, pytest.raises(PermissionError):
        write_snapshot(q, out=site / "snap.json", lakes=["site"], keys=[], locales=[])
    assert [p.name for p in site.iterdir()] == [".quilletrc"]


# --- the loader -----------------------------------------------------------------------------


def test_load_snapshot_returns_the_whole_snapshot() -> None:
    file = FIXTURES / "snapshot.json"
    snapshot = load_snapshot(file, project="handbook", env="prod")
    assert snapshot == json.loads(file.read_text(encoding="utf-8"))
    assert list(snapshot) == ["format", "project", "env", "createdAt", "entries"]
    assert snapshot["createdAt"] == "2026-12-26T00:00:00.000Z"
    entries = cast(dict[str, Any], snapshot["entries"])
    assert sorted(entries) == FOUR
    assert entries["/content/guides/intro?locale=en-US&refs=3"] == DOC


def test_load_snapshot_refuses_a_snapshot_taken_for_another_project() -> None:
    file = FIXTURES / "snapshot.json"
    with pytest.raises(ConfigError) as caught:
        load_snapshot(file, project="other", env="prod")
    assert str(caught.value) == f"The snapshot at {file} is for handbook/prod, not other/prod."


def test_load_snapshot_takes_a_relative_path_from_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigError) as caught:
        load_snapshot("none.json", project="handbook", env="prod")
    assert str(caught.value) == f"The snapshot at {tmp_path / 'none.json'} does not exist."


# --- read back on another origin ------------------------------------------------------------


def written(site: Path, *args: str) -> Path:
    """A snapshot written by the command against `https://cms.example.com`."""
    assert (
        run(site, "--out", "snap.json", *(args or ("--lake", "site", "--key", "guides/intro"))) == 0
    )
    return site / "snap.json"


def test_reads_back_through_a_client_on_another_origin(site: Path) -> None:
    written(site)
    recorder = Recorder(down)
    with client(site, recorder, environ=ELSEWHERE, snapshot="snap.json") as q:
        doc = q.get("guides/intro")
        lake = q.lake("site")
        assert q.status().degraded
    assert str(recorder.calls[0].url) == (
        "http://quillet.internal:8080/d/v1/handbook/prod/content/guides/intro?refs=3"
    )
    assert doc.key == DOC["key"]
    assert doc.content["title"] == DOC["content"]["title"]
    assert lake.fields["done"] == LAKE["fields"]["done"]


@pytest.mark.anyio
async def test_reads_back_through_the_async_client_on_another_origin(site: Path) -> None:
    written(site)
    config = load_config(cwd=site, environ=ELSEWHERE, snapshot="snap.json")

    async def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(unreachable))

    async def no_wait(seconds: float) -> None:
        return None

    async with AsyncQuillet.from_config(config, http_client=http, _sleep=no_wait) as q:
        assert (await q.get("guides/intro")).key == DOC["key"]
    await http.aclose()


def test_answers_a_read_in_a_locale_from_the_entry_for_that_locale(site: Path) -> None:
    written(site, "--key", "guides/intro", "--locale", "uk-UA")
    recorder = Recorder(down)
    with client(site, recorder, environ=ELSEWHERE, snapshot="snap.json") as q:
        assert q.get("guides/intro", locale="uk-UA").key == DOC["key"]
    assert str(recorder.calls[0].url) == (
        "http://quillet.internal:8080/d/v1/handbook/prod/content/guides/intro?locale=uk-UA&refs=3"
    )


def test_a_client_refuses_at_start_a_snapshot_of_another_project(site: Path) -> None:
    written(site)
    with pytest.raises(ConfigError, match="is for handbook/prod, not other/prod"):
        client(site, down, environ=ELSEWHERE, project="other", snapshot="snap.json")
