from __future__ import annotations

from playwright.sync_api import Page, expect

# The test server checks keys with a stand-in for Anthropic: a key with "bad" in it is refused.
GOOD = "sk-ant-api03-made-up-browser-key-7c3d"
BAD = "sk-ant-api03-bad-browser-key-0000"


def test_save_test_and_remove_your_own_api_key(page: Page, server: str) -> None:
    page.goto(f"{server}/settings")
    status = page.locator(".key-status")
    expect(status).to_have_text("No key yet, so scoring and lead writing are off.")
    field = page.get_by_label("Paste your API key")
    expect(field).to_have_attribute("type", "password")

    # A key Anthropic refuses is explained next to the field and not saved.
    field.fill(BAD)
    page.get_by_role("button", name="Check and save").click()
    expect(page.get_by_role("alert")).to_contain_text("Anthropic didn't accept that key.")
    expect(page.get_by_label("Paste your API key")).to_have_attribute("aria-invalid", "true")
    expect(page.get_by_label("Paste your API key")).to_have_value("")

    page.get_by_label("Paste your API key").fill(GOOD)
    page.get_by_role("button", name="Check and save").click()
    expect(page.get_by_role("status", name="Result")).to_have_text(
        "Saved. Hunt Desk now uses your key ending in 7c3d."
    )
    expect(status).to_have_text("Using the key you saved here, ending in 7c3d.")
    # The key itself never comes back to the page.
    assert "made-up-browser-key" not in page.content()
    expect(page.get_by_label("Replace it with another key")).to_have_value("")

    page.get_by_role("button", name="Test key").click()
    expect(page.get_by_role("status", name="Result")).to_have_text(
        "It works: Anthropic accepted the key."
    )

    page.get_by_role("button", name="Remove saved key").click()
    expect(page.get_by_role("status", name="Result")).to_have_text(
        "Removed the saved key. Scoring and lead writing are off until you add a key."
    )
    expect(status).to_have_text("No key yet, so scoring and lead writing are off.")
    expect(page.get_by_role("button", name="Remove saved key")).to_have_count(0)
