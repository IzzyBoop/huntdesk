from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from huntdesk.app import create_app, import_message
from huntdesk.config import Config
from huntdesk.feeds.opml import ImportResult
from huntdesk.settings import load_settings
from tests.conftest import FIXTURES, SAME_ORIGIN


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = Config(
        data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False, fake_ai=True
    )
    with TestClient(create_app(config), headers=SAME_ORIGIN) as c:
        yield c


def _import(client: TestClient) -> None:
    client.app.state.services.conn.execute(
        "INSERT INTO settings(key, value) VALUES('window_days', '3650')"
    )
    choose = _upload(client)
    response = client.post(choose.url.path, data={"folders": ["Blogs"], "switch_off_marked": "1"})
    assert response.status_code == 200
    assert "Added 3 feeds." in response.text


def _upload(client: TestClient, data: bytes | None = None) -> Response:
    response = client.post(
        "/feeds/import",
        files={"opml": ("subs.opml", data or (FIXTURES / "subscriptions.opml").read_bytes())},
    )
    assert response.status_code == 200
    return response


def _ticked(page: str) -> list[str]:
    return re.findall(r'name="folders" value="([^"]*)" checked', page)


def _wait_for_refresh(client: TestClient) -> None:
    for _ in range(100):
        if not client.get("/status").json()["running"]:
            return
        client.portal.call(lambda: __import__("anyio").sleep(0.05))  # let the background task run
    raise AssertionError("refresh never finished")


def test_empty_news_page_says_what_to_do(client: TestClient) -> None:
    page = client.get("/news")
    assert page.status_code == 200
    assert "Get started" in page.text
    # The test app's stand-in for Claude counts as set up.
    assert "Done: </span>Add your Claude API key" in page.text
    assert "To do: </span>Add the feeds you read" in page.text
    assert "To do: </span>Describe what you defend" in page.text
    # It can't be hidden before there are feeds.
    assert "Hide this checklist" not in page.text
    client.post("/news/hide-start")
    assert "Get started" in client.get("/news").text


def test_the_checklist_can_be_hidden_once_claude_and_feeds_are_set_up(
    client: TestClient,
) -> None:
    _import(client)
    page = client.get("/news").text
    assert "Done: </span>Add the feeds you read" in page
    assert "You have 3 feeds." in page
    assert "Hide this checklist" in page
    client.post("/news/hide-start")
    assert "Get started" not in client.get("/news").text


def test_the_checklist_goes_away_when_every_step_is_done(client: TestClient) -> None:
    _import(client)
    client.post(
        "/settings",
        data={
            "profile": "Mostly Macs.",
            "auto_triage": "true",
            "refresh_minutes": "60",
            "window_days": "30",
            "daily_cap_usd": "2",
        },
    )
    assert "Get started" not in client.get("/news").text


def test_the_checklist_asks_for_a_key_when_claude_isnt_set_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_PROFILE", "no-such-profile-for-tests")
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-config"))
    config = Config(data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False)
    with TestClient(create_app(config), headers=SAME_ORIGIN) as c:
        page = c.get("/news").text
    assert "To do: </span>Add your Claude API key" in page
    assert 'href="/settings#claude-key"' in page


def test_import_then_news_lists_articles(client: TestClient) -> None:
    _import(client)
    _wait_for_refresh(client)
    page = client.get("/news")
    assert "4 articles" in page.text
    assert "New macOS stealer abuses osascript" in page.text
    feeds = client.get("/feeds")
    assert "Example Atom Blog" in feeds.text


def test_search_filters_the_list(client: TestClient) -> None:
    _import(client)
    _wait_for_refresh(client)
    page = client.get("/news", params={"q": "LaunchAgents"})
    assert "1 article matches your filters" in page.text


def test_all_feeds_choice_and_junk_feed_values_are_ignored(client: TestClient) -> None:
    _import(client)
    _wait_for_refresh(client)
    for value in ("", "abc", "-1"):
        page = client.get("/news", params={"feed": value})
        assert page.status_code == 200
        assert "4 articles" in page.text


def test_dismiss_asks_first_then_hides_and_can_restore(client: TestClient) -> None:
    _import(client)
    _wait_for_refresh(client)
    ids = [int(i) for i in re.findall(r'name="ids" value="(\d+)"', client.get("/news").text)]
    ask = client.post("/news/dismiss", data={"ids": ids[:2]})
    assert "Dismiss 2 articles?" in ask.text
    assert client.get("/news").text.count('name="ids"') == 4  # nothing hidden yet

    done = client.post("/news/dismiss", data={"ids": ids[:2], "confirmed": "true"})
    assert "Dismissed 2 articles." in done.text
    assert "2 articles" in done.text

    restored = client.post(
        "/news/dismiss", data={"ids": ids[:2], "action": "restore", "back": "/news?dismissed=1"}
    )
    assert "Restored 2 articles." in restored.text
    assert "4 articles" in client.get("/news").text


def test_dismiss_with_nothing_selected_explains(client: TestClient) -> None:
    response = client.post("/news/dismiss", data={})
    assert "Select at least one article first." in response.text


def test_bad_opml_upload_shows_a_friendly_error(client: TestClient) -> None:
    response = client.post("/feeds/import", files={"opml": ("x.opml", b"nope")})
    assert "That file isn" in response.text


def test_cross_site_posts_are_refused(client: TestClient) -> None:
    response = client.post(
        "/feeds/refresh", headers={"origin": "https://evil.example"}, follow_redirects=False
    )
    assert response.status_code == 403


def test_null_origin_posts_are_refused(client: TestClient) -> None:
    response = client.post("/feeds/refresh", headers={"origin": "null"}, follow_redirects=False)
    assert response.status_code == 403


def test_same_origin_posts_are_accepted(client: TestClient) -> None:
    response = client.post(
        "/feeds/refresh", headers={"origin": "http://testserver"}, follow_redirects=False
    )
    assert response.status_code == 303


def test_posts_that_dont_say_where_they_came_from_are_refused(client: TestClient) -> None:
    client.headers.pop("origin", None)
    response = client.post("/feeds/refresh", follow_redirects=False)
    assert response.status_code == 403
    assert response.text == "Cross-site request refused."


def test_posts_with_only_a_referer_are_judged_by_it(client: TestClient) -> None:
    client.headers.pop("origin", None)
    own = client.post(
        "/feeds/refresh", headers={"referer": "http://testserver/feeds"}, follow_redirects=False
    )
    assert own.status_code == 303
    other = client.post(
        "/feeds/refresh", headers={"referer": "https://evil.example/x"}, follow_redirects=False
    )
    assert other.status_code == 403


@pytest.mark.parametrize(
    ("fetch_site", "status"),
    [("same-origin", 303), ("none", 303), ("same-site", 403), ("cross-site", 403)],
)
def test_posts_the_browser_marks_as_from_elsewhere_are_refused(
    client: TestClient, fetch_site: str, status: int
) -> None:
    response = client.post(
        "/feeds/refresh",
        headers={"origin": "http://testserver", "sec-fetch-site": fetch_site},
        follow_redirects=False,
    )
    assert response.status_code == status


def test_pages_still_open_without_an_origin(client: TestClient) -> None:
    client.headers.pop("origin", None)
    assert client.get("/news").status_code == 200


def test_unknown_host_header_is_refused(client: TestClient) -> None:
    response = client.get("/news", headers={"host": "attacker.example"})
    assert response.status_code == 400


def test_security_headers_are_set(client: TestClient) -> None:
    headers = client.get("/news").headers
    assert "default-src 'none'" in headers["content-security-policy"]
    assert "script-src 'self'" in headers["content-security-policy"]
    assert headers["referrer-policy"] == "same-origin"


def test_import_message_reads_naturally() -> None:
    one = ImportResult(
        added=1,
        already_there=1,
        added_disabled=1,
        left_out_by_folder={"Tools": 1, "": 2},
        unreadable=1,
    )
    text = import_message(one)
    assert "Added 1 feed." in text
    assert "1 feed with “[DO NOT USE]” in its name was added switched off." in text
    assert "1 feed was already here" in text
    assert (
        "Left out 3 feeds in folders you didn\u2019t pick: Tools (1), Not in a folder (2)." in text
    )
    assert "Skipped 1 feed whose address Hunt Desk couldn\u2019t read." in text
    none = ImportResult(added=0, already_there=3, added_disabled=0, left_out_by_folder={})
    assert import_message(none).startswith("No new feeds to add.")


def test_a_first_import_offers_every_folder_ticked(client: TestClient) -> None:
    page = _upload(client).text
    assert "Choose what to import" in page
    assert _ticked(page) == ["Blogs", "Rules", "Tools"]
    assert "Every folder is ticked." in page
    # The parked-feed option is offered because the file has one, but is off by default.
    assert 'name="switch_off_marked" value="1" >' in page
    assert "Add the 1 feed with “[DO NOT USE]” in its name switched off" in page


def test_importing_again_ticks_only_the_folders_already_used(client: TestClient) -> None:
    _import(client)
    page = _upload(client).text
    assert _ticked(page) == ["Blogs"]
    assert "Folders you already have feeds from are ticked." in page
    assert "3 already here" in page
    # Last time's choice about parked feeds is remembered.
    assert 'name="switch_off_marked" value="1" checked>' in page


def test_existing_parked_feeds_switch_the_option_on(client: TestClient) -> None:
    client.app.state.services.conn.execute(
        "INSERT INTO feeds(title, xml_url, folder, enabled) "
        "VALUES('[DO NOT USE] Mine', 'https://mine.example/rss', 'Blogs', 0)"
    )
    page = _upload(client).text
    assert 'name="switch_off_marked" value="1" checked>' in page


def test_importing_with_no_folder_picked_asks_again(client: TestClient) -> None:
    choose = _upload(client)
    response = client.post(choose.url.path, data={})
    assert response.status_code == 400
    assert "Pick at least one folder to import." in response.text
    assert client.app.state.services.conn.execute("SELECT COUNT(*) FROM feeds").fetchone()[0] == 0


def test_an_unknown_or_used_import_says_to_choose_the_file_again(client: TestClient) -> None:
    choose = _upload(client)
    client.post(choose.url.path, data={"folders": ["Blogs"]})
    for response in (client.get(choose.url.path), client.post(choose.url.path, data={})):
        assert "That import has expired. Choose the file again." in response.text
    assert client.app.state.services.conn.execute("SELECT COUNT(*) FROM feeds").fetchone()[0] == 3


def test_a_file_with_no_feeds_says_so(client: TestClient) -> None:
    response = _upload(client, b"<opml><body><outline text='Empty'/></body></opml>")
    assert "That file has no feeds in it." in response.text


def test_new_articles_get_scored_after_a_check(client: TestClient) -> None:
    _import(client)
    _wait_for_refresh(client)
    page = client.get("/news", params={"sort": "score"})
    assert "Not scored yet" not in page.text
    assert "Why:" in page.text
    # FakeAI scores the macOS stealer highest, so it leads when sorted by score.
    first_title = re.search(r'class="ink-card-title"><a [^>]*>([^<]+)<', page.text).group(1)
    assert "macOS stealer" in first_title


def test_value_and_platform_filters(client: TestClient) -> None:
    _import(client)
    _wait_for_refresh(client)
    mac = client.get("/news", params={"platform": "macOS"})
    assert "2 articles match your filters" in mac.text
    high = client.get("/news", params={"value": "high"})
    assert "1 article matches your filters" in high.text
    # Unknown values, and the old Score menu's "min", are ignored rather than errors.
    junk = client.get("/news", params={"platform": "Amiga", "min": 3, "sort": "x"})
    assert "4 articles" in junk.text


def test_settings_save_and_show(client: TestClient) -> None:
    page = client.get("/settings")
    assert "Your environment" in page.text
    saved = client.post(
        "/settings",
        data={
            "profile": "Mostly macOS, Cortex XDR",
            "auto_triage": "true",
            "refresh_minutes": "30",
            "window_days": "14",
            "daily_cap_usd": "2.5",
        },
    )
    assert "Settings saved." in saved.text
    assert "Mostly macOS, Cortex XDR" in saved.text
    assert 'value="2.50"' in saved.text
    assert "Write a lead automatically" not in saved.text
    assert "Claude never writes a lead on its own" in saved.text


def test_scoring_without_claude_explains_how_to_connect(tmp_path: Path) -> None:
    config = Config(data_dir=tmp_path, fixture_dir=None, run_scheduler=False)
    with TestClient(create_app(config), headers=SAME_ORIGIN) as c:
        services = c.app.state.services
        services.triage._ai = None
        services.ai_problem = "Claude isn't signed in. Run `ant auth login`."
        response = c.post("/triage/run")
        assert "ant auth login" in response.text


def test_unknown_address_gets_a_friendly_page(client: TestClient) -> None:
    response = client.get("/nothing-here")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "That page isn\u2019t here" in response.text
    assert 'href="/news"' in response.text
    # A missing static file stays a plain 404, and so do other errors.
    assert client.get("/static/nope.css").status_code == 404
    assert "That page" not in client.get("/static/nope.css").text
    assert client.put("/news").status_code == 405


def test_a_new_install_starts_with_a_low_daily_limit(conn) -> None:
    assert load_settings(conn).daily_cap_usd == 2.0
    # A limit someone already chose is kept.
    conn.execute("INSERT INTO settings(key, value) VALUES('daily_cap_usd', '5.0')")
    assert load_settings(conn).daily_cap_usd == 5.0


def test_news_says_what_a_lead_costs_and_todays_spend(client: TestClient) -> None:
    _import(client)
    _wait_for_refresh(client)
    page = client.get("/news").text
    assert "Writing a lead uses Claude Opus and usually costs 20 to 50 cents." in page
    assert "Today\u2019s Claude spend is $0.00 of your $2.00 daily limit" in page
    buttons = re.findall(r"<button[^>]*/lead\" formmethod=\"post\"[^>]*>", page)
    assert buttons
    assert all('aria-describedby="lead-help"' in b for b in buttons)


def test_the_favicon_wears_inks_colours(client: TestClient) -> None:
    """The tab icon is the top bar's magnifier in Ink's orange on black, not the old teal."""
    page = client.get("/news").text
    assert '<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">' in page
    icon = client.get("/static/favicon.svg")
    assert icon.status_code == 200
    assert icon.headers["content-type"].startswith("image/svg+xml")
    assert "#ce5e32" in icon.text  # Ink's sun
    assert 'fill="#000"' in icon.text  # Ink's black paper
    assert "#0b6e69" not in icon.text  # the old teal
