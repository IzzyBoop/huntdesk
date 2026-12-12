"""Every page, in both of Ink's palettes, run through axe-core (the standard automated accessibility
checker). axe can't catch everything, but anything it reports is a real problem."""

from __future__ import annotations

import re
from pathlib import Path

from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import Page, expect

from tests.e2e.test_leads import STEALER
from tests.e2e.test_news import _import_and_wait, open_import

# (saved theme, system colour scheme, palette): light, dark, and "same as this computer" on a
# computer set to dark, which reaches the dark palette by a different route.
LOOKS = [("light", "light", "ink-paper"), ("dark", "light", "ink"), ("system", "dark", "ink")]


def _pages(server: str, lead: str, choose: str) -> list[str]:
    return [
        "/news",
        "/news?value=high&sort=score",
        "/leads",
        "/leads?value=high",
        "/leads/new",
        f"{lead}",
        f"{lead}?tab=process",
        f"{lead}?tab=iocs",
        f"{lead}?tab=iocs&edit=0",
        f"{lead}/add",
        f"{lead}/regenerate",
        "/news/add-to-lead?ids=1&ids=2",
        f"{lead}?tab=sigma",
        f"{lead}?tab=xql",
        f"{lead}/export",
        "/feeds",
        choose,
        "/settings",
        "/nothing-here",
    ]


def _leads_in_every_status(page: Page, server: str) -> None:
    """Write a lead for each article and give them every status, so the Leads page shows each
    status chip."""
    write = page.get_by_role("button", name=re.compile("^Write lead for"))
    for _ in range(write.count()):
        write.first.click()
        page.goto(f"{server}/news")
    page.goto(f"{server}/leads")
    expect(page.locator(".lead-status")).to_have_count(4, timeout=15000)
    ids = [
        href.rsplit("/", 1)[1]
        for href in page.locator("#lead-list .ink-card-title a").evaluate_all(
            "links => links.map(a => a.getAttribute('href'))"
        )
    ]
    for lead_id, status in zip(ids, ("new", "hunting", "done", "dropped"), strict=True):
        response = page.request.post(
            f"{server}/leads/{lead_id}/status", form={"status": status}, headers={"origin": server}
        )
        assert response.ok


def test_every_page_passes_axe_in_both_palettes(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    expect(page.get_by_role("heading", name=f"Hunt: {STEALER}")).to_be_visible(timeout=15000)
    lead = page.url.split("?")[0].removeprefix(server)
    page.goto(f"{server}/news")
    _leads_in_every_status(page, server)
    open_import(page, server, opml_path)
    choose = page.url.removeprefix(server)

    axe = Axe()
    problems: list[str] = []
    for theme, scheme, palette in LOOKS:
        page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
        page.goto(f"{server}/news")
        page.evaluate(f"localStorage.setItem('huntdesk-theme', '{theme}')")
        for path in _pages(server, lead, choose):
            page.goto(f"{server}{path}")
            expect(page.locator("html")).to_have_attribute("data-palette", palette)
            results = axe.run(page)
            for v in results.response["violations"]:
                where = ", ".join(" ".join(n["target"]) for n in v["nodes"][:3])
                problems.append(f"[{theme}/{scheme}] {path}: {v['id']} ({v['impact']}): {where}")
    assert not problems, "axe found problems:\n" + "\n".join(problems)
