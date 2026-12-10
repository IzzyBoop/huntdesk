"""Changing a lead's indicators by hand: add, edit, and delete.

A lead's indicators live in its body as a list of `IOCRow` dicts. Hand changes are marked
(`by_hunter`), and deleted ones are remembered in `ioc_removed`, so updating the lead with a new
article never brings back an indicator the hunter threw away.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from huntdesk.iocs import IOC_TYPES, IOCRow, classify, defang, normalize, refang

MAX_IOCS = 1000
MAX_VALUE = 500
MAX_CONTEXT = 200


class IOCProblem(ValueError):
    """The change can't be made. The message is safe to show to the hunter."""


def key(value: str) -> str:
    """Two indicators are the same if their values match, whatever type they were given."""
    return refang(value).strip().lower()


def rows(body: dict[str, Any]) -> list[IOCRow]:
    return [IOCRow(**i) for i in body.get("iocs", [])]


def _clean(kind: str, value: str, context: str) -> tuple[str, str, str]:
    raw = " ".join(value.split()) if kind != "command_line" else value.strip()
    if not raw:
        raise IOCProblem("Type the indicator first.")
    if len(raw) > MAX_VALUE:
        raise IOCProblem(f"That indicator is longer than {MAX_VALUE} characters.")
    if kind == "auto":
        kind = classify(raw)
    if kind not in IOC_TYPES:
        raise IOCProblem("Choose a type from the list.")
    clean = normalize(kind, refang(raw))
    return kind, clean, " ".join(context.split())[:MAX_CONTEXT]


def _set(body: dict[str, Any], items: list[IOCRow]) -> None:
    body["iocs"] = [asdict(r) for r in items]


def _forget_removed(body: dict[str, Any], k: str) -> None:
    removed = body.get("ioc_removed", [])
    if k in removed:
        body["ioc_removed"] = [r for r in removed if r != k]


def add(body: dict[str, Any], kind: str, value: str, context: str, source_text: str) -> IOCRow:
    """Add one indicator. Raises IOCProblem if it's empty, too long, or already listed."""
    items = rows(body)
    if len(items) >= MAX_IOCS:
        raise IOCProblem(f"This lead already has {MAX_IOCS} indicators.")
    kind, clean, context = _clean(kind, value, context)
    k = key(clean)
    if any(key(r.value) == k for r in items):
        raise IOCProblem(f"{clean} is already in the list.")
    row = IOCRow(
        type=kind,
        value=clean,
        defanged=defang(clean, kind),
        in_article=bool(source_text) and clean.lower() in refang(source_text).lower(),
        context=context,
        by_hunter="added",
    )
    _forget_removed(body, k)
    _set(body, [*items, row])
    return row


def _find(items: list[IOCRow], index: int, was: str) -> IOCRow:
    """The row at `index`, as long as it's still the one the hunter saw (`was` is its value)."""
    if not 0 <= index < len(items) or items[index].value != was:
        raise IOCProblem("The list changed while you were editing. Try again.")
    return items[index]


def edit(body: dict[str, Any], index: int, was: str, kind: str, value: str, context: str) -> IOCRow:
    items = rows(body)
    old = _find(items, index, was)
    kind, clean, context = _clean(kind, value, context)
    k = key(clean)
    if any(key(r.value) == k for i, r in enumerate(items) if i != index):
        raise IOCProblem(f"{clean} is already in the list.")
    unchanged = (kind, clean, context) == (old.type, old.value, old.context)
    row = IOCRow(
        type=kind,
        value=clean,
        defanged=defang(clean, kind),
        in_article=old.in_article if clean == old.value else False,
        context=context,
        by_hunter=old.by_hunter if unchanged else (old.by_hunter or "edited"),
    )
    items[index] = row
    if k != key(old.value):
        # The old value is gone on purpose, so a later update mustn't bring it back.
        body.setdefault("ioc_removed", []).append(key(old.value))
        _forget_removed(body, k)
    _set(body, items)
    return row


def delete(body: dict[str, Any], picks: list[tuple[int, str]]) -> list[IOCRow]:
    """Delete the picked rows, given as (index, value the hunter saw). All or nothing."""
    items = rows(body)
    gone = {index: _find(items, index, was) for index, was in picks}
    removed = body.setdefault("ioc_removed", [])
    for r in gone.values():
        k = key(r.value)
        if k not in removed:
            removed.append(k)
    _set(body, [r for i, r in enumerate(items) if i not in gone])
    return list(gone.values())


def merge_new(body: dict[str, Any], new: list[IOCRow]) -> int:
    """Add indicators from an update, skipping ones already listed or deleted by the hunter.
    An existing suggestion that the new source confirms is marked as found. Returns how many
    were added."""
    items = rows(body)
    removed = set(body.get("ioc_removed", []))
    at = {key(r.value): i for i, r in enumerate(items)}
    added = 0
    for r in new:
        k = key(r.value)
        if k in removed:
            continue
        if k in at:
            old = items[at[k]]
            if r.in_article and not old.in_article:
                items[at[k]] = IOCRow(**{**asdict(old), "in_article": True})
            continue
        if len(items) >= MAX_IOCS:
            break
        at[k] = len(items)
        items.append(r)
        added += 1
    _set(body, items)
    return added


def carry_over(old: dict[str, Any], new: dict[str, Any]) -> int:
    """Move the hunter's own work into a lead body Claude has just written again: indicators
    they added or edited stay (theirs win over a fresh copy of the same value), and ones they
    deleted stay deleted. Returns how many hand-made indicators were kept."""
    removed = list(old.get("ioc_removed", []))
    mine = [r for r in rows(old) if r.by_hunter]
    mine_at = {key(r.value): r for r in mine}
    items: list[IOCRow] = []
    for r in rows(new):
        k = key(r.value)
        if k in removed:
            continue
        if k in mine_at:
            items.append(mine_at.pop(k))
            continue
        items.append(r)
    items += [r for r in mine if key(r.value) in mine_at]
    new["ioc_removed"] = removed
    _set(new, items[:MAX_IOCS])
    return len(mine)
