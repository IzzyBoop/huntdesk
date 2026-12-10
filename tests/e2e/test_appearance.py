from __future__ import annotations

import re

from playwright.sync_api import Page, expect

ANY = re.compile(".*")


def _look(page: Page, palette: str | None, style: str | None = None) -> None:
    html = page.locator("html")
    if palette is None:
        expect(html).not_to_have_attribute("data-palette", ANY)
    else:
        expect(html).to_have_attribute("data-palette", palette)
    if style is None:
        expect(html).not_to_have_attribute("data-style", ANY)
    else:
        expect(html).to_have_attribute("data-style", style)


def test_pick_a_colour_theme_and_the_ink_look(page: Page, server: str) -> None:
    page.emulate_media(color_scheme="light")
    page.goto(f"{server}/settings")
    appearance = page.get_by_role("region", name="Appearance")
    expect(appearance).to_be_visible()
    _look(page, None)  # Hunt Desk's own colours to start

    appearance.get_by_label("Colour theme").select_option(label="Catppuccin")
    _look(page, "catppuccin-latte")
    variant = appearance.get_by_label("Dark version")
    expect(variant).to_be_visible()
    variant.select_option(label="Mocha")
    appearance.get_by_label("Light or dark").select_option(label="Dark")
    _look(page, "catppuccin-mocha")
    expect(page.get_by_role("button", name="Theme: dark")).to_be_visible()

    # It's remembered on every page.
    page.goto(f"{server}/news")
    _look(page, "catppuccin-mocha")

    # The header button steps through system, light, and dark, and the palette follows.
    page.get_by_role("button", name="Theme: dark").click()  # → follow the system (light)
    _look(page, "catppuccin-latte")
    page.emulate_media(color_scheme="dark")  # the computer switches to dark
    _look(page, "catppuccin-mocha")

    # Nord has one dark version, so there's nothing to pick.
    page.goto(f"{server}/settings")
    appearance.get_by_label("Colour theme").select_option(label="Nord")
    expect(appearance.get_by_label("Dark version")).to_be_hidden()
    _look(page, "nord")

    # Ink has its own colours, so the colour theme goes away while it's on.
    appearance.get_by_label("Look").select_option(label="Ink")
    _look(page, "ink", "ink")
    expect(appearance.get_by_label("Colour theme")).to_be_hidden()
    appearance.get_by_label("Light or dark").select_option(label="Light")
    _look(page, "ink-paper", "ink")
    page.reload()
    _look(page, "ink-paper", "ink")
    expect(appearance.get_by_label("Look")).to_have_value("ink")

    # Back to Classic brings Nord back.
    appearance.get_by_label("Look").select_option(label="Classic")
    _look(page, "nord-light")
    expect(appearance.get_by_label("Colour theme")).to_have_value("nord")


def test_junk_in_storage_falls_back_to_hunt_desk_colours(page: Page, server: str) -> None:
    page.goto(f"{server}/news")
    page.evaluate("localStorage.setItem('huntdesk-light', 'Nord <b>')")
    page.reload()
    _look(page, None)


GLOBE = "canvas.ink-globe"
SNAPSHOT = "c => c.toDataURL()"
DRAWN = """c => {
  const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  let n = 0;
  for (let i = 3; i < d.length; i += 4) if (d[i] > 0) n += 1;
  return n;
}"""


def _ink_settings(page: Page, server: str) -> None:
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(f"{server}/settings")
    page.get_by_role("region", name="Appearance").get_by_label("Look").select_option(label="Ink")


def test_the_ink_globe_turns_and_stays_out_of_the_way(page: Page, server: str) -> None:
    page.emulate_media(reduced_motion="no-preference")
    _ink_settings(page, server)
    globe = page.locator(GLOBE)
    expect(globe).to_have_attribute("data-ready", "true")
    expect(globe).to_have_attribute("aria-hidden", "true")
    assert globe.evaluate(DRAWN) > 1000  # the countries are drawn
    before = globe.evaluate(SNAPSHOT)
    page.wait_for_timeout(600)
    assert globe.evaluate(SNAPSHOT) != before  # and it turns

    # Narrow windows don't get it at all.
    page.set_viewport_size({"width": 800, "height": 900})
    expect(globe).to_have_count(0)
    page.set_viewport_size({"width": 1280, "height": 900})
    expect(globe).to_have_attribute("data-ready", "true")

    # Nor does the Classic look.
    appearance = page.get_by_role("region", name="Appearance")
    appearance.get_by_label("Look").select_option(label="Classic")
    expect(globe).to_have_count(0)


def test_the_ink_globe_holds_still_for_reduced_motion(page: Page, server: str) -> None:
    page.emulate_media(reduced_motion="reduce")
    _ink_settings(page, server)
    globe = page.locator(GLOBE)
    expect(globe).to_have_attribute("data-ready", "true")
    assert globe.evaluate(DRAWN) > 1000
    before = globe.evaluate(SNAPSHOT)
    page.wait_for_timeout(600)
    assert globe.evaluate(SNAPSHOT) == before


CODE = "canvas.ink-code"
# How much ink is in a vertical strip of the canvas, between two fractions of its width.
INK_IN = """(c, [from, to]) => {
  const x = Math.round(c.width * from), w = Math.max(1, Math.round(c.width * (to - from)));
  const d = c.getContext('2d').getImageData(x, 0, w, c.height).data;
  let n = 0;
  for (let i = 3; i < d.length; i += 4) n += d[i];
  return n / (w * c.height);
}"""


def test_ink_draws_code_behind_the_page_instead_of_graph_paper(page: Page, server: str) -> None:
    page.emulate_media(reduced_motion="no-preference")
    _ink_settings(page, server)
    code = page.locator(CODE)
    expect(code).to_have_attribute("data-ready", "true")
    expect(code).to_have_attribute("aria-hidden", "true")
    assert code.evaluate(DRAWN) > 20000  # lines of code, not a blank sheet
    assert page.evaluate("getComputedStyle(document.body).backgroundImage") == "none"
    expect(page.locator(GLOBE)).to_have_attribute("data-ready", "true")  # the globe stays

    # It fades behind the reading column, so text there stays easy to read.
    margin = code.evaluate(INK_IN, [0.0, 0.12])
    middle = code.evaluate(INK_IN, [0.4, 0.6])
    assert margin > 3 * middle, (margin, middle)

    # It holds still: only the globe moves.
    before = code.evaluate(SNAPSHOT)
    page.wait_for_timeout(600)
    assert code.evaluate(SNAPSHOT) == before

    # Narrow windows keep it; the Classic look doesn't have it.
    page.set_viewport_size({"width": 420, "height": 800})
    expect(code).to_have_attribute("data-ready", "true")
    page.set_viewport_size({"width": 1280, "height": 900})
    appearance = page.get_by_role("region", name="Appearance")
    appearance.get_by_label("Look").select_option(label="Classic")
    expect(code).to_have_count(0)


def test_clicking_the_name_turns_it_into_thruntpunt_and_back(page: Page, server: str) -> None:
    page.goto(f"{server}/leads")
    header = page.get_by_role("banner")
    header.get_by_role("button", name="Hunt Desk").click()
    expect(header.get_by_role("button", name="ThruntPunt")).to_be_visible()
    expect(header.get_by_text("Hunt Desk")).to_be_hidden()
    expect(page).to_have_url(f"{server}/leads")  # it no longer goes anywhere

    # It sticks as you move around.
    page.get_by_role("link", name="Feeds").click()
    expect(page.locator("html")).to_have_attribute("data-name", "thruntpunt")
    expect(header.get_by_role("button", name="ThruntPunt")).to_be_visible()

    header.get_by_role("button", name="ThruntPunt").click()
    expect(header.get_by_role("button", name="Hunt Desk")).to_be_visible()
    page.reload()
    expect(header.get_by_role("button", name="Hunt Desk")).to_be_visible()
