from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import feedparser
import httpx

from huntdesk.feeds.fetch import (
    plain_text,
    refresh_all,
    store_entries,
    unreadable_feed_message,
)
from huntdesk.netguard import FetchResult, SafeFetcher
from tests.conftest import FIXTURES, import_blogs

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
WEB = FIXTURES / "web"


def _feed_id(conn, title: str) -> int:
    return conn.execute("SELECT id FROM feeds WHERE title = ?", (title,)).fetchone()["id"]


def _entries(path: str) -> list:
    return list(feedparser.parse((WEB / path).read_bytes()).entries)


def test_entries_are_stored_once_even_when_syndicated(conn, opml_bytes) -> None:
    import_blogs(conn, opml_bytes)
    research = _feed_id(conn, "Example Threat Research")
    atom = _feed_id(conn, "Example Atom Blog")
    assert store_entries(conn, research, _entries("feeds.example.com/research.xml"), now=NOW) == 3
    # The Atom feed carries one new post and one copy of a research post under a www. link.
    assert store_entries(conn, atom, _entries("blog.example.org/atom.xml"), now=NOW) == 1
    # Fetching the same feed again adds nothing.
    assert store_entries(conn, research, _entries("feeds.example.com/research.xml"), now=NOW) == 0
    assert conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 4


def test_old_entries_outside_the_window_are_skipped(conn, opml_bytes) -> None:
    import_blogs(conn, opml_bytes)
    research = _feed_id(conn, "Example Threat Research")
    later = datetime(2027, 1, 2, tzinfo=UTC)  # 30 days back reaches only the Dec 3 post
    added = store_entries(
        conn, research, _entries("feeds.example.com/research.xml"), now=later, window_days=30
    )
    assert added == 1


def test_summaries_are_plain_text() -> None:
    assert plain_text("<p>Hello <b>world</b> &amp; friends</p>") == "Hello world & friends"


def test_refresh_reads_feeds_and_records_failures(conn, opml_bytes) -> None:
    import_blogs(conn, opml_bytes)
    conn.execute("UPDATE articles SET dismissed = 0")

    async def go():
        fetcher = SafeFetcher(WEB)
        try:
            return await refresh_all(conn, fetcher, window_days=3650)
        finally:
            await fetcher.aclose()

    summary = asyncio.run(go())
    # Two enabled feeds; the DO NOT USE one is skipped because it's switched off.
    assert summary.feeds_checked == 2
    assert summary.feeds_failed == 0
    assert summary.new_articles == 4
    statuses = {r["title"]: r["last_status"] for r in conn.execute("SELECT * FROM feeds")}
    assert statuses["Example Threat Research"] == "ok"
    assert statuses["[DO NOT USE] Old Blog"] is None


def test_a_broken_feed_is_reported_without_stopping_the_rest(conn, opml_bytes) -> None:
    import_blogs(conn, opml_bytes)
    conn.execute("UPDATE feeds SET enabled = 1")  # include the old blog, which has no file

    async def go():
        fetcher = SafeFetcher(WEB)
        try:
            return await refresh_all(conn, fetcher, window_days=3650)
        finally:
            await fetcher.aclose()

    summary = asyncio.run(go())
    assert summary.feeds_checked == 3
    assert summary.feeds_failed == 1
    assert summary.new_articles == 4
    row = conn.execute("SELECT * FROM feeds WHERE title LIKE '[DO NOT USE]%'").fetchone()
    assert row["last_status"] == "error"
    assert "404" in row["last_error"]


def test_not_modified_feeds_are_left_alone(conn, opml_bytes) -> None:
    import_blogs(conn, opml_bytes)
    seen_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers.get("if-none-match"))
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        body = (WEB / "feeds.example.com/research.xml").read_bytes()
        return httpx.Response(200, content=body, headers={"etag": '"v1"'})

    async def go():
        fetcher = SafeFetcher(transport=httpx.MockTransport(handler))
        import huntdesk.netguard as ng

        async def allow(url: str) -> None:
            return None

        original = ng.check_url
        ng.check_url = allow
        try:
            first = await refresh_all(conn, fetcher, window_days=3650, feed_ids=[1])
            second = await refresh_all(conn, fetcher, window_days=3650, feed_ids=[1])
        finally:
            ng.check_url = original
            await fetcher.aclose()
        return first, second

    first, second = asyncio.run(go())
    assert first.new_articles == 3
    assert second.new_articles == 0
    assert seen_headers == [None, '"v1"']
    assert conn.execute("SELECT last_status FROM feeds WHERE id = 1").fetchone()[0] == "unchanged"


def _fake_entries(n: int, *, dated: bool, start: datetime = NOW) -> list[dict]:
    entries = []
    for i in range(n):
        entry = {
            "link": f"https://feeds.example.com/item-{i}",
            "title": f"Item {i}",
            "summary": f"Body {i}",
        }
        if dated:
            entry["published_parsed"] = (start - timedelta(hours=i)).timetuple()
        entries.append(entry)
    return entries


def test_a_feed_adds_at_most_30_newest_items_and_the_rest_never_return(conn, opml_bytes) -> None:
    import_blogs(conn, opml_bytes)
    entries = _fake_entries(50, dated=True)
    assert store_entries(conn, 1, entries, now=NOW) == 30
    titles = {r["title"] for r in conn.execute("SELECT title FROM articles")}
    assert titles == {f"Item {i}" for i in range(30)}  # the newest 30
    # The next check sees the same 50 items: nothing new, and the 20 older ones stay out.
    assert store_entries(conn, 1, entries, now=NOW) == 0


def test_undated_archive_is_skipped_on_first_check_only(conn, opml_bytes) -> None:
    import_blogs(conn, opml_bytes)
    # Like Objective-See: recent posts dated, the older archive undated.
    archive = _fake_entries(3, dated=True) + [
        {"link": f"https://feeds.example.com/old-{i}", "title": f"Old {i}", "summary": f"o{i}"}
        for i in range(12)
    ]
    assert store_entries(conn, 1, archive, now=NOW, first_fetch=True) == 3
    # Later checks don't let the old undated items back in...
    assert store_entries(conn, 1, archive, now=NOW) == 0
    # ...but a genuinely new undated post is added.
    fresh = [{"link": "https://feeds.example.com/brand-new", "title": "Brand new", "summary": "x"}]
    assert store_entries(conn, 1, archive + fresh, now=NOW) == 1


def test_unreadable_feed_messages_explain_what_happened() -> None:
    page = FetchResult(
        url="https://www.new-home.example/",
        status=200,
        headers=httpx.Headers({"content-type": "text/html; charset=utf-8"}),
        body=b"<!doctype html><html></html>",
    )
    message = unreadable_feed_message(page, "https://old-vendor.example/blog/rss.xml")
    assert "www.new-home.example" in message
    assert "moved or been retired" in message

    json_feed = FetchResult(
        url="https://feeds.example.org/feed.json",
        status=200,
        headers=httpx.Headers({"content-type": "application/json"}),
        body=b'{"version": "https://jsonfeed.org/version/1"}',
    )
    assert "JSON Feed" in unreadable_feed_message(json_feed, "https://feeds.example.org/feed.json")
