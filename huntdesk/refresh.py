"""Runs feed refreshes one at a time, in the background, and remembers how the last one went."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from huntdesk.db import get_setting
from huntdesk.feeds.fetch import DEFAULT_WINDOW_DAYS, RefreshSummary, refresh_all
from huntdesk.netguard import SafeFetcher

log = logging.getLogger(__name__)

DEFAULT_INTERVAL_MINUTES = 60


@dataclass
class RefreshState:
    running: bool = False
    started_at: datetime | None = None
    finished_at: datetime | None = None
    last: RefreshSummary | None = None


class RefreshManager:
    def __init__(
        self,
        conn: sqlite3.Connection,
        fetcher: SafeFetcher,
        after: Callable[[RefreshSummary], None] | None = None,
    ) -> None:
        """`after` runs when a refresh finishes (used to start scoring new articles)."""
        self._conn = conn
        self._fetcher = fetcher
        self._after = after
        self.state = RefreshState()
        self._task: asyncio.Task[None] | None = None
        self._timer: asyncio.Task[None] | None = None

    def start(self, feed_ids: list[int] | None = None) -> bool:
        """Start a refresh (of every feed, or just these) unless one is already running.
        Returns True if one was started."""
        if self.state.running:
            return False
        self.state.running = True
        self.state.started_at = datetime.now(UTC)
        self._task = asyncio.create_task(self._run(feed_ids))
        return True

    async def wait(self) -> None:
        if self._task:
            await self._task

    async def _run(self, feed_ids: list[int] | None = None) -> None:
        try:
            window = int(get_setting(self._conn, "window_days", str(DEFAULT_WINDOW_DAYS)))
            self.state.last = await refresh_all(
                self._conn, self._fetcher, window_days=window, feed_ids=feed_ids
            )
        except Exception:
            log.exception("Feed refresh failed")
            self.state.last = RefreshSummary(errors=["The refresh stopped unexpectedly."])
        finally:
            self.state.running = False
            self.state.finished_at = datetime.now(UTC)
        if self._after and self.state.last is not None:
            try:
                self._after(self.state.last)
            except Exception:
                log.exception("Post-refresh step failed")

    def start_timer(self) -> None:
        self._timer = asyncio.create_task(self._tick())

    async def _tick(self) -> None:
        while True:
            self.start()
            minutes = int(get_setting(self._conn, "refresh_minutes", str(DEFAULT_INTERVAL_MINUTES)))
            await asyncio.sleep(max(minutes, 5) * 60)

    async def stop(self) -> None:
        for task in (self._timer, self._task):
            if task and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
