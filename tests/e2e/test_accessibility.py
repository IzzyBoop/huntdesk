"""Every page, in every look, run through axe-core (the standard automated accessibility
checker). axe can't catch everything, but anything it reports is a real problem."""

from __future__ import annotations

import re
from pathlib import Path

from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import Page, expect

from huntdesk.themes import THEME_FAMILIES
from tests.e2e.test_leads import STEALER
from tests.e2e.test_news import _import_and_wait, open_import

# (saved theme, system colour scheme): the light theme, the dark theme, and "follow the
# system" on a Mac set to dark, which reaches the dark colours by a different CSS rule.
LOOKS = [("light", "light"), ("dark", "light"), ("system", "dark")]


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
        for href in page.locator("#lead-list .card-title a").evaluate_all(
            "links => links.map(a => a.getAttribute('href'))"
        )
    ]
    for lead_id, status in zip(ids, ("new", "hunting", "done", "dropped"), strict=True):
        response = page.request.post(
            f"{server}/leads/{lead_id}/status", form={"status": status}, headers={"origin": server}
        )
        assert response.ok


def test_every_page_passes_axe_in_every_look(page: Page, server: str, opml_path: Path) -> None:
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
    for theme, scheme in LOOKS:
        page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
        page.goto(f"{server}/news")
        page.evaluate(f"localStorage.setItem('huntdesk-theme', '{theme}')")
        for path in _pages(server, lead, choose):
            page.goto(f"{server}{path}")
            results = axe.run(page)
            for v in results.response["violations"]:
                where = ", ".join(" ".join(n["target"]) for n in v["nodes"][:3])
                problems.append(f"[{theme}/{scheme}] {path}: {v['id']} ({v['impact']}): {where}")
    assert not problems, "axe found problems:\n" + "\n".join(problems)


def test_every_colour_theme_and_ink_pass_axe(page: Page, server: str, opml_path: Path) -> None:
    _import_and_wait(page, server, opml_path)
    page.goto(f"{server}/news")
    page.get_by_role("button", name=f"Write lead for “{STEALER}”").click()
    expect(page.get_by_role("heading", name=f"Hunt: {STEALER}")).to_be_visible(timeout=15000)
    lead = page.url.split("?")[0].removeprefix(server)
    page.goto(f"{server}/news")
    _leads_in_every_status(page, server)
    page.goto(f"{server}/leads")
    expect(page.locator(".lead-status.status-dropped")).to_have_count(1)

    # (what's stored, the palette that should result)
    choices: list[tuple[dict[str, str], str]] = []
    for family in THEME_FAMILIES[1:]:
        choices.append(({"huntdesk-theme": "light", "huntdesk-light": family.light}, family.light))
        for dark, _ in family.dark:
            choices.append(({"huntdesk-theme": "dark", "huntdesk-dark": dark}, dark))
    for mode, palette in (("dark", "ink"), ("light", "ink-paper")):
        choices.append(({"huntdesk-theme": mode, "huntdesk-style": "ink"}, palette))

    axe = Axe()
    problems: list[str] = []
    for stored, palette in choices:
        page.evaluate("localStorage.clear()")
        for key, value in stored.items():
            page.evaluate(f"localStorage.setItem('{key}', '{value}')")
        for path in ("/news", "/leads", f"{lead}?tab=sigma", f"{lead}?tab=xql", "/settings"):
            page.goto(f"{server}{path}")
            expect(page.locator("html")).to_have_attribute("data-palette", palette)
            for v in axe.run(page).response["violations"]:
                where = ", ".join(" ".join(n["target"]) for n in v["nodes"][:3])
                problems.append(f"[{palette}] {path}: {v['id']} ({v['impact']}): {where}")
    assert not problems, "axe found problems:\n" + "\n".join(problems)
