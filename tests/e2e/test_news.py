from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from playwright.sync_api import Page, expect

from tests.e2e.helpers import expect_charts_line_up, expect_chips_at_the_right_edge


def open_import(page: Page, server: str, opml_path: Path) -> None:
    """Choose the feed list on the Feeds page and go on to the folder choice."""
    page.goto(f"{server}/feeds")
    page.get_by_label("OPML file").set_input_files(str(opml_path))
    page.get_by_role("button", name="Choose folders").click()
    expect(page.get_by_role("heading", name="Choose what to import")).to_be_visible()


def _import_and_wait(page: Page, server: str, opml_path: Path) -> None:
    open_import(page, server, opml_path)
    # A first import ticks every folder; keep just the blogs, and park the "[DO NOT USE]" one.
    page.get_by_role("checkbox", name=re.compile("^Rules")).uncheck()
    page.get_by_role("checkbox", name=re.compile("^Tools")).uncheck()
    expect(page.get_by_role("checkbox", name=re.compile("^Blogs 3 feeds"))).to_be_checked()
    page.get_by_role("checkbox", name=re.compile("DO NOT USE")).check()
    page.get_by_role("button", name="Import").click()
    result = page.get_by_role("status", name="Result")
    expect(result).to_contain_text("Added 3 feeds.")
    expect(result).to_contain_text(
        "Left out 3 feeds in folders you didn\u2019t pick: Rules (1), Tools (2)."
    )
    # A separate live region follows the first feed check and says when it's done.
    progress = page.get_by_role("status", name="Activity")
    expect(progress).to_contain_text("Done. 4 new articles from 2 feeds.", timeout=15000)
    expect(progress).to_contain_text("Scored 4 articles.", timeout=15000)


def test_import_feeds_and_read_the_news(page: Page, server: str, opml_path: Path) -> None:
    page.goto(f"{server}/news")
    start = page.get_by_role("region", name="Get started")
    expect(start.get_by_role("listitem")).to_have_text(
        [
            re.compile("^Done: Add your Claude API key"),
            re.compile("^To do: Add the feeds you read"),
            re.compile("^To do: Describe what you defend"),
        ]
    )

    _import_and_wait(page, server, opml_path)
    expect(page.get_by_role("switch", name=re.compile(r"Old Blog: off"))).to_be_visible()

    # Importing the same file again ticks only the folder already used, and adds nothing.
    open_import(page, server, opml_path)
    expect(page.get_by_role("checkbox", name=re.compile("^Blogs"))).to_be_checked()
    expect(page.get_by_role("checkbox", name=re.compile("^Rules"))).not_to_be_checked()
    expect(page.get_by_text("3 already here")).to_be_visible()
    page.get_by_role("checkbox", name=re.compile("^Blogs")).uncheck()
    page.get_by_role("button", name="Import").click()
    expect(page.get_by_role("alert")).to_have_text("Pick at least one folder to import.")
    page.get_by_role("checkbox", name=re.compile("^Blogs")).check()
    page.get_by_role("button", name="Import").click()
    expect(page.get_by_role("status", name="Result")).to_contain_text(
        "No new feeds to add. 3 feeds were already here and left as they are."
    )

    # Before writing a lead, News says what one costs and how much of today's limit is used.
    page.goto(f"{server}/news")
    expect(page.locator("#lead-help")).to_contain_text(
        "Writing a lead uses Claude Opus and usually costs 20 to 50 cents."
    )
    expect(page.locator("#lead-help")).to_contain_text("of your $2.00 daily limit")
    write = page.get_by_role("button", name=re.compile("^Write lead for")).first
    expect(write).to_have_accessible_description(re.compile("usually costs 20 to 50 cents"))

    # With feeds in, the checklist ticks that step off and can be hidden.
    expect(start.get_by_role("listitem").nth(1)).to_contain_text("Done: Add the feeds you read")
    start.get_by_role("button", name="Hide this checklist").click()
    expect(page.get_by_role("region", name="Get started")).to_have_count(0)

    page.get_by_role("link", name="News", exact=True).click()
    expect(page.locator(".page-head p")).to_have_text(re.compile(r"^4 articles\."))
    first = page.locator(".card-title").first
    expect(first).to_have_text("Hunting for suspicious LaunchAgents")  # newest first

    page.get_by_label("Search", exact=True).fill("osascript")
    page.get_by_role("button", name="Apply").click()
    expect(page.get_by_text("1 article matches your filters.")).to_be_visible()


def test_bulk_dismiss_confirms_and_can_be_undone(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")

    page.get_by_label("Select all on this page").check()
    expect(page.get_by_text("4 selected")).to_be_visible()
    page.get_by_role("button", name="Dismiss selected").click()

    expect(page.get_by_role("heading", name="Dismiss 4 articles?")).to_be_visible()
    page.get_by_role("button", name="Dismiss 4").click()
    expect(page.get_by_role("status", name="Result")).to_contain_text("Dismissed 4 articles.")
    expect(page.get_by_role("heading", name="No articles yet")).to_be_visible()

    page.get_by_role("link", name="See dismissed articles").click()
    expect(page.get_by_role("heading", name="Dismissed news")).to_be_visible()
    page.get_by_label("Select all on this page").check()
    page.get_by_role("button", name="Restore selected").click()
    expect(page.get_by_role("status", name="Result")).to_contain_text("Restored 4 articles.")


def test_theme_toggle_cycles_and_is_remembered(page: Page, server: str) -> None:
    page.goto(f"{server}/news")
    toggle = page.get_by_role("button", name="Theme:")
    expect(toggle).to_have_text("Theme: system")
    toggle.click()
    expect(toggle).to_have_text("Theme: light")
    toggle.click()
    expect(toggle).to_have_text("Theme: dark")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")


def test_scores_show_and_sort_and_filter(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    expect(page.get_by_text("Not scored yet")).to_have_count(0)
    page.get_by_label("Sort").select_option("score")
    page.get_by_role("button", name="Apply").click()
    first = page.locator(".card").first
    expect(first.locator(".card-title")).to_contain_text("macOS stealer")
    expect(first.locator(".score")).to_contain_text("High")
    expect_chips_at_the_right_edge(page, ".score")
    expect(first.get_by_role("link", name="T1059.002")).to_have_attribute(
        "href", "https://attack.mitre.org/techniques/T1059/002/"
    )

    platform = page.locator("details.charts").get_by_role("region", name="Platform")
    platform.get_by_role("link", name="macOS 2 articles. Show only these").click()
    expect(page.get_by_text("2 articles match your filters.")).to_be_visible()
    expect(page.get_by_label("Sort")).to_have_value("score")  # the sort is kept


def test_settings_are_saved(page: Page, server: str) -> None:
    page.goto(f"{server}/settings")
    # Save is pinned to the bottom of the window, so it's in reach without scrolling, and it
    # comes after everything else on the page rather than in the middle of it.
    save = page.get_by_role("button", name="Save settings")
    expect(save).to_be_in_viewport()
    last = "() => document.querySelector('main').lastElementChild.className"
    assert page.evaluate(last) == "save-bar"
    page.get_by_label("About your environment").fill("Mostly Macs with Cortex XDR.")
    page.get_by_label("Daily limit (US$)").fill("3")
    save.click()
    expect(page.get_by_role("status", name="Result")).to_contain_text("Settings saved.")
    expect(page.get_by_label("About your environment")).to_have_value(
        "Mostly Macs with Cortex XDR."
    )
    expect(page.get_by_label("Daily limit (US$)")).to_have_value("3.00")


def test_news_charts_filter_and_sort(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    charts = page.locator("details.charts")
    expect(charts.get_by_role("heading")).to_have_text(["Hunt value", "Platform"])
    expect_charts_line_up(page)
    platform = charts.get_by_role("region", name="Platform")
    platform.get_by_role("link", name="macOS 2 articles. Show only these").click()
    expect(page.locator(".page-head p")).to_contain_text("2 articles match your filters")
    # A search keeps the chart's choice.
    page.get_by_label("Search", exact=True).fill("stealer")
    page.get_by_role("button", name="Apply").click()
    expect(page.locator(".page-head p")).to_contain_text("1 article matches your filters")
    page.get_by_role("link", name="Platform: macOS (remove this filter)").click()
    page.get_by_role("link", name="Clear").click()
    expect(page.locator(".page-head p")).to_have_text(re.compile(r"^4 articles\."))

    page.get_by_label("Feed").select_option(label="Example Atom Blog")
    page.get_by_role("button", name="Apply").click()
    expect(page.locator(".card-title")).to_have_text(["Hunting for suspicious LaunchAgents"])
    page.get_by_role("link", name="Feed: Example Atom Blog (remove this filter)").click()
    expect(page.locator(".page-head p")).to_have_text(re.compile(r"^4 articles\."))

    charts.get_by_role("region", name="Hunt value").get_by_role("link", name="Sort by this").click()
    expect(page.get_by_label("Sort")).to_have_value("score")


def _local(moment: datetime) -> str:
    return moment.astimezone().strftime("%Y-%m-%dT%H:%M")


def test_news_published_range_with_the_date_pickers(
    page: Page, server: str, opml_path: Path
) -> None:
    _import_and_wait(page, server, opml_path)  # articles from 3, 2, and 1 days and 5 hours ago
    page.goto(f"{server}/news")
    now = datetime.now(UTC)
    page.get_by_label("Published from").fill(_local(now - timedelta(days=2.5)))
    page.get_by_label("Published to").fill(_local(now - timedelta(hours=12)))
    page.get_by_role("button", name="Apply").click()
    expect(page.locator(".page-head p")).to_contain_text("2 articles match your filters")
    chip = page.get_by_role("link", name=re.compile(r"^Published: .+ to .+\(remove this filter\)$"))
    expect(chip).to_be_visible()
    # The pickers keep what was typed, and the charts count only that range.
    expect(page.get_by_label("Published from")).to_have_value(_local(now - timedelta(days=2.5)))
    value = page.locator("details.charts").get_by_role("region", name="Hunt value")
    expect(value.locator(".bar-count")).to_have_text([re.compile(r"^\d")] * 3)
    chip.click()
    expect(page.locator(".page-head p")).to_have_text(re.compile(r"^4 articles\."))
    expect(page.get_by_label("Published from")).to_have_value("")

    page.get_by_role("link", name="Last 7 days").click()
    expect(page.get_by_role("link", name=re.compile(r"^Published: since "))).to_be_visible()
    expect(page.locator(".page-head p")).to_contain_text("4 articles match your filters")


def test_add_one_feed_by_its_address(page: Page, server: str) -> None:
    page.goto(f"{server}/feeds")
    expect(page.get_by_text("Add a feed or import an OPML file above")).to_be_visible()

    # A page with no feed: the problem is explained and what was typed stays.
    page.get_by_label("Feed address").fill("https://news.example.net/about")
    page.get_by_label("Name (optional)").fill("Vendor Labs")
    page.get_by_role("button", name="Add feed").click()
    expect(page.get_by_role("alert")).to_contain_text("doesn't say where its feed is")
    expect(page.get_by_label("Feed address")).to_have_value("https://news.example.net/about")
    expect(page.get_by_label("Name (optional)")).to_have_value("Vendor Labs")

    # The blog's home page names its feed, so that works.
    page.get_by_label("Feed address").fill("https://news.example.net/")
    page.get_by_role("button", name="Add feed").click()
    expect(page.get_by_role("status", name="Result")).to_have_text(
        "Added “Vendor Labs”. Fetching its articles now."
    )
    expect(page.locator(".feed-title")).to_have_text(["Vendor Labs"])
    expect(page.get_by_text("https://news.example.net/feed.xml")).to_be_visible()

    page.goto(f"{server}/news")
    expect(
        page.get_by_role("link", name="Loader drops Rust backdoor through fake installer")
    ).to_be_visible(timeout=15000)

    # Adding it again changes nothing.
    page.goto(f"{server}/feeds")
    page.get_by_label("Feed address").fill("https://news.example.net/feed.xml")
    page.get_by_role("button", name="Add feed").click()
    expect(page.get_by_role("status", name="Result")).to_have_text(
        "You already have “Vendor Labs”, so nothing was added."
    )
    expect(page.locator(".page-head p")).to_contain_text("1 feed \u00b7 1 switched on")
