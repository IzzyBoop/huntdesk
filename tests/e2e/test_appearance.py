"""Hunt Desk wears Ink: light, dark, or the same as the computer, with a wall of code behind
the page. The Ink package's own tests cover the parts in detail; these check Hunt Desk's use."""

from __future__ import annotations

from playwright.sync_api import Page, expect


def _palette(page: Page, palette: str, mode: str) -> None:
    html = page.locator("html")
    expect(html).to_have_attribute("data-palette", palette)
    expect(html).to_have_attribute("data-theme-mode", mode)


def test_light_dark_or_the_computers_choice_is_remembered(page: Page, server: str) -> None:
    page.emulate_media(color_scheme="light")
    page.goto(f"{server}/news")
    _palette(page, "ink-paper", "system")  # follows the computer to start
    page.emulate_media(color_scheme="dark")  # the computer switches to dark
    _palette(page, "ink", "system")

    top = page.get_by_role("banner").get_by_role("group", name="Theme")
    expect(top.get_by_role("button", name="Same as this computer")).to_have_attribute(
        "aria-pressed", "true"
    )
    top.get_by_role("button", name="Light").click()
    _palette(page, "ink-paper", "light")
    expect(page.get_by_role("status").filter(has_text="Theme: Light")).to_be_attached()

    # It sticks across pages, and the switch in Settings shows the same choice.
    page.goto(f"{server}/settings")
    _palette(page, "ink-paper", "light")
    appearance = page.get_by_role("region", name="Appearance").get_by_role("group", name="Theme")
    expect(appearance.get_by_role("button", name="Light")).to_have_attribute("aria-pressed", "true")
    appearance.get_by_role("button", name="Dark").click()
    _palette(page, "ink", "dark")
    expect(top.get_by_role("button", name="Dark")).to_have_attribute("aria-pressed", "true")
    page.reload()
    _palette(page, "ink", "dark")


def test_a_choice_saved_by_the_old_look_carries_over(page: Page, server: str) -> None:
    """Before Ink, Hunt Desk kept light or dark under the same name, so nobody's choice is lost;
    anything else left over (such as an old colour theme) is ignored."""
    page.emulate_media(color_scheme="light")
    page.goto(f"{server}/news")
    page.evaluate(
        "localStorage.setItem('huntdesk-theme', 'dark');"
        "localStorage.setItem('huntdesk-light', 'Nord <b>')"
    )
    page.reload()
    _palette(page, "ink", "dark")
    page.evaluate("localStorage.setItem('huntdesk-theme', 'junk')")
    page.reload()
    _palette(page, "ink-paper", "system")


WALL = "canvas.ink-codewall"
DRAWN = """c => {
  const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  let n = 0;
  for (let i = 3; i < d.length; i += 4) if (d[i] > 0) n += 1;
  return n;
}"""


def test_a_wall_of_code_sits_behind_the_page(page: Page, server: str) -> None:
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(f"{server}/settings")
    wall = page.locator(WALL)
    expect(wall).to_have_attribute("data-ready", "true")
    expect(wall).to_have_attribute("aria-hidden", "true")
    assert wall.evaluate(DRAWN) > 20000  # lines of code, not a blank sheet
    # The old spinning globe is gone.
    expect(page.locator("canvas.ink-globe")).to_have_count(0)
    # It holds still.
    before = wall.evaluate("c => c.toDataURL()")
    page.wait_for_timeout(600)
    assert wall.evaluate("c => c.toDataURL()") == before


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
