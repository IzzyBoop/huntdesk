"""Clickable bar charts for list pages (Leads and News).

A page describes its charts as Dimensions: how to put an item into one or more bars, and the order
the bars come in. Each chart counts the items that match every *other* active filter, so picking a
bar in one chart leaves that chart's other bars visible to switch to. Picking a bar again clears
it."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from huntdesk.textutil import natural_key


@dataclass(frozen=True)
class Dimension[T]:
    key: str  # also the query-string name
    title: str
    note: str
    keys: Callable[[T], Iterable[str]]
    # A fixed scale of (key, label). None means "ranked": bars by count, largest first.
    order: tuple[tuple[str, str], ...] | None = None
    # Bars on a fixed scale that only show when something is in them (like "Not known").
    optional: frozenset[str] = frozenset({"none"})
    # Ranked charts: the "no value" bar, always last and only when used.
    none_key: str = ""
    # Ranked charts: show at most this many bars (a picked bar always shows).
    limit: int = 0
    label: Callable[[str], str] = str
    sort_key: str = ""  # the list's sort value for "Sort by this", if this chart has one
    chip_name: str = ""  # how the removable tag names this chart; defaults to the title


@dataclass(frozen=True)
class Bar:
    key: str
    label: str
    count: int
    share: float  # of the chart's longest bar, 0-100
    selected: bool
    url: str


@dataclass(frozen=True)
class Chart:
    key: str
    title: str
    note: str
    bars: list[Bar]
    selected: bool
    sort_key: str = ""
    hidden: int = 0  # bars left out by the limit


def matches[T](
    item: T, dims: Iterable[Dimension[T]], selection: Mapping[str, str], skip: str = ""
) -> bool:
    for dim in dims:
        chosen = selection.get(dim.key)
        if chosen is not None and dim.key != skip and chosen not in set(dim.keys(item)):
            return False
    return True


def build[T](
    items: list[T],
    dims: list[Dimension[T]],
    selection: Mapping[str, str],
    url_for: Callable[[str, str | None], str],
) -> list[Chart]:
    """url_for(chart, bar) gives the page address with that bar picked (or the chart cleared)."""
    charts = []
    for dim in dims:
        counts: dict[str, int] = {}
        for item in items:
            if matches(item, dims, selection, skip=dim.key):
                for k in set(dim.keys(item)):
                    counts[k] = counts.get(k, 0) + 1
        chosen = selection.get(dim.key)
        if not any(counts.values()) and not chosen:
            continue
        hidden = 0
        if dim.order is None:
            named = [k for k in counts if k != dim.none_key]
            named.sort(key=lambda k: (-counts[k], natural_key(dim.label(k))))
            shown = named[: dim.limit] if dim.limit else named
            if chosen and chosen != dim.none_key and chosen not in shown:
                shown.append(chosen)
            hidden = sum(1 for k in named if k not in shown)
            rows = [(k, dim.label(k)) for k in shown]
            if dim.none_key and (counts.get(dim.none_key) or chosen == dim.none_key):
                rows.append((dim.none_key, dim.label(dim.none_key)))
        else:
            # A fixed scale keeps its empty bars, so the shape reads true.
            rows = [
                (k, label)
                for k, label in dim.order
                if k not in dim.optional or counts.get(k) or chosen == k
            ]
        longest = max([counts.get(k, 0) for k, _ in rows] + [1])
        bars = [
            Bar(
                key=k,
                label=label,
                count=counts.get(k, 0),
                share=round(100 * counts.get(k, 0) / longest, 1),
                selected=chosen == k,
                url=url_for(dim.key, None if chosen == k else k),
            )
            for k, label in rows
        ]
        charts.append(Chart(dim.key, dim.title, dim.note, bars, bool(chosen), dim.sort_key, hidden))
    return charts


def describe[T](
    dims: Iterable[Dimension[T]], selection: Mapping[str, str]
) -> list[tuple[str, str]]:
    """Active chart filters as (chart, words), for the removable tags above the charts."""
    out = []
    for dim in dims:
        chosen = selection.get(dim.key)
        if chosen is None:
            continue
        labels = dict(dim.order) if dim.order else {}
        words = labels.get(chosen) or dim.label(chosen)
        out.append((dim.key, f"{dim.chip_name or dim.title}: {words}"))
    return out
