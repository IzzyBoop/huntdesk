"""Copies of the database, so one bad day can't lose the leads.

A backup is a plain SQLite file that holds everything: news, scores, leads, and settings. Hunt
Desk makes one a day while it runs, and keeps the newest few in the data folder."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

KEEP = 14
EVERY = timedelta(days=1)
CHECK_SECONDS = 3600
PREFIX = "huntdesk-"
SUFFIX = ".sqlite3"
STAMP = "%Y-%m-%d-%H%M%S"


@dataclass(frozen=True)
class Backup:
    path: Path
    made_at: datetime

    @property
    def iso(self) -> str:
        """When it was made, in the format the rest of Hunt Desk stores times in."""
        return self.made_at.strftime("%Y-%m-%dT%H:%M:%SZ")


def folder_for(data_dir: Path) -> Path:
    return data_dir / "backups"


def list_backups(folder: Path) -> list[Backup]:
    """Backups in the folder, newest first. Files that aren't Hunt Desk backups are ignored."""
    if not folder.is_dir():
        return []
    found: list[Backup] = []
    for path in folder.iterdir():
        name = path.name
        if not (name.startswith(PREFIX) and name.endswith(SUFFIX)):
            continue
        try:
            made = datetime.strptime(name[len(PREFIX) : -len(SUFFIX)], STAMP).replace(tzinfo=UTC)
        except ValueError:
            continue
        found.append(Backup(path, made))
    return sorted(found, key=lambda b: b.made_at, reverse=True)


def make_backup(conn: sqlite3.Connection, folder: Path, now: datetime | None = None) -> Backup:
    """Copy the live database into one self-contained file, then drop all but the newest KEEP."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    made = (now or datetime.now(UTC)).replace(microsecond=0)
    path = folder / f"{PREFIX}{made.strftime(STAMP)}{SUFFIX}"
    part = path.with_name(path.name + ".part")
    part.unlink(missing_ok=True)
    target = sqlite3.connect(part)
    try:
        conn.backup(target)
        # The live database uses a write-ahead log; the copy doesn't need one, so it stays a
        # single file that can be moved or opened anywhere.
        target.execute("PRAGMA journal_mode = DELETE")
    finally:
        target.close()
    os.chmod(part, 0o600)
    os.replace(part, path)
    prune(folder, KEEP)
    return Backup(path, made)


def prune(folder: Path, keep: int) -> int:
    """Delete all but the newest `keep` backups. Returns how many were deleted."""
    old = list_backups(folder)[keep:]
    for backup in old:
        backup.path.unlink(missing_ok=True)
    return len(old)


def due(folder: Path, now: datetime | None = None) -> bool:
    backups = list_backups(folder)
    return not backups or (now or datetime.now(UTC)) - backups[0].made_at >= EVERY


async def run_daily(conn: sqlite3.Connection, folder: Path) -> None:
    """Check every hour, and back up when the newest copy is a day old (or there is none)."""
    while True:
        try:
            if due(folder):
                backup = make_backup(conn, folder)
                log.info("Backed up the database (%d KB)", backup.path.stat().st_size // 1024)
        except Exception:
            log.exception("Daily backup failed")
        await asyncio.sleep(CHECK_SECONDS)
