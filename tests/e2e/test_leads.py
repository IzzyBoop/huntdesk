from __future__ import annotations

import re
from pathlib import Path

import py7zr
from playwright.sync_api import BrowserContext, Page, Route, expect

from tests.e2e.helpers import expect_charts_line_up, expect_chips_at_the_right_edge
from tests.e2e.test_news import _import_and_wait

STEALER = "New macOS stealer abuses osascript to grab Keychain data"


def test_write_a_lead_and_read_every_tab(
    page: Page, context: BrowserContext, server: str, opml_path: Path
) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/leads")
    expect(page.get_by_role("heading", name="No leads yet")).to_be_visible()

    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()

    # The fake writer takes 1.5 seconds, so the progress panel shows first, then the page
    # reloads itself with the finished lead.
    expect(page.get_by_role("heading", name="Writing this lead")).to_be_visible()
    expect(page.get_by_role("heading", name=f"Hunt: {STEALER}")).to_be_visible(timeout=15000)
    expect(page.get_by_text("Read in full")).to_be_visible()
    expect(page.get_by_role("link", name="Overview")).to_have_attribute("aria-current", "page")
    # Long technique names and descriptions wrap inside their box.
    techniques = page.get_by_role("region", name="ATT&CK techniques")
    expect(techniques.get_by_text("Command and Scripting Interpreter: AppleScript")).to_be_visible()
    assert techniques.evaluate("s => s.scrollWidth <= s.clientWidth"), "techniques overflow"

    tabs = page.get_by_role("navigation", name="Lead sections")
    tabs.get_by_role("link", name="Hunt process").click()
    expect(page.get_by_text("Sweep for stdin-fed osascript")).to_be_visible()

    tabs.get_by_role("link", name="IOCs").click()
    expect(page.get_by_text("45[.]83[.]12[.]7", exact=True)).to_be_visible()
    expect(page.get_by_text("Suggested by Claude")).to_be_visible()
    context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.get_by_role("button", name="Copy all (defanged)").click()
    expect(page.get_by_role("status", name="Result")).to_have_text("Copied to the clipboard.")
    copied = page.evaluate("navigator.clipboard.readText()")
    assert "45[.]83[.]12[.]7" in copied
    with page.expect_download() as download:
        page.get_by_role("link", name="Download CSV").click()
    assert download.value.suggested_filename.endswith("-iocs.csv")

    # Sigma rules and XQL queries are only written when asked for.
    tabs.get_by_role("link", name="Sigma").click()
    expect(page.get_by_role("heading", name="No Sigma rules yet")).to_be_visible()
    page.get_by_role("button", name="Write Sigma rules", exact=True).click()
    expect(page.get_by_text("Passes pySigma checks")).to_have_count(2, timeout=15000)
    expect(page.get_by_text("Review these rules before you run them.")).to_be_visible()

    tabs.get_by_role("link", name="XQL").click()
    expect(page.get_by_role("heading", name="No XQL queries yet")).to_be_visible()
    page.get_by_role("button", name="Write XQL queries", exact=True).click()
    expect(page.get_by_text("Unvalidated: Hunt Desk can only check")).to_be_visible(timeout=15000)
    expect(page.get_by_text("Review these queries before you run them.")).to_be_visible()
    expect(page.locator(".review-note")).to_contain_text("Palo Alto Networks Cortex XDR")
    expect(page.get_by_text("Check fields")).to_be_visible()

    # Status, then back to the news card, which now opens the lead.
    page.get_by_label("Status").select_option("hunting")
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_role("status", name="Result")).to_have_text("Marked as Hunting.")
    page.get_by_role("link", name="News", exact=True).click()
    expect(page.get_by_role("link", name="Open lead")).to_be_visible()


def test_writing_page_recovers_when_a_progress_check_never_answers(
    page: Page, server: str, opml_path: Path
) -> None:
    # The first progress check hangs for good, as if the connection had died. The page must
    # give up on it and keep checking, or someone watching it would wait forever.
    held: list[Route] = []

    def hold_first(route: Route) -> None:
        if not held:
            held.append(route)
            return
        route.continue_()

    page.route("**/leads/*/progress", hold_first)
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    expect(page.get_by_role("heading", name="Writing this lead")).to_be_visible()
    expect(page.get_by_role("heading", name=f"Hunt: {STEALER}")).to_be_visible(timeout=20000)
    assert held, "the first progress check should have been held"


def test_writing_page_says_so_when_hunt_desk_stops_answering(
    page: Page, server: str, opml_path: Path
) -> None:
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    page.route("**/leads/*/progress", hold)
    page.clock.install()
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    stalled = page.get_by_text("Hunt Desk hasn\u2019t answered for a while.")
    expect(page.get_by_role("heading", name="Writing this lead")).to_be_visible()
    expect(stalled).to_be_hidden()

    page.clock.run_for("00:45")
    expect(stalled).to_be_visible()

    # Once it answers again, the page carries on by itself.
    page.unroute("**/leads/*/progress")
    page.clock.run_for("00:05")
    expect(page.get_by_role("heading", name=f"Hunt: {STEALER}")).to_be_visible(timeout=20000)
    expect(stalled).to_have_count(0)


def test_leads_list_and_delete_with_confirmation(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    expect(page.get_by_role("heading", name=f"Hunt: {STEALER}")).to_be_visible(timeout=15000)

    page.get_by_role("link", name="Leads", exact=True).click()
    expect(page.locator(".page-head p")).to_contain_text("1 lead.")
    page.get_by_label("Select all on this page").check()
    page.get_by_label("With selected leads").select_option("delete")
    page.get_by_role("button", name="Apply", exact=True).last.click()

    expect(page.get_by_role("heading", name="Delete 1 lead?")).to_be_visible()
    page.get_by_role("button", name="Delete 1").click()
    expect(page.get_by_role("status", name="Result")).to_have_text("Deleted 1 lead.")
    expect(page.get_by_role("heading", name="No leads yet")).to_be_visible()


def test_new_lead_from_a_link_and_from_pasted_text(page: Page, server: str) -> None:
    page.goto(f"{server}/leads")
    page.get_by_role("link", name="Write one from a link or text").click()
    expect(page.get_by_role("heading", name="New lead")).to_be_visible()

    # Nothing filled in: a clear message, and nothing is written.
    page.get_by_role("button", name="Write lead").click()
    expect(page.get_by_role("alert")).to_have_text(
        "Paste a link to the article, or paste its text."
    )

    page.get_by_label("Link to the article").fill("https://blog.example.org/reports/loader")
    page.get_by_role("button", name="Write lead").click()
    expect(page.get_by_role("heading", name="Writing this lead")).to_be_visible()
    expect(
        page.get_by_role(
            "heading", name="Hunt: Inside a new Windows loader that abuses signed drivers"
        )
    ).to_be_visible(timeout=15000)
    expect(page.get_by_text("Read in full")).to_be_visible()

    page.goto(f"{server}/leads/new")
    page.get_by_label("Paste the article").fill(
        "A vendor report on a macOS loader that shows a fake password prompt with osascript, "
        "saves the password to /tmp/.pw, and sends it to evil-collector[.]com. It persists with "
        "a LaunchAgent named com.update.agent.plist and beacons every ten minutes."
    )
    page.get_by_label("Title for pasted text (optional)").fill("Vendor report")
    page.get_by_role("button", name="Write lead").click()
    expect(page.get_by_role("heading", name="Hunt: Vendor report")).to_be_visible(timeout=15000)
    expect(page.get_by_text("Text you pasted")).to_be_visible()

    page.get_by_role("link", name="← All leads").click()
    expect(page.locator(".ink-card-title")).to_have_count(2)


def test_matching_queries_and_more_sigma_rules(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    expect(page.get_by_role("heading", name=f"Hunt: {STEALER}")).to_be_visible(timeout=15000)
    tabs = page.get_by_role("navigation", name="Lead sections")

    tabs.get_by_role("link", name="Sigma").click()
    page.get_by_role("button", name="Write Sigma rules", exact=True).click()
    expect(page.get_by_role("heading", name="Stdin JXA")).to_be_visible(timeout=15000)
    tabs.get_by_role("link", name="XQL").click()
    page.get_by_role("button", name="Write XQL queries", exact=True).click()
    expect(page.get_by_role("heading", name="Sweep")).to_be_visible(timeout=15000)

    # Sigma rule → matching XQL: the page shows progress, then lands on the new query.
    tabs.get_by_role("link", name="Sigma").click()
    page.get_by_role("button", name="Write matching XQL for “Stdin JXA”").click()
    busy = page.get_by_role("region", name="Claude is working on this lead")
    expect(busy).to_contain_text("Claude is writing a matching XQL query…")
    expect(page.get_by_role("heading", name="Matching query")).to_be_visible(timeout=15000)
    expect(page.get_by_text("Written from Sigma rule:")).to_be_visible()
    expect(page.get_by_role("status", name="Activity")).to_contain_text(
        "Added a matching XQL query"
    )
    page.get_by_role("link", name="Stdin JXA").click()
    expect(page.get_by_text("Matching XQL query:")).to_be_visible()
    expect(page.get_by_role("button", name="Write matching XQL for “Stdin JXA”")).to_have_count(0)

    # XQL query → matching Sigma rule.
    tabs.get_by_role("link", name="XQL").click()
    page.get_by_role("button", name="Write matching Sigma rule for “Sweep”").click()
    expect(page.get_by_role("heading", name="Matching rule")).to_be_visible(timeout=15000)
    expect(page.get_by_text("Written from XQL query:")).to_be_visible()

    # More Sigma rules: two more, both passing (one after Claude's fix).
    page.get_by_role("button", name="Write more Sigma rules").click()
    expect(page.get_by_role("heading", name="Extra broken rule")).to_be_visible(timeout=15000)
    expect(page.get_by_role("heading", name="Extra persistence rule")).to_be_visible()
    expect(page.get_by_text("Passes pySigma checks")).to_have_count(5)


def test_export_hunt_packages(page: Page, server: str, opml_path: Path, tmp_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    expect(page.get_by_role("heading", name=f"Hunt: {STEALER}")).to_be_visible(timeout=15000)

    page.get_by_role("link", name="Sigma").click()
    page.get_by_role("button", name="Write Sigma rules", exact=True).click()
    expect(page.get_by_text("Passes pySigma checks")).to_have_count(2, timeout=15000)

    # One lead, no password.
    page.get_by_role("link", name="Export package…").click()
    expect(page.get_by_role("heading", name=f"Export “Hunt: {STEALER}”")).to_be_visible()
    with page.expect_download() as download:
        page.get_by_role("button", name="Download package").click()
    assert download.value.suggested_filename.startswith("hunt-new-macos-stealer")
    single = tmp_path / "single.7z"
    download.value.save_as(single)
    with py7zr.SevenZipFile(single, "r") as archive:
        names = archive.getnames()
    assert any(n.endswith("/README.md") for n in names)
    assert any(n.endswith(".yml") for n in names)

    # Mismatched passwords are caught before anything downloads.
    page.get_by_label("Password", exact=True).fill("correct horse")
    page.get_by_label("Type it again").fill("correct hose")
    page.get_by_role("button", name="Download package").click()
    expect(page.get_by_role("alert")).to_have_text(
        "The two passwords don't match. Type them again."
    )

    # Several leads from the list, with a password.
    page.goto(f"{server}/news")
    page.get_by_role("button", name="Write lead for").first.click()
    expect(page.get_by_role("link", name="Export package…")).to_be_visible(timeout=15000)
    page.get_by_role("link", name="Leads", exact=True).click()
    page.get_by_label("Select all on this page").check()
    page.get_by_label("With selected leads").select_option("export")
    page.get_by_role("button", name="Apply", exact=True).last.click()
    expect(page.get_by_role("heading", name="Export 2 leads")).to_be_visible()
    page.get_by_label("Password", exact=True).fill("correct horse")
    page.get_by_label("Type it again").fill("correct horse")
    with page.expect_download() as download:
        page.get_by_role("button", name="Download package").click()
    assert download.value.suggested_filename.startswith("hunt-leads-")
    several = tmp_path / "several.7z"
    download.value.save_as(several)
    with py7zr.SevenZipFile(several, "r", password="correct horse") as archive:
        folders = {n.split("/")[0] for n in archive.getnames()}
    assert len(folders) == 2


def test_charts_filter_and_sort_the_leads(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    expect(page.get_by_role("link", name="Export package…")).to_be_visible(timeout=15000)
    page.goto(f"{server}/leads/new")
    page.get_by_label("Paste the article", exact=False).fill(
        "A vendor report on a Windows loader that abuses signed drivers to kill EDR, then "
        "drops a stealer. It persists with a scheduled task and talks to a C2 over HTTPS. "
        "The report lists the driver hash and the task name for defenders to hunt."
    )
    page.get_by_label("Title for pasted text (optional)").fill("Pasted loader report")
    page.get_by_role("button", name="Write lead").click()
    expect(page.get_by_role("link", name="Export package…")).to_be_visible(timeout=15000)

    page.get_by_role("link", name="Leads", exact=True).click()
    charts = page.locator("details.charts")
    expect(charts.get_by_role("heading", name="Hunt value")).to_be_visible()
    expect(page.locator(".page-head p")).to_contain_text("2 leads.")
    expect_charts_line_up(page)
    expect_chips_at_the_right_edge(page, ".lead-status")

    # Pick "Not scored": only the pasted lead is left, and a chip says why.
    value = charts.get_by_role("region", name="Hunt value")
    value.get_by_role("link", name="Not scored 1 lead. Show only these").click()
    expect(page.locator(".page-head p")).to_contain_text("1 lead matches your filters")
    expect(page.get_by_role("link", name="Pasted loader report")).to_be_visible()
    expect(page.get_by_role("link", name=f"Hunt: {STEALER}")).to_have_count(0)
    chip = page.get_by_role("link", name="Hunt value: Not scored (remove this filter)")
    expect(chip).to_be_visible()
    chip.click()
    expect(page.locator(".page-head p")).to_contain_text("2 leads.")

    # Sorting by hunt value puts the scored article first.
    value.get_by_role("link", name="Sort by this").click()
    expect(page.get_by_label("Sort")).to_have_value("value")
    first = page.locator(".ink-card-title").first
    expect(first).to_have_text(f"Hunt: {STEALER}")

    # Folding the charts is remembered.
    charts.locator("summary").click()
    expect(charts.get_by_role("heading", name="Hunt value")).to_be_hidden()
    # The browser reports the fold a moment later; wait for it to be saved.
    page.wait_for_function("() => localStorage.getItem('huntdesk-open-lead-charts') === 'closed'")
    page.reload()
    expect(charts.get_by_role("heading", name="Hunt value")).to_be_hidden()


def test_joint_lead_then_add_more_sources(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_label(f"Select “{STEALER}”").check()
    page.get_by_label("Select “Hunting for suspicious LaunchAgents”").check()
    page.get_by_role("button", name="Write a joint lead").click()
    expect(page.get_by_role("heading", name="Writing this lead")).to_be_visible()
    expect(page.get_by_role("heading", name="Joint hunt: 2 articles")).to_be_visible(timeout=15000)
    sources = page.get_by_role("region", name="Sources")
    expect(sources.get_by_role("listitem")).to_have_count(2)

    # Add a third from the lead's own page.
    sources.get_by_role("link", name="Add sources…").click()
    expect(page.get_by_role("heading", name="Add sources")).to_be_visible()
    page.get_by_label("Phishing kit pivots to QR codes").check()
    page.get_by_role("button", name="Add selected and update the lead").click()
    busy = page.get_by_role("region", name="Claude is working on this lead")
    expect(busy).to_contain_text("Claude is updating the lead with the new source")
    expect(page.get_by_role("heading", name="Joint hunt: 2 articles (updated)")).to_be_visible(
        timeout=15000
    )
    expect(page.get_by_role("status", name="Activity")).to_contain_text("with 1 new source")
    expect(page.get_by_role("region", name="Sources").get_by_role("listitem")).to_have_count(3)

    # And a fourth from the News page.
    page.get_by_role("link", name="News", exact=True).click()
    page.get_by_label("Select “Ransomware crew uses signed driver to kill EDR”").check()
    page.get_by_role("button", name="Add to a lead…").click()
    expect(page.get_by_role("heading", name="Add to a lead")).to_be_visible()
    page.get_by_label("Joint hunt: 2 articles (updated)", exact=False).check()
    page.get_by_role("button", name="Add and update the lead").click()
    expect(
        page.get_by_role("heading", name="Joint hunt: 2 articles (updated) (updated)")
    ).to_be_visible(timeout=15000)
    expect(page.get_by_role("region", name="Sources").get_by_role("listitem")).to_have_count(4)


def test_regenerate_a_lead_from_its_sources(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    expect(page.get_by_role("link", name="Export package…")).to_be_visible(timeout=15000)
    page.get_by_role("link", name="Sigma", exact=False).first.click()
    page.get_by_role("button", name="Write Sigma rules").click()
    expect(page.get_by_role("heading", name="Stdin JXA")).to_be_visible(timeout=15000)

    page.get_by_role("link", name="Overview").click()
    page.get_by_role("region", name="Source").get_by_role("link", name="Regenerate lead…").click()
    expect(page.get_by_role("heading", name="Regenerate this lead?")).to_be_visible()
    expect(page.locator(".confirm")).to_contain_text("Its 2 Sigma rules are deleted")
    page.get_by_role("button", name="Regenerate lead").click()
    expect(page.get_by_role("status", name="Activity")).to_contain_text(
        f"Rewrote “Hunt: {STEALER}” from its source.", timeout=15000
    )
    page.reload()
    expect(page.get_by_role("link", name="Sigma 0")).to_be_visible()
    expect(page.get_by_role("link", name="XQL 0")).to_be_visible()


def test_edit_add_and_delete_indicators(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    expect(page.get_by_role("heading", name=f"Hunt: {STEALER}")).to_be_visible(timeout=15000)
    page.get_by_role("navigation", name="Lead sections").get_by_role("link", name="IOCs").click()

    adder = page.get_by_role("region", name="Add an indicator")
    adder.get_by_label("Indicator").fill("backup-c2[.]example")
    adder.get_by_label("What it is (optional)").fill("backup C2")
    adder.get_by_role("button", name="Add").click()
    result = page.get_by_role("status", name="Result")
    expect(result).to_have_text("Added backup-c2[.]example (Domain).")
    expect(page.get_by_role("cell", name="Added by you")).to_be_visible()

    page.get_by_role("link", name="Edit backup-c2[.]example").click()
    editor = page.get_by_role("region", name="Edit indicator")
    editor.get_by_label("Indicator").fill("main-c2[.]example")
    editor.get_by_role("button", name="Save").click()
    expect(result).to_have_text("Saved main-c2[.]example.")
    expect(page.get_by_text("main-c2[.]example", exact=True)).to_be_visible()

    page.get_by_label("Select main-c2[.]example").check()
    page.get_by_label("Select 45[.]83[.]12[.]7").check()
    page.get_by_role("button", name="Delete selected…").click()
    expect(page.get_by_role("heading", name="Delete 2 indicators?")).to_be_visible()
    page.get_by_role("button", name="Delete 2").click()
    expect(result).to_have_text("Deleted 2 indicators.")
    expect(page.get_by_text("45[.]83[.]12[.]7", exact=True)).to_have_count(0)


def test_query_for_pasted_activity(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    expect(page.get_by_role("heading", name=f"Hunt: {STEALER}")).to_be_visible(timeout=15000)
    page.get_by_role("navigation", name="Lead sections").get_by_role("link", name="XQL").click()

    form = page.get_by_role("region", name="Write an XQL query for specific activity")
    form.get_by_label("Activity to match").fill('osascript -l JavaScript -e "run()"')
    form.get_by_role("button", name="Write XQL query").click()
    expect(page.get_by_role("heading", name="Pasted activity")).to_be_visible(timeout=15000)
    page.get_by_text("Written for activity you pasted").click()
    expect(page.get_by_text('osascript -l JavaScript -e "run()"')).to_be_visible()


def test_thorough_rules_then_review_and_apply(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    expect(page.get_by_role("heading", name=f"Hunt: {STEALER}")).to_be_visible(timeout=15000)
    page.get_by_role("navigation", name="Lead sections").get_by_role("link", name="Sigma").click()

    # Thorough mode: the checkbox explains itself, and the result comes with a coverage review.
    thorough = page.get_by_role("checkbox", name="Thorough")
    expect(thorough).to_have_accessible_description(re.compile("second pass checks each one"))
    thorough.check()
    page.get_by_role("button", name="Write Sigma rules", exact=True).click()
    expect(page.get_by_role("heading", name="LaunchAgent persistence")).to_be_visible(timeout=15000)
    expect(page.get_by_role("heading", name="Stdin JXA again")).to_have_count(0)
    coverage = page.get_by_role("region", name="Coverage review")
    expect(coverage).to_contain_text("From thorough mode")
    coverage.get_by_text("Blind spots: 1").click()
    expect(coverage.get_by_text("Keychain reads through the Security framework")).to_be_visible()
    expect(page.get_by_role("status", name="Activity")).to_contain_text("in thorough mode")

    # Reviewing the rules proposes changes; nothing changes until they're applied.
    page.get_by_role("button", name="Review these rules").click()
    proposal = page.get_by_role("region", name="Proposed changes")
    expect(proposal).to_be_visible(timeout=15000)
    expect(proposal).to_contain_text("Fix")
    proposal.get_by_role("button", name="Apply these changes").click()
    expect(page.get_by_role("heading", name="Apply the review\u2019s changes?")).to_be_visible()
    expect(page.get_by_text("deleted from")).to_be_visible()
    page.get_by_role("button", name="Apply changes").click()
    expect(page.get_by_text("Applied the review:")).to_be_visible()
    expect(page.get_by_role("region", name="Proposed changes")).to_have_count(0)
    expect(page.get_by_role("region", name="Coverage review")).to_contain_text(
        "Its changes were applied."
    )
