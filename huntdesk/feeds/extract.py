"""Gets an article's full text for lead writing: fetched through the network guard, the main
text pulled out with trafilatura, and cached so each article is fetched at most once. When the
page can't be read, the feed's summary stands in."""

from __future__ import annotations

import asyncio
import html as htmllib
import logging
import re
import sqlite3
import warnings
from dataclasses import dataclass

with warnings.catch_warnings():
    # trafilatura's own downloader tries to set up SOCKS proxies and warns that PySocks is
    # missing. Hunt Desk never uses that downloader (pages come through SafeFetcher), so the
    # warning would only alarm people on every start.
    warnings.filterwarnings("ignore", message="SOCKS support in urllib3")
    import trafilatura

from huntdesk.netguard import BlockedAddress, FetchError, SafeFetcher

# trafilatura logs the address of pages it can't use; keep what the hunter reads out of logs.
logging.getLogger("trafilatura").setLevel(logging.ERROR)

MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_TEXT_CHARS = 60_000
MIN_USEFUL_CHARS = 400


@dataclass(frozen=True)
class ArticleText:
    text: str
    source: str  # "page" or "summary"
    note: str = ""


def extract_main_text(html: str, url: str) -> str:
    text = trafilatura.extract(
        html,
        url=url,
        include_comments=False,
        include_tables=True,
        include_links=False,
        favor_recall=True,
    )
    return (text or "").strip()


@dataclass(frozen=True)
class PageText:
    text: str  # empty when the page couldn't be used
    note: str = ""  # why it couldn't be used
    title: str = ""


def page_title(html: str) -> str:
    meta = trafilatura.extract_metadata(html)
    title = (meta.title if meta is not None else None) or ""
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", html, flags=re.I | re.S)
        title = htmllib.unescape(m.group(1)) if m else ""
    return " ".join(title.split())[:200]


async def fetch_page(fetcher: SafeFetcher, url: str) -> PageText:
    try:
        result = await fetcher.get(url, max_bytes=MAX_PAGE_BYTES)
    except (FetchError, BlockedAddress) as exc:
        return PageText("", str(exc))
    if result.status != 200:
        return PageText("", f"The page answered with status {result.status}.")
    kind = result.headers.get("content-type", "text/html").lower()
    if "html" not in kind and "xml" not in kind and "text/plain" not in kind:
        return PageText("", "The link isn't a web page (it may be a PDF or a download).")
    html = result.body.decode("utf-8", errors="replace")
    if "text/plain" in kind:
        return PageText(html.strip()[:MAX_TEXT_CHARS])
    text = await asyncio.to_thread(extract_main_text, html, result.url)
    title = await asyncio.to_thread(page_title, html)
    if len(text) < MIN_USEFUL_CHARS:
        return PageText(
            "", "The page had too little readable text (it may need JavaScript or a login).", title
        )
    return PageText(text[:MAX_TEXT_CHARS], "", title)


async def fetch_text(fetcher: SafeFetcher, url: str) -> tuple[str, str]:
    """(text, note). The text is empty when the page couldn't be used; the note says why."""
    page = await fetch_page(fetcher, url)
    return page.text, page.note


async def article_text(
    conn: sqlite3.Connection, fetcher: SafeFetcher, article_id: int
) -> ArticleText:
    cached = conn.execute(
        "SELECT text, source, note FROM article_text WHERE article_id = ?", (article_id,)
    ).fetchone()
    if cached and cached["source"] == "page":
        return ArticleText(cached["text"], "page")
    row = conn.execute("SELECT url, summary FROM articles WHERE id = ?", (article_id,)).fetchone()
    if row is None:
        raise LookupError(article_id)
    text, note = await fetch_text(fetcher, row["url"])
    if text:
        result = ArticleText(text, "page")
    else:
        result = ArticleText(row["summary"] or "", "summary", note)
    conn.execute(
        "INSERT OR REPLACE INTO article_text(article_id, text, source, note) VALUES(?, ?, ?, ?)",
        (article_id, result.text, result.source, result.note),
    )
    return result
