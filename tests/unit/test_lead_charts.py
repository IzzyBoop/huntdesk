from __future__ import annotations

import html
import json
import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from huntdesk import lead_charts as lc
from huntdesk.app import create_app
from huntdesk.charts import Chart
from huntdesk.config import Config
from tests.conftest import FIXTURES, SAME_ORIGIN

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def _iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _facts(
    lead_id: int,
    score: int | None = None,
    platforms: tuple[str, ...] = (),
    confidence: str = "",
) -> lc.LeadFacts:
    return lc.LeadFacts(
        id=lead_id,
        created_at=_iso(lead_id / 100),  # higher id = written earlier
        score=score,
        platforms=platforms,
        confidence=confidence,
    )


FACTS = [
    _facts(1, 9, ("macOS",), "high"),
    _facts(2, 6, ("macOS", "Linux"), "medium"),
    _facts(3, 3, ("Windows",), "low"),
    _facts(4, None, (), "medium"),  # pasted text: no score
    _facts(5, 8, ("Windows",), "high"),
]


def _url(chart: str, bar: str | None) -> str:
    return f"{chart}={bar or ''}"


def _chart(charts: list[Chart], key: str) -> dict[str, tuple[int, bool]]:
    chart = next(c for c in charts if c.key == key)
    return {b.label: (b.count, b.selected) for b in chart.bars}


def test_charts_count_every_lead() -> None:
    charts = lc.build_charts(FACTS, {}, _url)
    assert [c.key for c in charts] == ["value", "platform", "confidence"]
    assert _chart(charts, "value") == {
        "High (8\u201310)": (2, False),
        "Medium (5\u20137)": (1, False),
        "Low (0\u20134)": (1, False),
        "Not scored": (1, False),
    }
    # Largest first, ties in name order, and a lead on two platforms counts for both.
    assert list(_chart(charts, "platform").items()) == [
        ("macOS", (2, False)),
        ("Windows", (2, False)),
        ("Linux", (1, False)),
        ("Not stated", (1, False)),
    ]
    bars = next(c for c in charts if c.key == "value").bars
    assert [b.share for b in bars] == [100.0, 50.0, 50.0, 50.0]
    assert bars[0].url == "value=high"


def test_picking_a_bar_filters_the_other_charts_but_not_its_own() -> None:
    selection = {"platform": "macOS"}
    charts = lc.build_charts(FACTS, selection, _url)
    platform = _chart(charts, "platform")
    assert platform["macOS"] == (2, True)
    assert platform["Windows"] == (2, False)  # still there to switch to
    assert _chart(charts, "confidence") == {
        "High": (1, False),
        "Medium": (1, False),
        "Low": (0, False),
    }
    macos = next(b for b in next(c for c in charts if c.key == "platform").bars if b.selected)
    assert macos.url == "platform="  # picking it again clears it
    shown = lc.filter_and_sort(FACTS, selection, "written")
    assert [f.id for f in shown] == [1, 2]


def test_unused_none_bars_are_hidden_and_empty_charts_dropped() -> None:
    facts = [_facts(1, 9, ("macOS",), "high")]
    charts = lc.build_charts(facts, {}, _url)
    assert "Not scored" not in _chart(charts, "value")
    assert _chart(charts, "value")["Low (0\u20134)"] == (0, False)  # ordered scale stays whole
    assert lc.build_charts([], {}, _url) == []


def test_a_selected_bar_with_nothing_left_stays_clearable() -> None:
    charts = lc.build_charts(FACTS[:1], {"platform": "Cloud", "value": "none"}, _url)
    assert _chart(charts, "platform")["Cloud"] == (0, True)
    assert _chart(charts, "value")["Not scored"] == (0, True)


def test_sorting() -> None:
    assert [f.id for f in lc.filter_and_sort(FACTS, {}, "written")] == [1, 2, 3, 4, 5]
    assert [f.id for f in lc.filter_and_sort(FACTS, {}, "value")] == [1, 5, 2, 3, 4]


def test_clean_selection_ignores_junk() -> None:
    raw = {"value": "high", "published": "yesterday", "confidence": "", "platform": "x" * 41}
    assert lc.clean_selection(raw) == {"value": "high"}
    assert lc.clean_selection({"platform": " macOS "}) == {"platform": "macOS"}


def test_describe_filters() -> None:
    words = lc.describe({"confidence": "low", "platform": "Linux", "published": "week"})
    assert words == [
        ("platform", "Platform: Linux"),
        ("confidence", "Confidence: Low"),  # the old publish-date filter is ignored
    ]


def test_facts_from_odd_rows() -> None:
    row = {
        "id": 3,
        "created_at": "2026-12-08T10:00:00Z",
        "score": None,
        "published_at": None,
        "platforms": "not json",
        "confidence": None,
    }
    facts = lc.facts_from_row(row)
    assert facts.platforms == () and facts.confidence == "" and facts.score is None


# ---- The Leads page ------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = Config(
        data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False, fake_ai=True
    )
    with TestClient(create_app(config), headers=SAME_ORIGIN) as c:
        yield c


def _add_lead(
    conn: sqlite3.Connection,
    title: str,
    score: int | None,
    days: float | None,
    platforms: list[str],
    confidence: str,
    written_days_ago: float,
) -> int:
    now = datetime.now(UTC)
    article_id = None
    if days is not None:
        if not conn.execute("SELECT COUNT(*) FROM feeds").fetchone()[0]:
            conn.execute(
                "INSERT INTO feeds(title, xml_url, folder) VALUES('F', 'https://f/x', 'Blogs')"
            )
        published = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        url = f"https://f.example/{title.replace(' ', '-')}"
        article_id = conn.execute(
            "INSERT INTO articles(feed_id, url, canonical_url, title, published_at, summary, "
            "content_hash) VALUES(1, ?, ?, ?, ?, '', ?)",
            (url, url, title, published, url),
        ).lastrowid
        if score is not None:
            conn.execute(
                "INSERT INTO triage(article_id, status, score, model) VALUES(?, 'scored', ?, 'm')",
                (article_id, score),
            )
    written = (now - timedelta(days=written_days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {"draft": {"platforms": platforms, "confidence": confidence}}
    lead_id = int(
        conn.execute(
            "INSERT INTO leads(article_id, source_url, source_title, title, state, body, "
            "created_at, updated_at) VALUES(?, '', ?, ?, 'ready', ?, ?, ?)",
            (article_id, title, title, json.dumps(body), written, written),
        ).lastrowid
        or 0
    )
    conn.execute(
        "INSERT INTO lead_sources(lead_id, article_id, title, source_key) VALUES(?, ?, ?, ?)",
        (lead_id, article_id, title, f"lead:{lead_id}"),
    )
    return lead_id


def _seed(client: TestClient) -> None:
    conn = client.app.state.services.conn
    _add_lead(conn, "Mac stealer", 9, 2, ["macOS"], "high", 3)
    _add_lead(conn, "Linux miner", 6, 20, ["Linux", "macOS"], "medium", 2)
    _add_lead(conn, "Windows loader", 3, 60, ["Windows"], "low", 1)
    _add_lead(conn, "Pasted report", None, None, [], "medium", 0)


def _titles(page: str) -> list[str]:
    return re.findall(r'<h2 class="ink-card-title"><a href="/leads/\d+">([^<]+)</a>', page)


def test_leads_page_shows_charts_and_filters_by_bar(client: TestClient) -> None:
    _seed(client)
    page = html.unescape(client.get("/leads").text)
    for title in ("Hunt value", "Platform", "Confidence"):
        assert f">{title}</h2>" in page
    assert ">Article published</h2>" not in page
    assert "Pick a bar to show only those leads" in page
    assert '<a class="bar-row" href="/leads?platform=macOS">' in page
    assert '2<span class="ink-sr-only"> leads. Show only these</span>' in page

    macos = html.unescape(client.get("/leads?platform=macOS").text)
    assert _titles(macos) == ["Linux miner", "Mac stealer"]
    assert "2 leads match your filters" in macos
    assert 'class="bar-row is-selected" href="/leads?" aria-current="true"' in macos
    assert '<a class="ink-chip" href="/leads?">Platform: macOS' in macos
    assert '<input type="hidden" name="platform" value="macOS">' in macos

    both = html.unescape(client.get("/leads?platform=macOS&value=high").text)
    assert _titles(both) == ["Mac stealer"]
    assert 'href="/leads?value=high">Platform: macOS' in both  # removing one keeps the other


def test_leads_page_sorts(client: TestClient) -> None:
    _seed(client)
    assert _titles(client.get("/leads").text) == [
        "Pasted report",
        "Windows loader",
        "Linux miner",
        "Mac stealer",
    ]
    by_value = client.get("/leads?sort=value").text
    assert _titles(by_value) == ["Mac stealer", "Linux miner", "Windows loader", "Pasted report"]
    assert '<span class="chart-sort">Sorted by this</span>' in by_value
    # The old "newest articles first" sort is gone; it and junk fall back to newest leads.
    for old in ("published", "nonsense"):
        assert _titles(client.get(f"/leads?sort={old}").text)[0] == "Pasted report"


def _local_minute(moment: datetime) -> str:
    return moment.astimezone().strftime("%Y-%m-%dT%H:%M")


def test_leads_written_range(client: TestClient) -> None:
    _seed(client)  # written 3, 2, 1, and 0 days ago
    now = datetime.now(UTC)
    since = html.unescape(
        client.get("/leads", params={"from": _local_minute(now - timedelta(days=1.5))}).text
    )
    assert _titles(since) == ["Pasted report", "Windows loader"]
    assert '<a class="ink-chip" href="/leads?">Written: since ' in since

    until = html.unescape(
        client.get("/leads", params={"to": _local_minute(now - timedelta(days=1.5))}).text
    )
    assert _titles(until) == ["Linux miner", "Mac stealer"]
    assert "Written: until " in until

    # The range and the charts work together: the charts count only leads in the range.
    both = html.unescape(
        client.get(
            "/leads",
            params={"from": _local_minute(now - timedelta(days=2.5)), "platform": "macOS"},
        ).text
    )
    assert _titles(both) == ["Linux miner"]
    assert '1<span class="ink-sr-only"> lead, shown now.' in both


def test_charts_follow_search_and_status(client: TestClient) -> None:
    _seed(client)
    page = html.unescape(client.get("/leads?q=loader").text)
    assert _titles(page) == ["Windows loader"]
    assert "/leads?q=loader&amp;platform=Windows" in client.get("/leads?q=loader").text
    assert "/leads?q=loader&amp;platform=macOS" not in client.get("/leads?q=loader").text


def test_no_charts_without_leads(client: TestClient) -> None:
    page = client.get("/leads").text
    assert "No leads yet" in page
    assert 'class="charts"' not in page
