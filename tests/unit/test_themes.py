from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from huntdesk.app import create_app
from huntdesk.config import Config
from huntdesk.themes import THEME_FAMILIES, palette_ids
from tests.conftest import FIXTURES, SAME_ORIGIN

STATIC = Path(__file__).resolve().parents[2] / "huntdesk" / "static"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = Config(data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False)
    with TestClient(create_app(config), headers=SAME_ORIGIN) as c:
        yield c


def test_every_palette_on_offer_is_defined_once() -> None:
    css = (STATIC / "themes.css").read_text()
    defined = re.findall(r":root\[data-palette='([a-z0-9-]+)'\] \{", css)
    for palette in palette_ids():
        assert defined.count(palette) == 1, palette
    assert set(defined) == set(palette_ids())  # nothing defined that can't be picked


def test_every_palette_sets_every_base_colour() -> None:
    css = (STATIC / "themes.css").read_text()
    needed = ["--bg", "--surface", "--surface-2", "--border", "--text", "--muted", "--accent"]
    needed += ["--on-accent", "--warn", "--danger", "color-scheme"]
    for palette in palette_ids():
        block = css.split(f":root[data-palette='{palette}'] {{", 1)[1].split("}", 1)[0]
        for name in needed:
            assert f"{name}:" in block, (palette, name)


def test_hunt_desk_own_colours_come_first_and_need_no_palette() -> None:
    first = THEME_FAMILIES[0]
    assert (first.id, first.light, first.dark_ids) == ("huntdesk", "", "")
    assert len({f.id for f in THEME_FAMILIES}) == len(THEME_FAMILIES)


def test_settings_offers_the_looks_and_colour_themes(client: TestClient) -> None:
    page = client.get("/settings").text
    assert "data-appearance hidden" in page  # shown by app.js, since it only works with it
    assert '<option value="ink">Ink</option>' in page
    assert 'data-light="nord-light" data-dark="nord" data-dark-names="Nord">Nord</option>' in page
    assert (
        'data-dark="catppuccin-macchiato catppuccin-frappe catppuccin-mocha" '
        'data-dark-names="Macchiato|Frappé|Mocha"'
    ) in page
    assert 'href="/static/themes.css"' in page
    assert 'href="/static/ink.css"' in page


def test_the_ink_world_map_is_small_and_covers_the_arc_countries() -> None:
    path = STATIC / "ink-world.json"
    assert path.stat().st_size < 150_000
    data = json.loads(path.read_text())
    assert "Natural Earth" in data["about"]
    ids = {c["id"] for c in data["countries"]}
    assert len(ids) > 150
    for country in data["countries"]:
        lon, lat = country["at"]
        assert -180 <= lon <= 180 and -90 <= lat <= 90, country["id"]
        for ring in country["rings"]:
            assert len(ring) % 2 == 0 and len(ring) >= 6, country["id"]
            assert all(-1800 <= v <= 1800 for v in ring[0::2]), country["id"]
            assert all(-900 <= v <= 900 for v in ring[1::2]), country["id"]

    # Every country the arcs favour must be on the map, or it would silently never appear.
    script = (STATIC / "ink-globe.js").read_text()
    for table in ("ORIGINS", "TARGETS"):
        body = re.search(rf"const {table} = \{{(.*?)\}};", script, re.S)
        assert body, table
        named = re.findall(r"\b([A-Z]{3}):", body.group(1))
        assert named, table
        assert set(named) <= ids, (table, set(named) - ids)
