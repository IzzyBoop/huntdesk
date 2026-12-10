from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from huntdesk.ai import ledger
from huntdesk.ai.client import FakeAI, _beta_usage, clean_lead
from huntdesk.ai.leadgen import (
    CLOSED_MESSAGE,
    DECLINED_MESSAGE,
    STATUS_LABELS,
    LeadWriter,
    create_for_article,
    mark_interrupted,
)
from huntdesk.ai.pricing import LEAD_MODEL
from huntdesk.app import create_app
from huntdesk.config import Config
from huntdesk.netguard import SafeFetcher
from huntdesk.settings import Settings, save_settings
from huntdesk.urls import canonical_article_url
from tests.conftest import FIXTURES, SAME_ORIGIN

STEALER_URL = "https://feeds.example.com/posts/macos-stealer?utm_source=rss"
STEALER_TITLE = "New macOS stealer abuses osascript to grab Keychain data"


def _add_article(
    conn: sqlite3.Connection, url: str = STEALER_URL, title: str = STEALER_TITLE
) -> int:
    if conn.execute("SELECT COUNT(*) FROM feeds").fetchone()[0] == 0:
        conn.execute(
            "INSERT INTO feeds(title, xml_url, folder) "
            "VALUES('Example Threat Research', 'https://feeds.example.com/research.xml', 'Blogs')"
        )
    cur = conn.execute(
        "INSERT INTO articles(feed_id, url, canonical_url, title, published_at, summary, "
        "content_hash) VALUES(1, ?, ?, ?, '2026-12-01T10:00:00Z', ?, ?)",
        (
            url,
            canonical_article_url(url),
            title,
            "A new infostealer runs JXA through osascript.",
            url,
        ),
    )
    return int(cur.lastrowid or 0)


def _write(conn: sqlite3.Connection, ai: FakeAI, article_id: int) -> sqlite3.Row:
    async def go() -> None:
        fetcher = SafeFetcher(FIXTURES / "web")
        writer = LeadWriter(conn, fetcher, ai)
        lead_id, needs = create_for_article(conn, article_id)
        assert needs
        assert writer.start(lead_id)
        await writer.wait()
        await fetcher.aclose()

    asyncio.run(go())
    row: sqlite3.Row = conn.execute("SELECT * FROM leads ORDER BY id DESC LIMIT 1").fetchone()
    return row


def test_writes_a_lead_from_the_full_article(conn: sqlite3.Connection) -> None:
    ai = FakeAI()
    lead = _write(conn, ai, _add_article(conn))
    assert lead["state"] == "ready", lead["problem"]
    assert lead["title"] == f"Hunt: {STEALER_TITLE}"
    assert ai.lead_calls[0].text_source == "page"
    assert "45.83.12.7" in ai.lead_calls[0].text
    body = json.loads(lead["body"])
    source = conn.execute("SELECT * FROM lead_sources WHERE lead_id = ?", (lead["id"],)).fetchone()
    assert (source["text_source"], source["article_id"]) == ("page", 1)

    iocs = {i["value"]: i for i in body["iocs"]}
    assert iocs["45.83.12.7"]["in_article"]
    assert iocs["45.83.12.7"]["context"] == "From the article"
    assert iocs["stealer-drop.net"]["defanged"] == "stealer-drop[.]net"
    assert not iocs["suggested-c2.test"]["in_article"]
    assert "192.168.1.20" not in iocs
    assert "feeds.example.com" not in json.dumps(body["iocs"])  # the article's own site

    # Sigma rules and XQL queries are only written when the hunter asks.
    assert body["draft"]["sigma_rules"] == [] and body["draft"]["xql_queries"] == []
    assert (body["sigma"], body["xql"], ai.fix_calls) == ([], [], [])
    # Junk technique IDs are dropped.
    assert [t["id"] for t in body["draft"]["techniques"]] == ["T1059.002"]

    # Cost is recorded once per Claude call, as "lead".
    calls = conn.execute("SELECT purpose, model FROM ai_usage").fetchall()
    assert [tuple(c) for c in calls] == [("lead", LEAD_MODEL)]
    assert lead["cost_usd"] == pytest.approx(ledger.spent_today(conn))
    cached = conn.execute("SELECT source FROM article_text").fetchone()
    assert cached["source"] == "page"


def test_falls_back_to_the_summary_when_the_page_cant_be_read(conn: sqlite3.Connection) -> None:
    ai = FakeAI()
    article = _add_article(conn, url="https://feeds.example.com/posts/gone", title="Gone")
    lead = _write(conn, ai, article)
    assert lead["state"] == "ready"
    assert ai.lead_calls[0].text_source == "summary"
    source = conn.execute("SELECT * FROM lead_sources WHERE lead_id = ?", (lead["id"],)).fetchone()
    assert source["text_source"] == "summary"
    assert "404" in source["note"]


def test_declined_lead_says_so(conn: sqlite3.Connection) -> None:
    ai = FakeAI()
    ai.refuse_titles = {STEALER_TITLE}
    lead = _write(conn, ai, _add_article(conn))
    assert lead["state"] == "declined"
    assert lead["problem"] == DECLINED_MESSAGE
    assert lead["cost_usd"] > 0


def test_spend_limit_stops_a_lead(conn: sqlite3.Connection) -> None:
    save_settings(conn, Settings(daily_cap_usd=0))
    ai = FakeAI()
    lead = _write(conn, ai, _add_article(conn))
    assert lead["state"] == "failed"
    assert "spending limit" in lead["problem"]
    assert ai.lead_calls == []


def test_one_lead_per_article_and_failed_ones_are_reused(conn: sqlite3.Connection) -> None:
    article = _add_article(conn)
    first, needs = create_for_article(conn, article)
    assert needs
    assert create_for_article(conn, article) == (first, False)  # still writing
    assert mark_interrupted(conn) == 1
    row = conn.execute("SELECT state, problem FROM leads WHERE id = ?", (first,)).fetchone()
    assert (row["state"], row["problem"]) == ("failed", CLOSED_MESSAGE)
    assert create_for_article(conn, article) == (first, True)
    assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1


def test_usage_counts_every_model_that_worked_on_a_fallback() -> None:
    def it(model: str, i: int, o: int) -> SimpleNamespace:
        return SimpleNamespace(
            model=model,
            input_tokens=i,
            output_tokens=o,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        )

    response = SimpleNamespace(
        model="claude-opus-5",
        usage=SimpleNamespace(
            iterations=[it(LEAD_MODEL, 1000, 0), it("claude-opus-5", 2000, 500)],
            input_tokens=2000,
            output_tokens=500,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        ),
    )
    usage = _beta_usage(response)
    assert [(u.model, u.input_tokens) for u in usage] == [
        (LEAD_MODEL, 1000),
        ("claude-opus-5", 2000),
    ]


def _long_draft(**changes: object) -> object:
    from huntdesk.ai.schemas import LeadDraft

    body: dict[str, object] = {
        "title": "t",
        "summary": "s",
        "hypothesis": "h",
        "platforms": [],
        "names": [],
        "techniques": [],
        "telemetry": [],
        "hunt_steps": [],
        "pivots": [],
        "tools": [],
        "iocs": [],
        "false_positives": [],
        "confidence": "medium",
        "confidence_why": "w",
    }
    body.update(changes)
    return LeadDraft.model_validate(body)


WHY = (
    "The article gives a clear, specific behavioural chain that maps well onto Cortex XDR macOS "
    "telemetry. However, it is a single uncorroborated source with no family name. Both "
    "published hashes match well-known test strings, and the dropper domain looks like an "
    "example domain, so they are likely placeholders. The Keychain dumping method is not "
    "described, so the hunt has to rely on the behaviour around it rather than on any tool."
)


def test_long_text_from_claude_ends_on_a_whole_word() -> None:
    """Claude sometimes writes more than a field allows: cut at a word, and say so with "…"."""
    assert len(WHY) > 400
    clean = clean_lead(_long_draft(confidence_why=WHY))  # type: ignore[arg-type]
    why = clean.confidence_why
    assert len(why) <= 400
    assert why.endswith("…")
    kept = why.removesuffix("…")
    assert WHY.startswith(kept)
    assert WHY[len(kept)] == " "  # the cut fell between words
    assert kept == kept.rstrip(" ,;:")


def test_text_within_the_limit_is_left_alone() -> None:
    clean = clean_lead(_long_draft(confidence_why="Short and clear."))  # type: ignore[arg-type]
    assert clean.confidence_why == "Short and clear."
    exact = "x " * 199 + "y"  # 399 characters after spaces are tidied
    assert clean_lead(_long_draft(confidence_why=exact)).confidence_why == exact  # type: ignore[arg-type]


def test_long_hypothesis_and_step_details_keep_their_lines() -> None:
    hypothesis = "If this ran here, we would see:\n" + "osascript reading stdin " * 40
    detail = "Step one.\n\n" + "Search process events for curl piped into osascript " * 40
    clean = clean_lead(  # type: ignore[arg-type]
        _long_draft(hypothesis=hypothesis, hunt_steps=[{"title": "Look", "detail": detail}])
    )
    assert clean.hypothesis.startswith("If this ran here, we would see:\nosascript")
    assert clean.hypothesis.endswith("…") and len(clean.hypothesis) <= 800
    assert hypothesis.startswith(clean.hypothesis.removesuffix("…"))
    step = clean.hunt_steps[0].detail
    assert step.startswith("Step one.\n\nSearch")
    assert step.endswith("…") and len(step) <= 1500
    assert detail.startswith(step.removesuffix("…"))


def test_ioc_values_are_never_given_an_ellipsis() -> None:
    value = "a" * 600
    clean = clean_lead(  # type: ignore[arg-type]
        _long_draft(iocs=[{"type": "domain", "value": value, "context": "c"}])
    )
    assert clean.iocs[0].value == "a" * 500


def test_clean_lead_keeps_limits() -> None:
    from huntdesk.ai.schemas import LeadDraft

    draft = LeadDraft.model_validate(
        {
            "title": "  A   very\nlong " + "x" * 300,
            "summary": "s",
            "hypothesis": "h",
            "platforms": ["macOS", "macOS"],
            "names": ["  ", "Stealer"],
            "techniques": [{"id": "t1059.002 ", "name": "n", "how": "h"}],
            "telemetry": [],
            "hunt_steps": [{"title": "", "detail": "dropped"}],
            "pivots": [],
            "tools": [],
            "iocs": [{"type": "domain", "value": "  ", "context": ""}],
            "false_positives": [],
            "confidence": "low",
            "confidence_why": "w",
        }
    )
    clean = clean_lead(draft)
    assert len(clean.title) == 140
    assert clean.title.startswith("A very long")
    assert clean.platforms == ["macOS"]
    assert clean.names == ["Stealer"]
    assert clean.techniques[0].id == "T1059.002"
    assert clean.hunt_steps == []
    assert clean.iocs == []


# ---- Pages -----------------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = Config(
        data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False, fake_ai=True
    )
    with TestClient(create_app(config), headers=SAME_ORIGIN) as c:
        yield c


def _wait_for_lead(client: TestClient, lead_id: int) -> None:
    for _ in range(200):
        if client.get(f"/leads/{lead_id}/progress").json()["state"] != "writing":
            return
        client.portal.call(lambda: __import__("anyio").sleep(0.05))
    raise AssertionError("lead never finished")


def _lead_from_news(client: TestClient) -> int:
    conn = client.app.state.services.conn
    article = _add_article(conn)
    response = client.post(f"/news/{article}/lead", follow_redirects=False)
    assert response.status_code == 303
    match = re.fullmatch(r"/leads/(\d+)", response.headers["location"])
    assert match
    lead_id = int(match.group(1))
    _wait_for_lead(client, lead_id)
    return lead_id


def test_news_card_offers_write_lead_then_open_lead(client: TestClient) -> None:
    conn = client.app.state.services.conn
    _add_article(conn)
    page = client.get("/news")
    assert "Write lead" in page.text
    assert 'formaction="/news/1/lead"' in page.text
    _lead_from_news_existing(client, 1)
    assert "Open lead" in client.get("/news").text


def _chip_of(page: str, cls: str) -> str:
    """The element with this class, from its opening tag to its closing </span>."""
    start = page.index(f'class="{cls}')
    return page[start : page.index("</span>", start)]


@pytest.mark.parametrize(
    ("score", "level", "word"), [(9, "high", "High"), (6, "mid", "Medium"), (2, "low", "Low")]
)
def test_news_scores_and_tags_are_colour_coded(
    client: TestClient, score: int, level: str, word: str
) -> None:
    conn = client.app.state.services.conn
    article = _add_article(conn)
    conn.execute(
        "INSERT INTO triage(article_id, status, score, why, huntable, has_iocs, platforms, names, "
        "techniques, model) VALUES(?, 'scored', ?, 'Why.', 1, 1, '[\"macOS\"]', "
        "'[\"TestStealer\"]', '[\"T1059.002\"]', 'fake')",
        (article, score),
    )
    page = client.get("/news").text
    chip = _chip_of(page, f"score score-{level}")
    assert f'class="meter meter-{level}"' in chip  # the bars say the level by shape too
    assert f'<span class="score-word">{word}' in page
    assert '<li class="tag tag-platform" title="Platform">macOS</li>' in page
    assert '<li class="tag tag-name" title="Malware or actor">TestStealer</li>' in page
    assert '<li class="tag tag-hunt"><svg class="chip-icon"' in page
    key = page[page.index('class="tag-key') : page.index('id="article-list"')]
    assert "Platform" in key and "Malware or actor" in key and "ATT&amp;CK technique" in key


def test_lead_statuses_are_colour_coded_with_icons(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    icons = {
        "new": "<circle",
        "hunting": 'd="M6 .6v2.2',
        "done": 'd="M2.2 6.4',
        "dropped": 'd="M3 3l6 6',
    }
    for status, label in STATUS_LABELS.items():
        client.post(f"/leads/{lead_id}/status", data={"status": status})
        page = client.get("/leads").text
        chip = _chip_of(page, f"lead-status status-{status}")
        assert '<svg class="chip-icon"' in chip and icons[status] in chip
        assert chip.endswith(label)
    key = page[page.index('class="tag-key') : page.index('id="lead-list"')]
    assert "Platform" in key and "Huntable" not in key and "technique" not in key


def _wait_idle(client: TestClient, lead_id: int) -> None:
    for _ in range(200):
        if not client.get(f"/leads/{lead_id}/progress").json()["busy"]:
            return
        client.portal.call(lambda: __import__("anyio").sleep(0.05))
    raise AssertionError("Claude never finished")


def _add_detections(client: TestClient, lead_id: int) -> None:
    """Ask for Sigma rules and XQL queries, as the hunter would."""
    for kind in ("more_sigma", "more_xql"):
        response = client.post(
            f"/leads/{lead_id}/extend", data={"kind": kind}, follow_redirects=False
        )
        assert response.status_code == 303
        _wait_idle(client, lead_id)


def _lead_from_news_existing(client: TestClient, article: int) -> int:
    response = client.post(f"/news/{article}/lead", follow_redirects=False)
    lead_id = int(response.headers["location"].rsplit("/", 1)[1])
    _wait_for_lead(client, lead_id)
    return lead_id


def test_writing_twice_opens_the_same_lead(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    again = client.post("/news/1/lead", follow_redirects=False)
    assert again.headers["location"] == f"/leads/{lead_id}"
    assert len(client.app.state.services.leads._ai.lead_calls) == 1


def test_lead_page_tabs(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    overview = client.get(f"/leads/{lead_id}")
    assert "Hypothesis" in overview.text
    assert "Read in full" in overview.text
    assert 'aria-current="page">Overview' in overview.text

    process = client.get(f"/leads/{lead_id}?tab=process")
    assert "Sweep for stdin-fed osascript" in process.text

    iocs = client.get(f"/leads/{lead_id}?tab=iocs")
    assert "45[.]83[.]12[.]7" in iocs.text
    assert "Suggested by Claude" in iocs.text
    assert "https://www.virustotal.com/gui/ip-address/45.83.12.7" in iocs.text

    # No rules or queries until the hunter asks for them.
    sigma = client.get(f"/leads/{lead_id}?tab=sigma")
    assert "No Sigma rules yet" in sigma.text and ">Write Sigma rules</button>" in sigma.text
    xql = client.get(f"/leads/{lead_id}?tab=xql")
    assert "No XQL queries yet" in xql.text and ">Write XQL queries</button>" in xql.text
    assert "Unvalidated: Hunt Desk can only check" not in xql.text
    assert "before you run them" not in sigma.text + xql.text
    _add_detections(client, lead_id)

    sigma = client.get(f"/leads/{lead_id}?tab=sigma")
    assert ">Write more Sigma rules</button>" in sigma.text
    assert sigma.text.count("Passes pySigma checks") == 2
    assert "Claude fixed it once and it passed" in sigma.text
    # Rules come with a reminder to review them, and the articles they were written from.
    assert "Review these rules before you run them." in sigma.text
    assert "pySigma checks that each rule is well formed, not that it catches" in sigma.text
    note = sigma.text.split("Written from:", 1)[1].split("</p>", 1)[0]
    assert "New macOS stealer abuses osascript" in note and "href=" in note

    xql = client.get(f"/leads/{lead_id}?tab=xql")
    assert "Unvalidated: Hunt Desk can only check" in xql.text
    assert "Review these queries before you run them." in xql.text
    assert "XQL queries for Palo Alto Networks Cortex XDR" in xql.text
    assert "Passes shape checks" in xql.text  # a query that passed every check says so
    assert "Check fields" in xql.text
    assert "Written <time" in overview.text and "by Claude Opus" in overview.text
    assert "<code>made_up_field</code>" in xql.text

    assert client.get(f"/leads/{lead_id}?tab=nonsense").status_code == 200


def test_lead_downloads(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    _add_detections(client, lead_id)
    csv = client.get(f"/leads/{lead_id}/iocs.csv")
    assert csv.headers["content-type"].startswith("text/csv")
    assert "attachment" in csv.headers["content-disposition"]
    assert "45.83.12.7" in csv.text
    rule = client.get(f"/leads/{lead_id}/sigma/0")
    assert rule.text.startswith("title: Osascript JXA From Stdin")
    assert f"lead-{lead_id}-sigma-1.yml" in rule.headers["content-disposition"]
    assert client.get(f"/leads/{lead_id}/xql/0").text.startswith("// Every stdin-fed")
    assert client.get(f"/leads/{lead_id}/xql/9").status_code == 404
    assert client.get(f"/leads/{lead_id}/other/0").status_code == 404
    assert client.get("/leads/999").status_code == 404


def test_leads_list_search_status_and_delete(client: TestClient) -> None:
    empty = client.get("/leads")
    assert "No leads yet" in empty.text
    lead_id = _lead_from_news(client)
    assert "Sigma" not in client.get("/leads").text.split('id="lead-list"')[1]
    _add_detections(client, lead_id)
    listing = client.get("/leads")
    assert f"Hunt: {STEALER_TITLE}" in listing.text
    assert "2 Sigma" in listing.text
    assert "Hunt:" in client.get("/leads?q=TestStealer").text  # searches inside the lead
    assert "Nothing matches" in client.get("/leads?q=zzzz").text

    marked = client.post(f"/leads/{lead_id}/status", data={"status": "hunting"})
    assert "Marked as Hunting." in marked.text
    assert "Hunt:" in client.get("/leads?status=hunting").text
    assert "Nothing matches" in client.get("/leads?status=done").text

    bulk = client.post("/leads/bulk", data={"ids": [lead_id], "action": "status:done"})
    assert "Marked 1 lead as Done." in bulk.text

    confirm = client.post("/leads/bulk", data={"ids": [lead_id], "action": "delete"})
    assert "Delete 1 lead?" in confirm.text
    assert client.app.state.services.conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1
    gone = client.post(
        "/leads/bulk",
        data={"ids": [lead_id], "action": "delete", "confirmed": "true", "back": "/leads"},
    )
    assert "Deleted 1 lead." in gone.text
    assert client.app.state.services.conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0


def test_bulk_needs_a_selection_and_an_action(client: TestClient) -> None:
    assert "Select at least one lead first." in client.post("/leads/bulk", data={}).text
    lead_id = _lead_from_news(client)
    assert "Choose what to do first." in client.post("/leads/bulk", data={"ids": [lead_id]}).text


def test_failed_lead_can_be_tried_again(client: TestClient) -> None:
    services = client.app.state.services
    services.leads._ai.refuse_titles = {STEALER_TITLE}
    lead_id = _lead_from_news(client)
    page = client.get(f"/leads/{lead_id}")
    assert "Claude declined this one" in page.text
    assert "Try again" in page.text
    services.leads._ai.refuse_titles = set()
    client.post(f"/leads/{lead_id}/retry")
    _wait_for_lead(client, lead_id)
    assert "Hypothesis" in client.get(f"/leads/{lead_id}").text


def test_activity_links_to_a_finished_lead(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    status = client.get("/status").json()
    assert status["running"] is False
    assert status["message"].startswith("Lead ready: Hunt:")
    assert status["link"] == f"/leads/{lead_id}"


def test_write_lead_without_claude_explains(client: TestClient) -> None:
    services = client.app.state.services
    services.leads._ai = None
    services.ai_problem = "Claude isn't signed in. Run `ant auth login`."
    _add_article(services.conn)
    response = client.post("/news/1/lead")
    assert "ant auth login" in response.text
    assert services.conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0


def test_write_lead_over_the_limit_creates_nothing(client: TestClient) -> None:
    conn = client.app.state.services.conn
    save_settings(conn, Settings(daily_cap_usd=0))
    _add_article(conn)
    response = client.post("/news/1/lead")
    assert "spending limit" in response.text
    assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0
