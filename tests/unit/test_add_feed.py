from __future__ import annotations

import html
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote_plus

import pytest
from fastapi.testclient import TestClient

from huntdesk.app import create_app
from huntdesk.config import Config
from huntdesk.feeds.add import FOLDER, discover_feed
from huntdesk.netguard import SafeFetcher
from tests.conftest import FIXTURES, SAME_ORIGIN


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = Config(data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False)
    with TestClient(create_app(config), headers=SAME_ORIGIN) as c:
        c.app.state.services.conn.execute(
            "INSERT INTO settings(key, value) VALUES('window_days', '3650')"
        )
        yield c


def _conn(client: TestClient) -> sqlite3.Connection:
    conn: sqlite3.Connection = client.app.state.services.conn
    return conn


def _feeds(client: TestClient) -> list[sqlite3.Row]:
    return _conn(client).execute("SELECT * FROM feeds ORDER BY id").fetchall()


def _add(client: TestClient, url: str, name: str = "") -> tuple[int, str]:
    response = client.post("/feeds/add", data={"url": url, "name": name}, follow_redirects=False)
    where = unquote_plus(response.headers.get("location", "")) if response.is_redirect else ""
    return response.status_code, where or html.unescape(response.text)


def _wait_for_refresh(client: TestClient) -> None:
    client.portal.call(client.app.state.services.refresher.wait)


def test_add_a_feed_by_its_address_and_fetch_it_now(client: TestClient) -> None:
    status, where = _add(client, "https://news.example.net/feed.xml")
    assert status == 303
    assert "Added \u201cExample Vendor Labs\u201d. Fetching its articles now." in where
    [feed] = _feeds(client)
    assert (feed["title"], feed["xml_url"], feed["html_url"]) == (
        "Example Vendor Labs",
        "https://news.example.net/feed.xml",
        "https://news.example.net/",
    )
    assert (feed["folder"], feed["enabled"]) == (FOLDER, 1)

    _wait_for_refresh(client)
    titles = [r[0] for r in _conn(client).execute("SELECT title FROM articles").fetchall()]
    assert titles == ["Loader drops Rust backdoor through fake installer"]


def test_your_own_name_wins(client: TestClient) -> None:
    _add(client, "https://news.example.net/feed.xml", "  Vendor   Labs research ")
    assert _feeds(client)[0]["title"] == "Vendor Labs research"


def test_a_home_page_that_names_its_feed_works(client: TestClient) -> None:
    status, where = _add(client, "https://news.example.net/")
    assert status == 303 and "Added" in where
    assert _feeds(client)[0]["xml_url"] == "https://news.example.net/feed.xml"


def test_never_added_twice(client: TestClient) -> None:
    _add(client, "https://news.example.net/feed.xml")
    _wait_for_refresh(client)
    # The same address written differently, the home page that names it, and the same feed
    # (same site and title) served from another address.
    for url in (
        "HTTP://NEWS.EXAMPLE.NET:80/feed.xml",
        "https://news.example.net/feed.xml/",
        "https://news.example.net/feed.xml?utm_source=x",
        "https://news.example.net/",
        "https://mirror.example.net/rss",
    ):
        status, where = _add(client, url)
        assert status == 303, url
        assert "You already have" in where and "Example Vendor Labs" in where, (url, where)
    assert len(_feeds(client)) == 1


def test_feeds_from_the_opml_count_as_already_there(client: TestClient) -> None:
    choose = client.post(
        "/feeds/import",
        files={"opml": ("subs.opml", (FIXTURES / "subscriptions.opml").read_bytes())},
    )
    client.post(choose.url.path, data={"folders": ["Blogs"]})
    before = len(_feeds(client))
    _status, where = _add(client, "https://feeds.example.com/research.xml")
    assert "You already have" in where
    assert len(_feeds(client)) == before


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("", "Paste the feed"),
        ("ftp://news.example.net/feed.xml", "Only http and https addresses are supported."),
        ("https://news.example.net/about", "doesn't say where its feed is"),
        ("https://news.example.net/missing.xml", "answered with an error (HTTP 404)"),
    ],
)
def test_problems_are_explained_and_what_you_typed_is_kept(
    client: TestClient, url: str, message: str
) -> None:
    status, page = _add(client, url, "My name")
    assert status == 400
    assert message in page, page
    assert 'role="alert"' in page
    if url:
        assert f'value="{url}"' in page
    assert 'value="My name"' in page
    assert _feeds(client) == []


def test_addresses_on_this_computer_are_refused(client: TestClient) -> None:
    client.app.state.services.fetcher = SafeFetcher()  # the real guard, not the test fixtures
    for url in ("http://127.0.0.1:8742/feeds", "http://localhost/feed", "http://10.0.0.5/rss"):
        status, page = _add(client, url)
        assert status == 400
        assert "was not fetched" in page or "can't be fetched" in page, page
    assert _feeds(client) == []


def test_feed_discovery() -> None:
    page = b"""<html><head>
      <link rel="stylesheet" href="/a.css">
      <link rel="alternate" type="text/html" href="/other">
      <LINK REL="Alternate" TYPE="application/atom+xml" HREF="atom.xml">
      <link rel="alternate" type="application/rss+xml" href="/rss.xml">
    </head></html>"""
    assert discover_feed(page, "https://site.example/blog/") == "https://site.example/blog/atom.xml"
    assert discover_feed(b"<html><head></head></html>", "https://site.example/") is None
    bad = b'<link rel="alternate" type="application/rss+xml" href="javascript:alert(1)">'
    assert discover_feed(bad, "https://site.example/") is None
