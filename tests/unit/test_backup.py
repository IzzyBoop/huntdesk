from __future__ import annotations

import asyncio
import sqlite3
import stat
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from huntdesk import backup
from huntdesk.app import create_app
from huntdesk.config import Config
from huntdesk.db import connect, migrate
from tests.conftest import FIXTURES, SAME_ORIGIN

NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = connect(tmp_path / "huntdesk.sqlite3")
    migrate(c)
    c.execute("INSERT INTO settings (key, value) VALUES ('profile', 'macOS fleet')")
    yield c
    c.close()


def test_backup_is_a_complete_private_single_file(conn: sqlite3.Connection, tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    made = backup.make_backup(conn, folder, NOW)
    assert made.path.name == "huntdesk-2026-12-08-120000.sqlite3"
    assert stat.S_IMODE(made.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert sorted(p.name for p in folder.iterdir()) == [made.path.name]  # no -wal, no .part

    copy = sqlite3.connect(made.path)
    try:
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        row = copy.execute("SELECT value FROM settings WHERE key = 'profile'").fetchone()
        assert row[0] == "macOS fleet"
    finally:
        copy.close()


def test_backup_includes_writes_not_yet_checkpointed(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    conn.execute("UPDATE settings SET value = 'changed just now' WHERE key = 'profile'")
    made = backup.make_backup(conn, tmp_path / "backups", NOW)
    copy = sqlite3.connect(made.path)
    try:
        row = copy.execute("SELECT value FROM settings WHERE key = 'profile'").fetchone()
        assert row[0] == "changed just now"
    finally:
        copy.close()


def test_only_the_newest_copies_are_kept(conn: sqlite3.Connection, tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    folder.mkdir()
    (folder / "notes.txt").write_text("not a backup")
    (folder / "huntdesk-not-a-date.sqlite3").write_text("not a backup either")
    for day in range(backup.KEEP + 3):
        backup.make_backup(conn, folder, NOW + timedelta(days=day))

    kept = backup.list_backups(folder)
    assert len(kept) == backup.KEEP
    assert kept[0].made_at == NOW + timedelta(days=backup.KEEP + 2)  # newest first
    assert kept[-1].made_at == NOW + timedelta(days=3)
    # Files Hunt Desk didn't make are left alone.
    assert (folder / "notes.txt").exists()
    assert (folder / "huntdesk-not-a-date.sqlite3").exists()


def test_a_backup_is_due_once_a_day(conn: sqlite3.Connection, tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    assert backup.due(folder, NOW)
    backup.make_backup(conn, folder, NOW)
    assert not backup.due(folder, NOW + timedelta(hours=23))
    assert backup.due(folder, NOW + timedelta(days=1))


def test_daily_loop_backs_up_at_start_and_keeps_going_after_a_failure(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "backups"
    calls: list[int] = []
    real = backup.make_backup

    def flaky(c: sqlite3.Connection, f: Path, now: datetime | None = None) -> backup.Backup:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")
        return real(c, f, now)

    monkeypatch.setattr(backup, "make_backup", flaky)
    monkeypatch.setattr(backup, "CHECK_SECONDS", 0.01)

    async def run() -> None:
        task = asyncio.create_task(backup.run_daily(conn, folder))
        for _ in range(200):
            if backup.list_backups(folder):
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(calls) == 2  # the first try failed, the next check worked, then none was due
    assert len(backup.list_backups(folder)) == 1


def test_settings_shows_backups_and_backs_up_on_request(tmp_path: Path) -> None:
    config = Config(data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False)
    with TestClient(create_app(config), headers=SAME_ORIGIN) as client:
        page = client.get("/settings").text
        assert "No backups yet." in page
        assert "An exported hunt package is different" in page
        # Said the same way on every computer, not only a Mac.
        assert "on the same disk as Hunt Desk, so your computer\u2019s own backup" in page
        assert "Mac" not in page.split('id="backup-title"')[1].split("</section>")[0]
        assert "“Restoring a backup” in Hunt Desk\u2019s guide (<code>docs/GUIDE.md</code>)" in page

        response = client.post("/settings/backup", follow_redirects=False)
        assert response.status_code == 303
        assert "Backed+up." in response.headers["location"]

        page = client.get("/settings").text
        assert "Last backup: <time" in page
        assert "1 copy kept." in page
        assert len(backup.list_backups(backup.folder_for(tmp_path))) == 1
