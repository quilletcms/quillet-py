import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "api_sync.py"


def test_a_missing_source_is_one_line_and_exit_1(tmp_path: Path) -> None:
    missing = tmp_path / "nope" / "openapi.json"
    done = subprocess.run(
        [sys.executable, str(SCRIPT), str(missing)], cwd=tmp_path, capture_output=True, text=True
    )
    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr.splitlines() == [f"{missing} does not exist"]


def test_writes_to_the_repository_root_from_any_directory(tmp_path: Path) -> None:
    # The source is a copy of the repository's own file, so the content cannot change,
    # and a script that wrote relative to the working directory would write into `work`.
    target = SCRIPT.parent.parent / "openapi.json"
    before = target.read_bytes()
    source = tmp_path / "openapi.json"
    source.write_bytes(before)
    work = tmp_path / "work"
    work.mkdir()
    done = subprocess.run(
        [sys.executable, str(SCRIPT), str(source)], cwd=work, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    assert list(work.iterdir()) == []
    assert target.read_bytes() == before
