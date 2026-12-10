"""Where Hunt Desk keeps its data, and a few fixed limits."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from huntdesk.data_move import copy_old_data

DEFAULT_PORT = 8742
HOST = "127.0.0.1"
# Where early versions kept their data: `data/` in the project folder.
OLD_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@dataclass(frozen=True)
class Config:
    data_dir: Path
    # When set, every outbound HTTP request is answered from files in this folder
    # instead of the network. Used by the end-to-end tests so they never go online.
    fixture_dir: Path | None
    run_scheduler: bool
    # Use the built-in fake instead of Claude (tests only).
    fake_ai: bool = False
    # Set when this start copied the data out of the old project folder.
    moved_from: Path | None = None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "huntdesk.sqlite3"

    @property
    def log_path(self) -> Path:
        return self.data_dir / "huntdesk.log"


def default_data_dir(home: Path, platform: str, env: Mapping[str, str]) -> Path:
    """The usual per-user place for app data on each system."""
    if platform == "darwin":
        return home / "Library" / "Application Support" / "Hunt Desk"
    if platform.startswith("win"):
        local = env.get("LOCALAPPDATA")
        return (Path(local) if local else home / "AppData" / "Local") / "Hunt Desk"
    xdg = env.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else home / ".local" / "share"
    return base / "huntdesk"


def load_config(
    env: Mapping[str, str] = os.environ,
    home: Path | None = None,
    platform: str = sys.platform,
    old_data_dir: Path = OLD_DATA_DIR,
) -> Config:
    moved_from = None
    chosen = env.get("HUNTDESK_DATA")
    if chosen:
        data_dir = Path(chosen).expanduser()
    else:
        data_dir = default_data_dir(home or Path.home(), platform, env)
        if copy_old_data(old_data_dir, data_dir):
            moved_from = old_data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(data_dir, 0o700)
    fixtures = env.get("HUNTDESK_TEST_FIXTURES")
    return Config(
        data_dir=data_dir,
        fixture_dir=Path(fixtures) if fixtures else None,
        run_scheduler=env.get("HUNTDESK_NO_SCHEDULER") != "1",
        fake_ai=env.get("HUNTDESK_FAKE_AI") == "1",
        moved_from=moved_from,
    )
