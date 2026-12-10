"""Add one feed by its address, as an alternative to importing a whole OPML file.

The address is fetched (through the network guard) to check it really is a feed and to get its
title. A web page that links to its feed works too: the feed it names is used instead. A feed
that's already here is never added twice, whether it's the same address written differently or
the same feed (same site and title) at another address."""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import feedparser

from huntdesk.feeds.fetch import MAX_FEED_BYTES, unreadable_feed_message
from huntdesk.netguard import BlockedAddress, FetchError, FetchResult, SafeFetcher
from huntdesk.urls import canonical_article_url, normalize_feed_url

FOLDER = "Added by hand"
MAX_NAME = 200
FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/feed+xml")
ACCEPT = {"Accept": "application/rss+xml, application/atom+xml, text/html;q=0.8, */*;q=0.5"}


class AddFeedError(ValueError):
    """The address couldn't be added; the message says why, in plain words."""


@dataclass(frozen=True)
class AddResult:
    feed_id: int
    title: str
    added: bool  # False when the feed was already here


class _FeedLinks(HTMLParser):
    """Collects <link rel="alternate" type="application/rss+xml" href="..."> from a page."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "link":
            return
        values = {k.lower(): (v or "") for k, v in attrs}
        rel = values.get("rel", "").lower().split()
        is_feed = values.get("type", "").lower() in FEED_TYPES
        if "alternate" in rel and is_feed and values.get("href"):
            self.found.append(values["href"].strip())


def discover_feed(html: bytes, page_url: str) -> str | None:
    """The first feed a web page says it has, as a full address, or None."""
    parser = _FeedLinks()
    try:
        parser.feed(html[:500_000].decode("utf-8", errors="replace"))
    except Exception:  # a broken page just means no feed found
        return None
    for href in parser.found:
        url = urljoin(page_url, href)
        if urlsplit(url).scheme in {"http", "https"}:
            return url
    return None


def _same_address(conn: sqlite3.Connection, *urls: str) -> sqlite3.Row | None:
    wanted = set()
    for url in urls:
        try:
            wanted.add(canonical_article_url(url))
        except ValueError:
            continue
    rows: list[sqlite3.Row] = conn.execute("SELECT id, title, xml_url FROM feeds").fetchall()
    for row in rows:
        try:
            if canonical_article_url(row["xml_url"]) in wanted:
                return row
        except ValueError:
            continue
    return None


def _same_feed(conn: sqlite3.Connection, site: str, title: str) -> sqlite3.Row | None:
    """A feed with the same site and title: the same feed under another address."""
    if not site or not title:
        return None
    try:
        site_key = canonical_article_url(site)
    except ValueError:
        return None
    rows: list[sqlite3.Row] = conn.execute("SELECT id, title, html_url FROM feeds").fetchall()
    for row in rows:
        if not row["html_url"] or row["title"].strip().lower() != title.strip().lower():
            continue
        try:
            if canonical_article_url(row["html_url"]) == site_key:
                return row
        except ValueError:
            continue
    return None


async def _fetch(fetcher: SafeFetcher, url: str) -> FetchResult:
    try:
        result = await fetcher.get(url, headers=ACCEPT, max_bytes=MAX_FEED_BYTES)
    except (FetchError, BlockedAddress) as exc:
        raise AddFeedError(str(exc)) from exc
    if result.status >= 400:
        raise AddFeedError(f"That address answered with an error (HTTP {result.status}).")
    return result


def _is_feed(parsed: feedparser.FeedParserDict) -> bool:
    return bool(parsed.entries) or (not parsed.bozo and bool(parsed.feed.get("title")))


async def add_feed(
    conn: sqlite3.Connection, fetcher: SafeFetcher, url: str, name: str = ""
) -> AddResult:
    """Check the address is a feed and add it (switched on). Raises AddFeedError if it can't."""
    if not url.strip():
        raise AddFeedError("Paste the feed's address first.")
    try:
        address = normalize_feed_url(url)
    except ValueError as exc:
        raise AddFeedError(str(exc)) from exc
    name = " ".join(name.split())[:MAX_NAME]

    known = _same_address(conn, address)
    if known is not None:
        return AddResult(int(known["id"]), known["title"], False)

    result = await _fetch(fetcher, address)
    parsed = await asyncio.to_thread(feedparser.parse, result.body)
    if not _is_feed(parsed):
        # Maybe it's the site's home page, which names its feed.
        found = discover_feed(result.body, result.url)
        if found is None:
            message = unreadable_feed_message(result, address)
            if message.startswith("This address shows a web page"):
                message = (
                    "That's a web page, and it doesn't say where its feed is. Look on the site "
                    "for an RSS or Atom link and paste that instead."
                )
            raise AddFeedError(message)
        address = normalize_feed_url(found)
        known = _same_address(conn, address)
        if known is not None:
            return AddResult(int(known["id"]), known["title"], False)
        result = await _fetch(fetcher, address)
        parsed = await asyncio.to_thread(feedparser.parse, result.body)
        if not _is_feed(parsed):
            raise AddFeedError(unreadable_feed_message(result, address))

    known = _same_address(conn, result.url)
    feed_title = " ".join(str(parsed.feed.get("title", "")).split())
    site = str(parsed.feed.get("link", "") or "")
    if known is None:
        known = _same_feed(conn, site, feed_title)
    if known is not None:
        return AddResult(int(known["id"]), known["title"], False)

    title = name or feed_title or (urlsplit(address).hostname or address)
    cursor = conn.execute(
        "INSERT INTO feeds(title, xml_url, html_url, folder, enabled) VALUES(?, ?, ?, ?, 1)",
        (title[:MAX_NAME], address, site or None, FOLDER),
    )
    return AddResult(int(cursor.lastrowid or 0), title, True)
