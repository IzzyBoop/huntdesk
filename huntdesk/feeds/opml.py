"""Read an OPML subscription export, then import the folders the user picks from it."""

from __future__ import annotations

import secrets
import sqlite3
import time
import xml.etree.ElementTree as ET  # stdlib parser never resolves external entities
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field

from huntdesk.db import transaction
from huntdesk.urls import normalize_feed_url

DISABLED_MARKER = "[DO NOT USE]"
# Feeds at the top of the file, outside every folder, are grouped under this name.
NO_FOLDER = ""
UNNAMED_FOLDER = "Unnamed folder"
MAX_OPML_BYTES = 5 * 1024 * 1024


class OpmlError(ValueError):
    """The file isn't an OPML export we can read."""


@dataclass(frozen=True)
class OpmlFeed:
    title: str
    xml_url: str
    html_url: str | None
    folder: str

    @property
    def marked_do_not_use(self) -> bool:
        return DISABLED_MARKER.lower() in self.title.lower()


@dataclass(frozen=True)
class OpmlFolder:
    name: str
    feeds: int  # Different feed addresses in it.


@dataclass
class OpmlParse:
    # Every feed in file order. The same address can be listed in more than one folder.
    feeds: list[OpmlFeed] = field(default_factory=list)
    unreadable: int = 0

    @property
    def folders(self) -> list[OpmlFolder]:
        """Folders that hold at least one feed, in the order the file lists them."""
        urls: dict[str, set[str]] = {}
        for feed in self.feeds:
            urls.setdefault(feed.folder, set()).add(feed.xml_url)
        return [OpmlFolder(name, len(found)) for name, found in urls.items()]

    @property
    def total(self) -> int:
        return len({f.xml_url for f in self.feeds})

    @property
    def marked(self) -> int:
        return len({f.xml_url for f in self.feeds if f.marked_do_not_use})

    def chosen(self, folders: Collection[str]) -> list[OpmlFeed]:
        """The feeds in the picked folders, each address once."""
        seen: set[str] = set()
        picked: list[OpmlFeed] = []
        for feed in self.feeds:
            if feed.folder in folders and feed.xml_url not in seen:
                seen.add(feed.xml_url)
                picked.append(feed)
        return picked

    def left_out(self, folders: Collection[str]) -> dict[str, int]:
        """Feeds that are only in folders that weren't picked, counted by folder."""
        picked = {f.xml_url for f in self.chosen(folders)}
        counts: Counter[str] = Counter()
        seen: set[str] = set()
        for feed in self.feeds:
            if feed.xml_url not in picked and feed.xml_url not in seen:
                seen.add(feed.xml_url)
                counts[feed.folder] += 1
        return dict(counts)


@dataclass(frozen=True)
class ImportResult:
    added: int
    already_there: int
    added_disabled: int
    left_out_by_folder: dict[str, int]
    unreadable: int = 0

    @property
    def left_out_total(self) -> int:
        return sum(self.left_out_by_folder.values())


def folder_label(name: str) -> str:
    return name if name != NO_FOLDER else "Not in a folder"


def parse_opml(data: bytes) -> OpmlParse:
    if len(data) > MAX_OPML_BYTES:
        raise OpmlError("That file is too large to be a feed list.")
    if b"<!DOCTYPE" in data[:2048].upper() or b"<!ENTITY" in data.upper():
        raise OpmlError("That file uses XML features a feed list never needs.")
    try:
        root = ET.fromstring(data)  # noqa: S314  # DOCTYPE/ENTITY rejected above
    except ET.ParseError as exc:
        raise OpmlError("That file isn't valid OPML.") from exc
    body = root.find("body")
    if root.tag != "opml" or body is None:
        raise OpmlError("That file isn't an OPML feed list.")

    result = OpmlParse()
    for top in body.findall("outline"):
        if top.get("xmlUrl"):
            folder = NO_FOLDER
        else:
            # Folders inside folders count as part of the top-level folder.
            folder = (top.get("title") or top.get("text") or "").strip() or UNNAMED_FOLDER
        for outline in top.iter("outline"):
            if not outline.get("xmlUrl"):
                continue
            try:
                url = normalize_feed_url(outline.get("xmlUrl", ""))
            except ValueError:
                result.unreadable += 1
                continue
            title = (outline.get("title") or outline.get("text") or url).strip()
            result.feeds.append(
                OpmlFeed(title=title, xml_url=url, html_url=outline.get("htmlUrl"), folder=folder)
            )
    return result


def import_opml(
    conn: sqlite3.Connection,
    parsed: OpmlParse,
    folders: Collection[str],
    switch_off_marked: bool,
) -> ImportResult:
    """Add the feeds in the picked folders. Feeds already present keep their settings, so
    importing again is safe."""
    added = already = added_disabled = 0
    with transaction(conn):
        for feed in parsed.chosen(folders):
            exists = conn.execute(
                "SELECT 1 FROM feeds WHERE xml_url = ?", (feed.xml_url,)
            ).fetchone()
            if exists:
                already += 1
                continue
            enabled = 0 if switch_off_marked and feed.marked_do_not_use else 1
            conn.execute(
                "INSERT INTO feeds(title, xml_url, html_url, folder, enabled) "
                "VALUES(?, ?, ?, ?, ?)",
                (feed.title, feed.xml_url, feed.html_url, feed.folder, enabled),
            )
            added += 1
            added_disabled += 1 - enabled
    return ImportResult(
        added=added,
        already_there=already,
        added_disabled=added_disabled,
        left_out_by_folder=parsed.left_out(folders),
        unreadable=parsed.unreadable,
    )


@dataclass(frozen=True)
class PendingImport:
    parsed: OpmlParse
    filename: str
    made: float


class PendingImports:
    """Files that have been read but not imported yet, while the user picks folders.
    Kept in memory only, for a short while."""

    KEEP = 5
    LIFETIME = 30 * 60

    def __init__(self) -> None:
        self._items: dict[str, PendingImport] = {}

    def put(self, parsed: OpmlParse, filename: str) -> str:
        self._expire()
        while len(self._items) >= self.KEEP:
            del self._items[next(iter(self._items))]
        token = secrets.token_urlsafe(16)
        self._items[token] = PendingImport(parsed, filename, time.monotonic())
        return token

    def get(self, token: str) -> PendingImport | None:
        self._expire()
        return self._items.get(token)

    def pop(self, token: str) -> None:
        self._items.pop(token, None)

    def _expire(self) -> None:
        now = time.monotonic()
        for token, item in list(self._items.items()):
            if now - item.made > self.LIFETIME:
                del self._items[token]
