"""The charts on the News page: articles by hunt value and by platform. Picking a bar filters the
list. (The publish date and feed are filtered with the From and To pickers and the Feed menu.)"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from huntdesk import charts
from huntdesk.ai.schemas import PLATFORMS

VALUE_BANDS = (
    ("high", "High (8\u201310)"),
    ("medium", "Medium (5\u20137)"),
    ("low", "Low (0\u20134)"),
    ("none", "Not scored"),
)
NO_PLATFORM = "Not stated"
CHART_KEYS = ("value", "platform")


@dataclass(frozen=True)
class ArticleFacts:
    id: int
    published_at: str
    score: int | None = None
    platforms: tuple[str, ...] = ()


def facts_from_row(row: Mapping[str, object]) -> ArticleFacts:
    try:
        platforms = json.loads(str(row["platforms"] or "[]"))
    except ValueError:
        platforms = []
    score = row["score"] if row["t_status"] == "scored" else None
    return ArticleFacts(
        id=int(str(row["id"])),
        published_at=str(row["published_at"]),
        score=int(str(score)) if score is not None else None,
        platforms=tuple(str(p) for p in platforms if isinstance(p, str)),
    )


def _value_band(a: ArticleFacts) -> str:
    if a.score is None:
        return "none"
    return "high" if a.score >= 8 else ("medium" if a.score >= 5 else "low")


def dimensions() -> list[charts.Dimension[ArticleFacts]]:
    return [
        charts.Dimension(
            "value",
            "Hunt value",
            "Claude\u2019s 0\u201310 score for how worth hunting an article is.",
            keys=lambda a: {_value_band(a)},
            order=VALUE_BANDS,
            sort_key="score",
        ),
        charts.Dimension(
            "platform",
            "Platform",
            "An article can count towards more than one platform.",
            keys=lambda a: set(a.platforms) or {NO_PLATFORM},
            none_key=NO_PLATFORM,
        ),
    ]


def clean_selection(raw: Mapping[str, str]) -> dict[str, str]:
    """Keep only filters that name a real bar."""
    allowed = {
        "value": {k for k, _ in VALUE_BANDS},
        "platform": {*PLATFORMS, NO_PLATFORM},
    }
    clean = {}
    for chart in CHART_KEYS:
        value = (raw.get(chart) or "").strip()
        if value in allowed[chart]:
            clean[chart] = value
    return clean


def filter_and_sort(
    facts: list[ArticleFacts], selection: Mapping[str, str], sort: str
) -> list[ArticleFacts]:
    dims = dimensions()
    chosen = [a for a in facts if charts.matches(a, dims, selection)]
    newest = sorted(chosen, key=lambda a: (a.published_at, a.id), reverse=True)
    if sort == "score":
        return sorted(newest, key=lambda a: -1 if a.score is None else a.score, reverse=True)
    return newest


def build_charts(
    facts: list[ArticleFacts],
    selection: Mapping[str, str],
    url_for: Callable[[str, str | None], str],
) -> list[charts.Chart]:
    return charts.build(facts, dimensions(), selection, url_for)


def describe(selection: Mapping[str, str]) -> list[tuple[str, str]]:
    return charts.describe(dimensions(), selection)
