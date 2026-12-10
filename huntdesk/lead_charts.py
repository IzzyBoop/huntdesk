"""The charts on the Leads page: counts of leads by hunt value, platform, and confidence.
Clicking a bar filters the list to it; the hunt value chart can also sort the list.

Each chart counts the leads that match every *other* active filter, so picking a bar in one chart
leaves the rest of that chart visible to switch to."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from huntdesk import charts

VALUE_BANDS = (
    ("high", "High (8\u201310)"),
    ("medium", "Medium (5\u20137)"),
    ("low", "Low (0\u20134)"),
    ("none", "Not scored"),
)
CONFIDENCE = (
    ("high", "High"),
    ("medium", "Medium"),
    ("low", "Low"),
    ("none", "Not written yet"),
)
NO_PLATFORM = "Not stated"
SORTS = {
    "written": "Newest leads first",
    "value": "Highest hunt value first",
}
CHART_KEYS = ("value", "platform", "confidence")


@dataclass(frozen=True)
class LeadFacts:
    id: int
    created_at: str
    score: int | None = None
    platforms: tuple[str, ...] = ()
    confidence: str = ""


def facts_from_row(row: Mapping[str, object]) -> LeadFacts:
    try:
        platforms = json.loads(str(row["platforms"] or "[]"))
    except ValueError:
        platforms = []
    score = row["score"]
    return LeadFacts(
        id=int(str(row["id"])),
        created_at=str(row["created_at"]),
        score=int(str(score)) if score is not None else None,
        platforms=tuple(str(p) for p in platforms if isinstance(p, str)),
        confidence=str(row["confidence"] or ""),
    )


def _value_band(f: LeadFacts) -> str:
    if f.score is None:
        return "none"
    return "high" if f.score >= 8 else ("medium" if f.score >= 5 else "low")


def _confidence(f: LeadFacts) -> str:
    return f.confidence if f.confidence in {"high", "medium", "low"} else "none"


def dimensions() -> list[charts.Dimension[LeadFacts]]:
    return [
        charts.Dimension(
            "value",
            "Hunt value",
            "Claude\u2019s score for the article. "
            "Leads from a link or pasted text aren\u2019t scored.",
            keys=lambda f: {_value_band(f)},
            order=VALUE_BANDS,
            sort_key="value",
        ),
        charts.Dimension(
            "platform",
            "Platform",
            "A lead can count towards more than one platform.",
            keys=lambda f: set(f.platforms) or {NO_PLATFORM},
            none_key=NO_PLATFORM,
        ),
        charts.Dimension(
            "confidence",
            "Confidence",
            "How well the source supports the hunt.",
            keys=lambda f: {_confidence(f)},
            order=CONFIDENCE,
        ),
    ]


def clean_selection(raw: Mapping[str, str]) -> dict[str, str]:
    """Keep only filters that name a real bar. Platform names are checked against the data."""
    allowed = {
        "value": {k for k, _ in VALUE_BANDS},
        "confidence": {k for k, _ in CONFIDENCE},
    }
    clean = {}
    for chart in CHART_KEYS:
        value = (raw.get(chart) or "").strip()
        if not value:
            continue
        if (chart == "platform" and len(value) <= 40) or value in allowed.get(chart, set()):
            clean[chart] = value
    return clean


def filter_and_sort(
    facts: list[LeadFacts], selection: Mapping[str, str], sort: str
) -> list[LeadFacts]:
    dims = dimensions()
    chosen = [f for f in facts if charts.matches(f, dims, selection)]
    newest = sorted(chosen, key=lambda f: (f.created_at, f.id), reverse=True)
    if sort == "value":
        return sorted(newest, key=lambda f: -1 if f.score is None else f.score, reverse=True)
    return newest


def build_charts(
    facts: list[LeadFacts],
    selection: Mapping[str, str],
    url_for: Callable[[str, str | None], str],
) -> list[charts.Chart]:
    return charts.build(facts, dimensions(), selection, url_for)


def describe(selection: Mapping[str, str]) -> list[tuple[str, str]]:
    return charts.describe(dimensions(), selection)
