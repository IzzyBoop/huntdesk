"""Checks shared by the browser tests."""

from __future__ import annotations

from playwright.sync_api import Page

# For each chart card: its top, its height, and where its bars start, in page pixels.
_CHART_BOXES = """() => [...document.querySelectorAll('.chart-grid > .chart')].map(c => {
  const card = c.getBoundingClientRect();
  return [card.top, card.height, c.querySelector('.bars').getBoundingClientRect().top];
})"""


def expect_charts_line_up(page: Page) -> None:
    """Chart cards side by side are the same height and their bars start level, however many
    bars each one has."""
    boxes: list[list[float]] = page.evaluate(_CHART_BOXES)
    rows: dict[int, list[list[float]]] = {}
    for box in boxes:
        rows.setdefault(round(box[0]), []).append(box)
    side_by_side = [row for row in rows.values() if len(row) > 1]
    assert side_by_side, f"expected chart cards side by side, got {boxes}"
    for row in side_by_side:
        heights = {round(height) for _, height, _ in row}
        bar_tops = {round(bars) for _, _, bars in row}
        assert len(heights) == 1, f"chart cards in one row differ in height: {row}"
        assert len(bar_tops) == 1, f"bars start at different heights in one row: {row}"


# For each card: where its padding ends on the right, where its chip ends, and its title.
_CHIP_EDGES = """sel => [...document.querySelectorAll('.ink-card')].map(card => {
  const style = getComputedStyle(card);
  const inner = card.getBoundingClientRect().right - parseFloat(style.paddingRight)
    - parseFloat(style.borderRightWidth);
  return [inner, card.querySelector(sel).getBoundingClientRect().right,
    card.querySelector('.ink-card-title').textContent.trim()];
})"""


def expect_chips_at_the_right_edge(page: Page, chip: str) -> None:
    """Every card's status or score chip sits at the card's right edge, even when the card has
    little text."""
    edges: list[list[float | str]] = page.evaluate(_CHIP_EDGES, chip)
    assert edges, "expected cards"
    for inner, right, title in edges:
        assert abs(float(inner) - float(right)) < 1, f"{title!r}: chip ends at {right}, not {inner}"
