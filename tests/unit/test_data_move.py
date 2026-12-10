from __future__ import annotations

import sqlite3
import stat
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from huntdesk import data_move
from huntdesk.app import create_app
from huntdesk.config import default_data_dir, load_config
from huntdesk.data_move import DataMoveFailed, copy_old_data
from huntdesk.db import connect, migrate
from tests.conftest import SAME_ORIGIN

ROOT = Path(__file__).resolve().parents[2]
TEST_ENV = {"HUNTDESK_NO_SCHEDULER": "1", "HUNTDESK_FAKE_AI": "1"}


@pytest.fixture
def old(tmp_path: Path) -> Iterator[Path]:
    """An old in-project data folder, with the app's connection still open, so the newest
    rows are only in the write-ahead log, as they are while Hunt Desk runs."""
    folder = tmp_path / "project" / "data"
    folder.mkdir(parents=True, mode=0o700)
    conn = connect(folder / "huntdesk.sqlite3")
    migrate(conn)
    conn.execute("PRAGMA wal_autocheckpoint = 0")
    conn.execute(
        "INSERT INTO feeds(title, xml_url, folder) VALUES('My Feed', 'https://f.example/x', 'B')"
    )
    conn.commit()
    (folder / "huntdesk.log").write_text("a log line\n")
    (folder / "backups").mkdir(mode=0o700)
    (folder / "backups" / "huntdesk-2026-12-09-014039.sqlite3").write_bytes(b"backup")
    yield folder
    conn.close()


def _snapshot(folder: Path) -> dict[str, bytes]:
    # Every file except the -shm index, which SQLite updates whenever anything reads the
    # database. It holds no data and is rebuilt from the database and log when needed.
    return {
        str(p.relative_to(folder)): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file() and not p.name.endswith("-shm")
    }


def _feed_titles(db: Path) -> list[str]:
    conn = sqlite3.connect(db)
    try:
        return [r[0] for r in conn.execute("SELECT title FROM feeds")]
    finally:
        conn.close()


def test_the_old_data_folder_is_copied_whole_and_left_alone(old: Path, tmp_path: Path) -> None:
    before = _snapshot(old)
    new = tmp_path / "home" / "Hunt Desk"

    assert copy_old_data(old, new)

    # Rows still in the write-ahead log came across too.
    assert _feed_titles(new / "huntdesk.sqlite3") == ["My Feed"]
    assert (new / "huntdesk.log").read_text() == "a log line\n"
    assert (new / "backups" / "huntdesk-2026-12-09-014039.sqlite3").read_bytes() == b"backup"
    assert not (new / "huntdesk.sqlite3-wal").exists()
    assert stat.S_IMODE(new.stat().st_mode) == 0o700
    assert stat.S_IMODE((new / "huntdesk.sqlite3").stat().st_mode) == 0o600
    # Nothing half-copied is left beside it, and the old folder is exactly as it was.
    assert [p.name for p in new.parent.iterdir()] == ["Hunt Desk"]
    assert _snapshot(old) == before


def test_an_empty_new_folder_is_filled(old: Path, tmp_path: Path) -> None:
    new = tmp_path / "Hunt Desk"
    new.mkdir()
    assert copy_old_data(old, new)
    assert _feed_titles(new / "huntdesk.sqlite3") == ["My Feed"]


def test_data_already_in_the_new_folder_is_never_overwritten(old: Path, tmp_path: Path) -> None:
    new = tmp_path / "Hunt Desk"
    new.mkdir()
    (new / "huntdesk.sqlite3").write_bytes(b"newer data")
    assert not copy_old_data(old, new)
    assert (new / "huntdesk.sqlite3").read_bytes() == b"newer data"


def test_nothing_happens_without_an_old_database(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    assert not copy_old_data(tmp_path / "data", tmp_path / "Hunt Desk")
    assert not copy_old_data(tmp_path / "missing", tmp_path / "Hunt Desk")
    assert not (tmp_path / "Hunt Desk").exists()


def test_a_failed_copy_leaves_nothing_behind_and_says_where_the_data_is(
    old: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(source: Path, target: Path) -> None:
        raise sqlite3.DatabaseError("disk full")

    monkeypatch.setattr(data_move, "_copy_database", broken)
    new = tmp_path / "home" / "Hunt Desk"
    with pytest.raises(DataMoveFailed) as failed:
        copy_old_data(old, new)
    assert str(old) in str(failed.value)
    assert "disk full" in str(failed.value)
    assert list(new.parent.iterdir()) == []
    assert _feed_titles(old / "huntdesk.sqlite3") == ["My Feed"]


def test_the_app_starts_on_the_copied_data(old: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    config = load_config(env=TEST_ENV, home=home, platform="darwin", old_data_dir=old)
    assert config.data_dir == home / "Library" / "Application Support" / "Hunt Desk"
    assert config.moved_from == old
    with TestClient(create_app(config), headers=SAME_ORIGIN) as client:
        assert "My Feed" in client.get("/feeds").text

    # The next start uses the new folder and copies nothing.
    again = load_config(env=TEST_ENV, home=home, platform="darwin", old_data_dir=old)
    assert again.data_dir == config.data_dir
    assert again.moved_from is None


def test_huntdesk_data_still_chooses_the_folder(old: Path, tmp_path: Path) -> None:
    chosen = tmp_path / "elsewhere"
    env = {**TEST_ENV, "HUNTDESK_DATA": str(chosen)}
    config = load_config(env=env, home=tmp_path / "home", platform="darwin", old_data_dir=old)
    assert config.data_dir == chosen
    assert config.moved_from is None
    assert not (tmp_path / "home").exists()


def test_a_fresh_install_starts_with_an_empty_private_folder(tmp_path: Path) -> None:
    config = load_config(
        env=TEST_ENV, home=tmp_path, platform="linux", old_data_dir=tmp_path / "none"
    )
    assert config.data_dir == tmp_path / ".local" / "share" / "huntdesk"
    assert stat.S_IMODE(config.data_dir.stat().st_mode) == 0o700
    assert config.moved_from is None


@pytest.mark.parametrize(
    ("platform", "env", "expected"),
    [
        ("darwin", {}, "/h/Library/Application Support/Hunt Desk"),
        ("win32", {"LOCALAPPDATA": "/h/AppData/Local"}, "/h/AppData/Local/Hunt Desk"),
        ("win32", {}, "/h/AppData/Local/Hunt Desk"),
        ("linux", {"XDG_DATA_HOME": "/xdg"}, "/xdg/huntdesk"),
        ("linux", {"XDG_DATA_HOME": "relative"}, "/h/.local/share/huntdesk"),
        ("linux", {}, "/h/.local/share/huntdesk"),
    ],
)
def test_each_system_uses_its_usual_place(
    platform: str, env: dict[str, str], expected: str
) -> None:
    assert default_data_dir(Path("/h"), platform, env) == Path(expected)


def test_a_data_folder_can_never_ship_in_the_package() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    included = config["tool"]["setuptools"]["package-data"]["huntdesk"]
    assert not [pattern for pattern in included if pattern.split("/")[0] == "data"]
    # The XQL field list the app reads at run time is included.
    assert "reference/*" in included
