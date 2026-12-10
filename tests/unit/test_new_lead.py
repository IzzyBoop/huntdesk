from __future__ import annotations

import html
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from huntdesk.ai.leadgen import text_key
from huntdesk.app import create_app
from huntdesk.config import Config
from huntdesk.db import MIGRATIONS, _split, connect, migrate
from huntdesk.netguard import SafeFetcher
from huntdesk.settings import Settings, save_settings
from tests.conftest import FIXTURES, SAME_ORIGIN
from tests.unit.test_leads import STEALER_URL, _add_article, _wait_for_lead

REPORT_URL = "https://blog.example.org/reports/loader"
REPORT_TITLE = "Inside a new Windows loader that abuses signed drivers"
PASTED = (
    "A vendor report on a macOS loader. The loader arrives as a fake installer, runs osascript "
    "to show a password prompt, and saves the password to /tmp/.pw before sending it to "
    "evil-collector[.]com. It persists with a LaunchAgent named com.update.agent.plist and "
    "beacons every ten minutes."
)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = Config(
        data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False, fake_ai=True
    )
    with TestClient(create_app(config), headers=SAME_ORIGIN) as c:
        yield c


def _lead_id(response) -> int:  # type: ignore[no-untyped-def]
    assert response.status_code == 303, response.text
    return int(response.headers["location"].split("?")[0].rsplit("/", 1)[1])


def _lead(client: TestClient, lead_id: int) -> sqlite3.Row:
    row: sqlite3.Row = client.app.state.services.conn.execute(
        "SELECT * FROM leads WHERE id = ?", (lead_id,)
    ).fetchone()
    return row


def _source(client: TestClient, lead_id: int) -> sqlite3.Row:
    row: sqlite3.Row = client.app.state.services.conn.execute(
        "SELECT * FROM lead_sources WHERE lead_id = ?", (lead_id,)
    ).fetchone()
    return row


def test_new_lead_page_explains_both_ways(client: TestClient) -> None:
    page = client.get("/leads/new")
    assert page.status_code == 200
    assert "Link to the article" in page.text
    assert "Paste the article\u2019s text" in page.text
    assert 'href="/leads/new"' in client.get("/leads").text
    assert "usually costs 20 to 50 cents" in page.text


def test_lead_from_a_link_fetches_the_page(client: TestClient) -> None:
    lead_id = _lead_id(client.post("/leads/new", data={"url": REPORT_URL}, follow_redirects=False))
    _wait_for_lead(client, lead_id)
    lead = _lead(client, lead_id)
    assert lead["state"] == "ready", lead["problem"]
    assert lead["article_id"] is None
    assert lead["source_title"] == REPORT_TITLE
    # Claude is told the page's title, not its address.
    assert client.app.state.services.leads._ai.lead_calls[-1].title == REPORT_TITLE
    assert lead["title"] == f"Hunt: {REPORT_TITLE}"
    body = json.loads(lead["body"])
    source = _source(client, lead_id)
    assert (source["text_source"], source["title"]) == ("page", REPORT_TITLE)
    assert "91.92.240.17" in source["text"]  # kept, so trying again doesn't fetch it again
    assert any(i["value"] == "update-checker.org" for i in body["iocs"])
    page = client.get(f"/leads/{lead_id}")
    assert "Read in full" in page.text
    assert f'href="{REPORT_URL}"' in page.text


def test_same_link_twice_opens_the_same_lead(client: TestClient) -> None:
    first = _lead_id(client.post("/leads/new", data={"url": REPORT_URL}, follow_redirects=False))
    _wait_for_lead(client, first)
    again = client.post(
        "/leads/new",
        data={"url": "http://www.blog.example.org/reports/loader/?utm_source=x"},
        follow_redirects=False,
    )
    assert _lead_id(again) == first
    assert "already+have+a+lead+for+this+page" in again.headers["location"]
    assert client.app.state.services.conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1


def test_link_to_an_article_in_the_news_uses_that_article(client: TestClient) -> None:
    article = _add_article(client.app.state.services.conn)
    lead_id = _lead_id(client.post("/leads/new", data={"url": STEALER_URL}, follow_redirects=False))
    _wait_for_lead(client, lead_id)
    assert _lead(client, lead_id)["article_id"] == article
    # And the news card now opens that same lead.
    again = client.post(f"/news/{article}/lead", follow_redirects=False)
    assert again.headers["location"] == f"/leads/{lead_id}"


def test_unreadable_link_fails_with_a_way_forward(client: TestClient) -> None:
    lead_id = _lead_id(
        client.post(
            "/leads/new", data={"url": "https://blog.example.org/missing"}, follow_redirects=False
        )
    )
    _wait_for_lead(client, lead_id)
    lead = _lead(client, lead_id)
    assert lead["state"] == "failed"
    assert "couldn't read that page" in lead["problem"]
    assert "status 404" in lead["problem"]
    assert "paste it on the New lead page" in lead["problem"]


def test_lead_from_pasted_text(client: TestClient) -> None:
    response = client.post(
        "/leads/new",
        data={"text": PASTED, "title": "Vendor report", "url": "https://vendor.example/report"},
        follow_redirects=False,
    )
    lead_id = _lead_id(response)
    _wait_for_lead(client, lead_id)
    lead = _lead(client, lead_id)
    assert lead["state"] == "ready", lead["problem"]
    assert lead["source_title"] == "Vendor report"
    assert lead["source_url"] == "https://vendor.example/report"
    services = client.app.state.services
    assert services.leads._ai.lead_calls[-1].text_source == "pasted"
    body = json.loads(lead["body"])
    source = _source(client, lead_id)
    assert (source["text"], source["text_source"]) == (PASTED, "pasted")
    assert any(i["value"] == "evil-collector.com" for i in body["iocs"])
    assert "Text you pasted" in client.get(f"/leads/{lead_id}").text


def test_same_text_with_different_spacing_is_not_written_twice(client: TestClient) -> None:
    first = _lead_id(client.post("/leads/new", data={"text": PASTED}, follow_redirects=False))
    _wait_for_lead(client, first)
    respaced = "  " + PASTED.upper().replace(" ", "\n  ") + "\n"
    again = client.post("/leads/new", data={"text": respaced}, follow_redirects=False)
    assert _lead_id(again) == first
    assert "already+have+a+lead+for+this+text" in again.headers["location"]
    assert _lead(client, first)["source_title"] == "Pasted text"
    assert text_key(PASTED) == text_key(respaced)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "Paste a link to the article, or paste its text."),
        ({"url": "ftp://files.example/a"}, "should start with http:// or https://"),
        ({"url": "javascript:alert(1)"}, "should start with http:// or https://"),
        ({"text": "too short"}, "too short to write a lead from"),
        ({"text": "x" * 60_001}, "longer than Hunt Desk can send"),
    ],
)
def test_new_lead_form_problems(client: TestClient, data: dict[str, str], message: str) -> None:
    response = client.post("/leads/new", data=data)
    assert response.status_code == 400
    assert message in response.text
    assert 'role="alert"' in response.text
    assert client.app.state.services.conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0


def test_form_keeps_what_was_typed_after_a_problem(client: TestClient) -> None:
    response = client.post("/leads/new", data={"text": "short", "title": "My title"})
    assert 'value="My title"' in response.text
    assert ">short</textarea>" in response.text


def test_links_to_this_computer_are_refused(client: TestClient) -> None:
    services = client.app.state.services
    services.fetcher = SafeFetcher()  # the real guard, not the test fixtures
    for url in ("http://127.0.0.1:8742/settings", "http://localhost/x", "http://10.0.0.5/"):
        response = client.post("/leads/new", data={"url": url})
        assert response.status_code == 400
        text = html.unescape(response.text)
        assert "can't be fetched" in text or "was not fetched" in text, text
    assert services.conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0


def test_new_lead_over_the_spending_limit(client: TestClient) -> None:
    save_settings(client.app.state.services.conn, Settings(daily_cap_usd=0))
    response = client.post("/leads/new", data={"text": PASTED})
    assert response.status_code == 400
    assert "spending limit" in response.text


def test_upgrade_gives_existing_leads_their_source(tmp_path: Path) -> None:
    conn = connect(tmp_path / "old.sqlite3")
    for number, script in enumerate(MIGRATIONS[:4], start=1):
        for statement in _split(script):
            conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {number}")
    conn.execute(
        "INSERT INTO feeds(title, xml_url, folder) VALUES('F', 'https://f.example/x', 'B')"
    )
    conn.execute(
        "INSERT INTO articles(feed_id, url, canonical_url, title, published_at, content_hash) "
        "VALUES(1, 'https://f.example/a', 'https://f.example/a', 'A', '2026-12-01T00:00:00Z', 'h')"
    )
    conn.execute(
        "INSERT INTO leads(article_id, source_url, source_title, title) "
        "VALUES(1, 'https://f.example/a', 'A', 'A')"
    )
    migrate(conn)
    assert conn.execute("SELECT source_key FROM leads").fetchone()[0] == "url:https://f.example/a"
    conn.close()


def test_upgrade_lists_each_lead_s_source(tmp_path: Path) -> None:
    conn = connect(tmp_path / "old.sqlite3")
    for number, script in enumerate(MIGRATIONS[:5], start=1):
        for statement in _split(script):
            conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {number}")
    conn.execute(
        "INSERT INTO feeds(title, xml_url, folder) VALUES('F', 'https://f.example/x', 'B')"
    )
    conn.execute(
        "INSERT INTO articles(feed_id, url, canonical_url, title, published_at, content_hash) "
        "VALUES(1, 'https://f.example/a', 'https://f.example/a', 'A', '2026-12-01T00:00:00Z', 'h')"
    )
    conn.execute(
        "INSERT INTO leads(article_id, source_url, source_title, title, source_key, body, "
        "created_at) VALUES(1, 'https://f.example/a', 'A', 'A', 'url:https://f.example/a', "
        '\'{"text_source": "summary", "text_note": "Gone."}\', \'2026-12-02T00:00:00Z\')'
    )
    conn.execute(
        "INSERT INTO leads(source_url, source_title, title, source_key, body) "
        "VALUES('', 'Pasted', 'Pasted', 'text:abc', "
        '\'{"source_text": "the text", "text_source": "pasted"}\')'
    )
    conn.execute("INSERT INTO leads(source_url, source_title, title) VALUES('', 'Odd', 'Odd')")
    migrate(conn)
    rows = [
        tuple(r)
        for r in conn.execute(
            "SELECT lead_id, article_id, source_key, text, text_source, note, added_at "
            "FROM lead_sources ORDER BY lead_id"
        )
    ]
    assert rows[0] == (
        1,
        1,
        "url:https://f.example/a",
        "",
        "summary",
        "Gone.",
        "2026-12-02T00:00:00Z",
    )
    assert rows[1][:6] == (2, None, "text:abc", "the text", "pasted", "")
    assert rows[2][:3] == (3, None, "lead:3")  # a lead with no key still gets one
    conn.close()
