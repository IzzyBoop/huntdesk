from __future__ import annotations

import html
import re
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from huntdesk import news_charts as nc
from huntdesk.charts import Chart
from tests.unit.test_app import _import, _wait_for_refresh, client  # noqa: F401

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def _iso(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _a(
    article_id: int,
    hours: float,
    score: int | None = None,
    platforms: tuple[str, ...] = (),
) -> nc.ArticleFacts:
    return nc.ArticleFacts(article_id, _iso(hours), score, platforms)


def _url(chart: str, bar: str | None) -> str:
    return f"{chart}={bar or ''}"


def _chart(charts: list[Chart], key: str) -> dict[str, tuple[int, bool]]:
    chart = next(c for c in charts if c.key == key)
    return {b.label: (b.count, b.selected) for b in chart.bars}


FACTS = [
    _a(1, 2, 9, ("macOS",)),
    _a(2, 30, 6, ("Windows", "macOS")),
    _a(3, 100, 3, ("Windows",)),
    _a(4, 300, None),
    _a(5, 24 * 40, 8, ("Linux",)),
]


def test_news_charts_are_hunt_value_and_platform() -> None:
    charts = nc.build_charts(FACTS, {}, _url)
    assert [c.key for c in charts] == ["value", "platform"]
    assert _chart(charts, "value") == {
        "High (8\u201310)": (2, False),
        "Medium (5\u20137)": (1, False),
        "Low (0\u20134)": (1, False),
        "Not scored": (1, False),
    }
    assert list(_chart(charts, "platform")) == ["macOS", "Windows", "Linux", "Not stated"]


def test_news_filter_and_sort() -> None:
    shown = nc.filter_and_sort(FACTS, {"platform": "Windows"}, "new")
    assert [a.id for a in shown] == [2, 3]
    by_score = nc.filter_and_sort(FACTS, {}, "score")
    assert [a.id for a in by_score] == [1, 5, 2, 3, 4]


def test_news_clean_selection() -> None:
    # The old publish-date and feed chart values are dropped: those are filtered elsewhere now.
    raw = {"platform": "Amiga", "feed": "12", "value": "high", "published": "day"}
    assert nc.clean_selection(raw) == {"value": "high"}
    assert nc.clean_selection({"platform": "Not stated"}) == {"platform": "Not stated"}


def test_news_chips() -> None:
    assert nc.describe({"value": "none", "platform": "macOS"}) == [
        ("value", "Hunt value: Not scored"),
        ("platform", "Platform: macOS"),
    ]


# ---- The News page ------------------------------------------------------------------------


def _titles(page: str) -> list[str]:
    return [
        html.unescape(t)
        for t in re.findall(r'<h2 class="ink-card-title">\s*<a [^>]*>([^<]+)</a>', page)
    ]


def test_news_page_has_two_charts_and_they_filter(client: TestClient) -> None:  # noqa: F811
    _import(client)
    _wait_for_refresh(client)
    page = html.unescape(client.get("/news").text)
    for title in ("Hunt value", "Platform"):
        assert f">{title}</h2>" in page
    for gone in ("Published", "Feed"):
        assert f">{gone}</h2>" not in page
    assert "Pick a bar to show only those articles" in page
    assert '<a class="bar-row" href="/news?platform=macOS">' in page

    mac = html.unescape(client.get("/news?platform=macOS").text)
    assert "2 articles match your filters" in mac
    assert '<a class="ink-chip" href="/news?">Platform: macOS' in mac
    # The platform chart still offers the other platforms to switch to, and the form keeps
    # the choice when you search.
    assert 'class="bar-row is-selected" href="/news?" aria-current="true"' in mac
    assert '<input type="hidden" name="platform" value="macOS">' in mac


def test_news_feed_menu_filters_and_gets_a_chip(client: TestClient) -> None:  # noqa: F811
    _import(client)
    _wait_for_refresh(client)
    feed_id = client.app.state.services.conn.execute(
        "SELECT id FROM feeds WHERE title = 'Example Atom Blog'"
    ).fetchone()[0]
    atom = html.unescape(client.get(f"/news?feed={feed_id}").text)
    assert "1 article matches your filters" in atom
    assert '<a class="ink-chip" href="/news?">Feed: Example Atom Blog' in atom
    assert f'<option value="{feed_id}" selected>Example Atom Blog</option>' in atom
    # A feed that doesn't exist, or isn't a number, is ignored.
    for junk in ("99999", "abc", "-1"):
        assert "4 articles." in client.get(f"/news?feed={junk}").text


def _local_minute(stamp: str) -> str:
    return (
        datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%dT%H:%M")
    )


def test_news_published_range(client: TestClient) -> None:  # noqa: F811
    _import(client)
    _wait_for_refresh(client)
    rows = client.app.state.services.conn.execute(
        "SELECT title, published_at FROM articles ORDER BY published_at"
    ).fetchall()
    oldest, newest = rows[0], rows[-1]

    # From and To are local times, and the To minute is included.
    one = _local_minute(oldest["published_at"])
    page = html.unescape(client.get("/news", params={"from": one, "to": one}).text)
    assert _titles(page) == [oldest["title"]]
    assert "1 article matches your filters" in page
    assert f'name="from" value="{one}"' in page and f'name="to" value="{one}"' in page
    assert '<a class="ink-chip" href="/news?">Published: ' in page

    since = html.unescape(
        client.get("/news", params={"from": _local_minute(newest["published_at"])}).text
    )
    assert newest["title"] in _titles(since)
    assert oldest["title"] not in _titles(since)
    assert "Published: since " in since

    # Junk dates are ignored rather than hiding everything.
    junk = html.unescape(client.get("/news", params={"from": "yesterday", "to": "soon"}).text)
    assert "4 articles." in junk
    assert 'name="from" value=""' in junk


def test_news_quick_ranges_dismissed_link_and_page_size(client: TestClient) -> None:  # noqa: F811
    _import(client)
    _wait_for_refresh(client)
    page = html.unescape(client.get("/news?q=a").text)
    quick = re.findall(r'<a href="(/news\?[^"]*)">Last 24 hours</a>', page)
    assert quick and "q=a" in quick[0] and "from=" in quick[0]
    assert '<a href="/news?q=a&dismissed=1">See dismissed articles</a>' in page
    gone = html.unescape(client.get("/news?dismissed=1").text)
    assert '<a href="/news?">Back to the news</a>' in gone
    assert '<input type="hidden" name="dismissed" value="1">' in gone


def test_news_sort_links(client: TestClient) -> None:  # noqa: F811
    _import(client)
    _wait_for_refresh(client)
    page = client.get("/news").text
    assert 'href="/news?sort=score">Sort by this</a>' in page
    by_score = client.get("/news?sort=score").text
    assert '<span class="chart-sort">Sorted by this</span>' in by_score
