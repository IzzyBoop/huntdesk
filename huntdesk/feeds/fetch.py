"""Fetch enabled feeds and store new articles, without ever storing the same article twice."""

from __future__ import annotations

import asyncio
import calendar
import hashlib
import html
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import feedparser

from huntdesk.db import transaction
from huntdesk.netguard import BlockedAddress, FetchError, FetchResult, SafeFetcher
from huntdesk.urls import canonical_article_url

log = logging.getLogger(__name__)

CONCURRENCY = 8
MAX_FEED_BYTES = 16 * 1024 * 1024
# A feed can add at most this many articles per check, newest first. Some feeds (for example
# Microsoft's security update guide) list thousands of items and would bury everything else.
MAX_NEW_PER_FETCH = 30
# Entries without a date can't be aged, and some feeds date only their newest posts. So on a
# feed's first check undated entries are noted as seen but not stored; on later checks an undated
# entry not seen before really is new, and it's stored with the time it was found.
SUMMARY_CHARS = 1200
DEFAULT_WINDOW_DAYS = 30

_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class FeedRow:
    id: int
    title: str
    xml_url: str
    etag: str | None
    last_modified: str | None
    last_status: str | None = None


@dataclass
class RefreshSummary:
    feeds_checked: int = 0
    feeds_failed: int = 0
    new_articles: int = 0
    errors: list[str] = field(default_factory=list)


def plain_text(fragment: str) -> str:
    """Feed summaries are HTML. Keep only the words."""
    return _SPACE.sub(" ", html.unescape(_TAG.sub(" ", fragment))).strip()


def content_hash(title: str, summary: str) -> str:
    basis = f"{_SPACE.sub(' ', title.lower()).strip()}\n{summary.lower()[:400]}"
    return hashlib.sha256(basis.encode()).hexdigest()


def _published(entry: Any) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed = entry.get(key)
        if parsed:
            return datetime.fromtimestamp(calendar.timegm(parsed), tz=UTC)
    return None


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class _Candidate:
    order: int
    link: str
    canonical: str
    title: str
    author: str | None
    published: datetime
    summary: str
    digest: str


def store_entries(
    conn: sqlite3.Connection,
    feed_id: int,
    entries: list[Any],
    *,
    now: datetime,
    window_days: int = DEFAULT_WINDOW_DAYS,
    first_fetch: bool = False,
    max_new: int = MAX_NEW_PER_FETCH,
) -> int:
    """Insert entries that are recent and not already stored, newest first, up to `max_new`.
    Returns how many were added."""
    cutoff = now - timedelta(days=window_days)
    candidates: list[_Candidate] = []
    passed_over: list[str] = []
    for order, entry in enumerate(entries):
        link = entry.get("link") or ""
        try:
            canonical = canonical_article_url(link)
        except ValueError:
            continue
        dated = _published(entry)
        if dated is None:
            if first_fetch:
                passed_over.append(canonical)
                continue
            published = now
        else:
            published = min(dated, now)
        if published < cutoff:
            continue
        title = plain_text(entry.get("title") or "") or "(untitled)"
        raw_summary = entry.get("summary") or ""
        if not raw_summary and entry.get("content"):
            raw_summary = entry["content"][0].get("value", "")
        summary = plain_text(raw_summary)[:SUMMARY_CHARS]
        candidates.append(
            _Candidate(
                order=order,
                link=link,
                canonical=canonical,
                title=title,
                author=plain_text(entry.get("author") or "") or None,
                published=published,
                summary=summary,
                digest=content_hash(title, summary),
            )
        )
    # Newest first; ties keep the feed's own order (feeds list newest at the top).
    candidates.sort(key=lambda c: (-c.published.timestamp(), c.order))
    added = 0
    with transaction(conn):
        for c in candidates:
            duplicate = conn.execute(
                "SELECT 1 FROM articles WHERE canonical_url = ? OR content_hash = ? "
                "UNION ALL SELECT 1 FROM seen_urls WHERE canonical_url = ?",
                (c.canonical, c.digest, c.canonical),
            ).fetchone()
            if duplicate:
                continue
            if added >= max_new:
                passed_over.append(c.canonical)
                continue
            conn.execute(
                "INSERT INTO articles(feed_id, url, canonical_url, title, author, published_at, "
                "summary, content_hash) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    feed_id,
                    c.link,
                    c.canonical,
                    c.title,
                    c.author,
                    _iso(c.published),
                    c.summary,
                    c.digest,
                ),
            )
            added += 1
        conn.executemany(
            "INSERT OR IGNORE INTO seen_urls(canonical_url, feed_id) VALUES(?, ?)",
            [(url, feed_id) for url in passed_over],
        )
    return added


def unreadable_feed_message(result: FetchResult, requested_url: str) -> str:
    """Explain, in plain words, why a feed address didn't give us a feed."""
    content_type = result.headers.get("content-type", "").lower()
    if "json" in content_type and b"jsonfeed.org" in result.body[:400]:
        return "This is a JSON Feed, which Hunt Desk can't read yet."
    if "html" in content_type or result.body.lstrip()[:15].lower().startswith(
        (b"<!doctype html", b"<html")
    ):
        moved_to = urlsplit(result.url).hostname or ""
        if moved_to and moved_to != urlsplit(requested_url).hostname:
            return (
                f"This address now sends you to a web page on {moved_to}, not a feed. "
                "The feed has probably moved or been retired."
            )
        return "This address shows a web page, not a feed. The feed may have moved."
    return "The feed couldn't be read."


def _record_status(
    conn: sqlite3.Connection,
    feed_id: int,
    *,
    status: str,
    error: str | None,
    etag: str | None = None,
    last_modified: str | None = None,
    keep_validators: bool = True,
) -> None:
    if keep_validators:
        conn.execute(
            "UPDATE feeds SET last_fetch_at = ?, last_status = ?, last_error = ? WHERE id = ?",
            (_iso(datetime.now(UTC)), status, error, feed_id),
        )
    else:
        conn.execute(
            "UPDATE feeds SET last_fetch_at = ?, last_status = ?, last_error = ?, etag = ?, "
            "last_modified = ? WHERE id = ?",
            (_iso(datetime.now(UTC)), status, error, etag, last_modified, feed_id),
        )


async def refresh_feed(
    conn: sqlite3.Connection, fetcher: SafeFetcher, feed: FeedRow, *, window_days: int
) -> int:
    headers: dict[str, str] = {"Accept": "application/rss+xml, application/atom+xml, */*;q=0.5"}
    if feed.etag:
        headers["If-None-Match"] = feed.etag
    if feed.last_modified:
        headers["If-Modified-Since"] = feed.last_modified
    result = await fetcher.get(feed.xml_url, headers=headers, max_bytes=MAX_FEED_BYTES)
    if result.status == 304:
        _record_status(conn, feed.id, status="unchanged", error=None)
        return 0
    if result.status >= 400:
        raise FetchError(f"The feed answered with HTTP {result.status}.")
    parsed = await asyncio.to_thread(feedparser.parse, result.body)
    if not parsed.entries and (parsed.bozo or not parsed.feed):
        raise FetchError(unreadable_feed_message(result, feed.xml_url))
    added = store_entries(
        conn,
        feed.id,
        list(parsed.entries),
        now=datetime.now(UTC),
        window_days=window_days,
        first_fetch=feed.last_status is None,
    )
    _record_status(
        conn,
        feed.id,
        status="ok",
        error=None,
        etag=result.headers.get("etag"),
        last_modified=result.headers.get("last-modified"),
        keep_validators=False,
    )
    return added


async def refresh_all(
    conn: sqlite3.Connection,
    fetcher: SafeFetcher,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    feed_ids: list[int] | None = None,
) -> RefreshSummary:
    query = (
        "SELECT id, title, xml_url, etag, last_modified, last_status FROM feeds WHERE enabled = 1"
    )
    params: tuple[Any, ...] = ()
    if feed_ids:
        query += f" AND id IN ({','.join('?' * len(feed_ids))})"
        params = tuple(feed_ids)
    feeds = [FeedRow(**dict(row)) for row in conn.execute(query, params).fetchall()]
    summary = RefreshSummary()
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(feed: FeedRow) -> None:
        async with gate:
            summary.feeds_checked += 1
            try:
                # Await first, then add: `total += await x` reads `total` before awaiting, so
                # feeds finishing at the same time would overwrite each other's counts.
                added = await refresh_feed(conn, fetcher, feed, window_days=window_days)
                summary.new_articles += added
            except (FetchError, BlockedAddress) as exc:
                summary.feeds_failed += 1
                summary.errors.append(f"{feed.title}: {exc}")
                _record_status(conn, feed.id, status="error", error=str(exc))
            except Exception as exc:  # one broken feed must not stop the others
                log.exception("Unexpected error refreshing feed %s", feed.id)
                summary.feeds_failed += 1
                _record_status(conn, feed.id, status="error", error="Unexpected error.")
                summary.errors.append(f"{feed.title}: {type(exc).__name__}")

    await asyncio.gather(*(one(feed) for feed in feeds))
    return summary
