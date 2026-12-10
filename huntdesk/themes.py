"""The colour themes offered in Settings → Appearance (credited in CREDITS.md).

Each palette id here has a block in static/themes.css. Hunt Desk's own colours (the first
family) need no palette: they're the defaults in style.css. The choice is stored in the
browser, not the database, and static/theme.js applies it."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ThemeFamily:
    id: str
    label: str
    light: str
    # (palette id, label) for each dark version; the first is the default.
    dark: tuple[tuple[str, str], ...]

    @property
    def dark_ids(self) -> str:
        return " ".join(i for i, _ in self.dark)

    @property
    def dark_names(self) -> str:
        return "|".join(n for _, n in self.dark)


THEME_FAMILIES: tuple[ThemeFamily, ...] = (
    ThemeFamily("huntdesk", "Hunt Desk", "", (("", "Dark"),)),
    ThemeFamily(
        "catppuccin",
        "Catppuccin",
        "catppuccin-latte",
        (
            ("catppuccin-macchiato", "Macchiato"),
            ("catppuccin-frappe", "Frappé"),
            ("catppuccin-mocha", "Mocha"),
        ),
    ),
    ThemeFamily(
        "rose-pine",
        "Rosé Pine",
        "rose-pine-dawn",
        (("rose-pine-moon", "Moon"), ("rose-pine", "Main")),
    ),
    ThemeFamily("nord", "Nord", "nord-light", (("nord", "Nord"),)),
    ThemeFamily("gruvbox", "Gruvbox", "gruvbox-light", (("gruvbox-dark", "Dark"),)),
    ThemeFamily(
        "tokyo-night",
        "Tokyo Night",
        "tokyo-night-day",
        (("tokyo-night", "Night"), ("tokyo-night-storm", "Storm")),
    ),
    ThemeFamily(
        "kanagawa",
        "Kanagawa",
        "kanagawa-lotus",
        (("kanagawa-wave", "Wave"), ("kanagawa-dragon", "Dragon")),
    ),
    ThemeFamily("everforest", "Everforest", "everforest-light", (("everforest-dark", "Dark"),)),
    ThemeFamily("dracula", "Dracula", "alucard", (("dracula", "Dracula"),)),
    ThemeFamily("solarized", "Solarized", "solarized-light", (("solarized-dark", "Dark"),)),
    ThemeFamily("plain", "Plain", "default-light", (("default-dark", "Dark"),)),
)

INK_PALETTES = ("ink", "ink-paper")


def palette_ids() -> list[str]:
    """Every palette that themes.css must define."""
    ids = [p for f in THEME_FAMILIES for p in (f.light, *(i for i, _ in f.dark)) if p]
    return [*ids, *INK_PALETTES]
