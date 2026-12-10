"""User settings with their defaults and limits, stored in the settings table."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import ClassVar

from huntdesk.db import get_setting, set_setting, transaction


@dataclass(frozen=True)
class Settings:
    profile: str = ""
    auto_triage: bool = True
    refresh_minutes: int = 60
    window_days: int = 30
    # A low start, so a new install can't run up a big bill before its owner looks at Settings.
    daily_cap_usd: float = 2.0

    LIMITS: ClassVar[dict[str, tuple[float, float]]] = {
        "refresh_minutes": (15, 1440),
        "window_days": (1, 365),
        "daily_cap_usd": (0.0, 500.0),
    }


PROFILE_MAX_CHARS = 4000


def load_settings(conn: sqlite3.Connection) -> Settings:
    d = Settings()
    return Settings(
        profile=get_setting(conn, "profile", d.profile),
        auto_triage=get_setting(conn, "auto_triage", "1" if d.auto_triage else "0") == "1",
        refresh_minutes=int(get_setting(conn, "refresh_minutes", str(d.refresh_minutes))),
        window_days=int(get_setting(conn, "window_days", str(d.window_days))),
        daily_cap_usd=float(get_setting(conn, "daily_cap_usd", str(d.daily_cap_usd))),
    )


def _clamp(name: str, value: float) -> float:
    low, high = Settings.LIMITS[name]
    return max(low, min(high, value))


def save_settings(conn: sqlite3.Connection, s: Settings) -> Settings:
    clean = Settings(
        profile=s.profile.strip()[:PROFILE_MAX_CHARS],
        auto_triage=s.auto_triage,
        refresh_minutes=int(_clamp("refresh_minutes", s.refresh_minutes)),
        window_days=int(_clamp("window_days", s.window_days)),
        daily_cap_usd=round(_clamp("daily_cap_usd", s.daily_cap_usd), 2),
    )
    with transaction(conn):
        set_setting(conn, "profile", clean.profile)
        set_setting(conn, "auto_triage", "1" if clean.auto_triage else "0")
        set_setting(conn, "refresh_minutes", str(clean.refresh_minutes))
        set_setting(conn, "window_days", str(clean.window_days))
        set_setting(conn, "daily_cap_usd", str(clean.daily_cap_usd))
    return clean
