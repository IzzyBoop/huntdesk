"""One-time move of the data folder out of the project folder.

Early versions kept their data in `data/` next to the code. Hunt Desk now keeps it in the
usual per-user place for app data. On the first start after the change, everything in the old
folder is copied across, checked, and only then put in place. The old folder is never changed,
so nothing is lost if anything goes wrong."""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)

DB_NAME = "huntdesk.sqlite3"


class DataMoveFailed(RuntimeError):
    """The copy failed. The old folder still has everything."""


def copy_old_data(old: Path, new: Path) -> bool:
    """Copy the old data folder into `new` if `new` has no data yet. True when it copied."""
    if not (old / DB_NAME).is_file():
        return False
    if new.exists() and any(new.iterdir()):
        return False
    new.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".huntdesk-moving-", dir=new.parent))
    try:
        for item in old.iterdir():
            if item.name.startswith(DB_NAME) or item.is_symlink():
                continue  # The database and its side files are copied below as one file.
            if item.is_dir():
                shutil.copytree(item, staging / item.name)
            elif item.is_file():
                shutil.copy2(item, staging / item.name)
        _copy_database(old / DB_NAME, staging / DB_NAME)
        os.chmod(staging, 0o700)
        if new.exists():
            new.rmdir()  # Empty, checked above.
        os.replace(staging, new)
    except (OSError, sqlite3.Error) as exc:
        shutil.rmtree(staging, ignore_errors=True)
        raise DataMoveFailed(
            f"Hunt Desk couldn't copy your data to {new}: {exc}\n"
            f"Nothing was lost: your data is still in {old}. To keep using it there, start "
            f"Hunt Desk with HUNTDESK_DATA={old}"
        ) from exc
    log.info("Copied the data folder out of the project folder.")
    return True


def _copy_database(source: Path, target: Path) -> None:
    """A consistent copy that includes anything still in the write-ahead log, then a check."""
    src = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
            (result,) = dst.execute("PRAGMA integrity_check").fetchone()
            if result != "ok":
                raise sqlite3.DatabaseError(f"the copy failed its check ({result})")
            want = src.execute("PRAGMA user_version").fetchone()
            got = dst.execute("PRAGMA user_version").fetchone()
            if want != got:
                raise sqlite3.DatabaseError("the copy has a different schema version")
        finally:
            dst.close()
    finally:
        src.close()
    os.chmod(target, 0o600)
