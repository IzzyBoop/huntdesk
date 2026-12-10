"""Scores new articles with Claude Haiku, in small batches, in the background."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

from huntdesk.ai import ledger
from huntdesk.ai.client import AIClient, AIUnavailable, ArticleForTriage, TriageResponse
from huntdesk.ai.pricing import TRIAGE_MODEL
from huntdesk.ai.schemas import TriageItem
from huntdesk.db import transaction
from huntdesk.settings import load_settings

log = logging.getLogger(__name__)

BATCH_SIZE = 10
CONCURRENCY = 3


@dataclass
class TriageState:
    running: bool = False
    total: int = 0
    done: int = 0
    scored: int = 0
    declined: int = 0
    finished_at: datetime | None = None
    message: str = ""


def pending_articles(conn: sqlite3.Connection, limit: int = 2000) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT a.id, a.title, a.summary, f.title AS feed_title FROM articles a "
        "JOIN feeds f ON f.id = a.feed_id LEFT JOIN triage t ON t.article_id = a.id "
        "WHERE t.article_id IS NULL AND a.dismissed = 0 "
        "ORDER BY a.published_at DESC LIMIT ?",
        (limit,),
    ).fetchall()


def save_items(
    conn: sqlite3.Connection, ref_to_article: dict[int, int], items: list[TriageItem]
) -> int:
    with transaction(conn):
        for item in items:
            conn.execute(
                "INSERT OR REPLACE INTO triage(article_id, status, score, why, huntable, has_iocs, "
                "platforms, names, techniques, model) VALUES(?, 'scored', ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ref_to_article[item.ref],
                    item.score,
                    item.why,
                    int(item.huntable),
                    int(item.has_iocs),
                    json.dumps(item.platforms),
                    json.dumps(item.names),
                    json.dumps(item.techniques),
                    TRIAGE_MODEL,
                ),
            )
    return len(items)


def mark_declined(conn: sqlite3.Connection, article_id: int) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO triage(article_id, status, model) VALUES(?, 'declined', ?)",
        (article_id, TRIAGE_MODEL),
    )


class TriageRunner:
    def __init__(self, conn: sqlite3.Connection, ai: AIClient | None) -> None:
        self._conn = conn
        self._ai = ai
        self.state = TriageState()
        self._task: asyncio.Task[None] | None = None

    @property
    def available(self) -> bool:
        return self._ai is not None

    def use(self, ai: AIClient | None) -> None:
        """Switch to another Claude client, after the user changes their key. Only call this
        while nothing is running."""
        self._ai = ai

    def start(self) -> bool:
        if self.state.running or self._ai is None:
            return False
        self.state = TriageState(running=True)
        self._task = asyncio.create_task(self._run())
        return True

    async def wait(self) -> None:
        if self._task:
            await self._task

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        try:
            await self._score_pending()
        except (AIUnavailable, ledger.SpendLimitReached) as exc:
            self.state.message = str(exc)
        except Exception:
            log.exception("Scoring stopped unexpectedly")
            self.state.message = "Scoring stopped unexpectedly. Details are in the log."
        finally:
            self.state.running = False
            self.state.finished_at = datetime.now(UTC)

    async def _score_pending(self) -> None:
        assert self._ai is not None
        rows = pending_articles(self._conn)
        self.state.total = len(rows)
        if not rows:
            self.state.message = "Every article is already scored."
            return
        settings = load_settings(self._conn)
        batches = [rows[i : i + BATCH_SIZE] for i in range(0, len(rows), BATCH_SIZE)]
        gate = asyncio.Semaphore(CONCURRENCY)

        async def run_batch(batch: list[sqlite3.Row]) -> None:
            async with gate:
                ledger.check_budget(self._conn, settings.daily_cap_usd)
                await self._score_batch(batch, settings.profile, settings.daily_cap_usd)
                self.state.done += len(batch)

        results = await asyncio.gather(*(run_batch(b) for b in batches), return_exceptions=True)
        problems = [r for r in results if isinstance(r, BaseException)]
        scored, declined = self.state.scored, self.state.declined
        noun = "article" if scored == 1 else "articles"
        self.state.message = f"Scored {scored} {noun}."
        if declined:
            self.state.message += f" Claude declined to score {declined}."
        missed = self.state.done - scored - declined
        if missed > 0 and not problems:
            self.state.message += f" {missed} came back without a score and will be retried."
        if problems:
            first = problems[0]
            if isinstance(first, (AIUnavailable, ledger.SpendLimitReached)):
                self.state.message += f" {first}"
            else:
                log.error("Scoring batch failed", exc_info=first)
                self.state.message += " Some batches failed; they'll be retried next time."

    async def _score_batch(self, batch: list[sqlite3.Row], profile: str, cap: float) -> None:
        """Score one batch. If Claude declines a batch, score its articles one at a time so one
        article can't block the rest."""
        assert self._ai is not None
        articles = [
            ArticleForTriage(
                ref=i + 1, feed=r["feed_title"], title=r["title"], summary=r["summary"]
            )
            for i, r in enumerate(batch)
        ]
        ref_to_article = {i + 1: r["id"] for i, r in enumerate(batch)}
        response = await self._ai.triage(articles, profile)
        self._record(response)
        if not response.refused:
            self.state.scored += save_items(self._conn, ref_to_article, response.items)
            return
        if len(batch) == 1:
            mark_declined(self._conn, batch[0]["id"])
            self.state.declined += 1
            return
        for row in batch:
            ledger.check_budget(self._conn, cap)
            await self._score_batch([row], profile, cap)

    def _record(self, response: TriageResponse) -> None:
        for usage in response.usage:
            ledger.record(self._conn, "triage", usage)
