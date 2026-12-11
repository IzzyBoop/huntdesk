"""Writes hunt leads with Claude Opus, one background task per lead, only when the hunter asks.

After Claude answers, everything else is checked without AI: indicators are matched against the
article, Sigma rules are validated with pySigma (with one repair attempt), and XQL is linted.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import sqlite3
import time
import traceback
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from huntdesk.ai import ledger, thorough
from huntdesk.ai.client import (
    EXTEND_LIMITS,
    AIClient,
    AIUnavailable,
    DetectionKind,
    ExtendKind,
    ExtendRequest,
    LeadSource,
    ReviewRequest,
    ThoroughRequest,
)
from huntdesk.ai.pricing import Usage
from huntdesk.ai.schemas import LeadDraft, SigmaDraft, XqlDraft
from huntdesk.db import transaction
from huntdesk.feeds.extract import article_text, fetch_page
from huntdesk.ioc_edits import carry_over, merge_new
from huntdesk.iocs import IOCRow, extract, host_of, merge
from huntdesk.netguard import SafeFetcher
from huntdesk.settings import load_settings
from huntdesk.sigma_check import check_sigma
from huntdesk.urls import canonical_article_url
from huntdesk.xql_lint import lint_xql

log = logging.getLogger(__name__)

CONCURRENCY = 2
RECENT_SECONDS = 120
LEAD_STATUSES = ("new", "hunting", "done", "dropped")
STATUS_LABELS = {"new": "New", "hunting": "Hunting", "done": "Done", "dropped": "Dropped"}

CLOSED_MESSAGE = "Hunt Desk was closed before this lead was finished. Choose “Try again”."
DECLINED_MESSAGE = (
    "Claude declined to write a lead from this article (its safety checks flagged it, and the "
    "backup model declined too). You can still hunt it by hand from the article."
)
TRUNCATED_MESSAGE = "Claude's answer was cut off before it finished. Choose “Try again”."
NO_TEXT_MESSAGE = (
    "There was no text to work from: the page couldn't be read and the feed gave no summary."
)


def unreadable_page_message(note: str) -> str:
    return (
        f"Hunt Desk couldn't read that page. {note} You can copy the article's text and paste "
        "it on the New lead page instead."
    )


UNEXPECTED_MESSAGE = "Something went wrong while writing this lead. Details are in the log."


@dataclass
class Finished:
    lead_id: int
    title: str
    ok: bool
    at: datetime
    message: str


MAX_SIGMA_RULES = 12
MAX_XQL_QUERIES = 12
MAX_SOURCES = 8  # sources one lead can have
MAX_AT_ONCE = 6  # articles in one joint lead, or added in one go
MAX_ACTIVITY_CHARS = 10_000
EXTEND_PROGRESS = {
    "sigma_to_xql": "Claude is writing a matching XQL query…",
    "xql_to_sigma": "Claude is writing a matching Sigma rule…",
    "more_sigma": "Claude is writing Sigma rules…",
    "more_xql": "Claude is writing XQL queries…",
    "activity_sigma": "Claude is writing a Sigma rule for the activity you pasted…",
    "activity_xql": "Claude is writing an XQL query for the activity you pasted…",
}
THOROUGH_PROGRESS = {
    "sigma": (
        "Thorough mode, step 1 of 2: Claude is mapping what the sources describe and drafting "
        "Sigma rules. Thorough mode usually takes 3 to 8 minutes…"
    ),
    "xql": (
        "Thorough mode, step 1 of 2: Claude is mapping what the sources describe and drafting "
        "XQL queries. Thorough mode usually takes 3 to 8 minutes…"
    ),
}
THOROUGH_REVIEW_PROGRESS = (
    "Thorough mode, step 2 of 2: a second pass is checking the drafts for gaps, duplicates, "
    "and {things} that won't run…"
)
REVIEW_PROGRESS = (
    "Claude is reviewing this lead's {things} for gaps, duplicates, and {things} that won't "
    "run. This usually takes 2 to 5 minutes…"
)
REVISE_PROGRESS = (
    "Claude is updating the lead with the new source. This usually takes a minute or two…"
)
REGENERATE_PROGRESS = (
    "Claude is writing the lead again from its sources. This usually takes a minute or two…"
)
UNEXPECTED_EXTRA = "Something went wrong while adding to this lead. Details are in the log."


def lead_context(draft: dict[str, Any]) -> str:
    steps = "\n".join(f"- {s['title']}: {s['detail']}" for s in draft.get("hunt_steps", []))
    return (
        f"Title: {draft.get('title', '')}\n"
        f"Summary: {draft.get('summary', '')}\n"
        f"Hypothesis: {draft.get('hypothesis', '')}\n"
        f"Hunt steps:\n{steps}"
    )


def existing_detections(draft: dict[str, Any]) -> str:
    parts = [
        f"Sigma rule {i + 1}: {r['title']}\n{r['yaml']}"
        for i, r in enumerate(draft.get("sigma_rules", []))
    ]
    parts += [
        f"XQL query {i + 1}: {q['title']}\n{q['query']}"
        for i, q in enumerate(draft.get("xql_queries", []))
    ]
    return "\n\n".join(parts) or "(none yet)"


def pairs(draft: dict[str, Any]) -> dict[tuple[str, int], tuple[str, int]]:
    """Which Sigma rules and XQL queries are translations of each other, both ways round:
    ("sigma", 0) -> ("xql", 3) means XQL query 3 matches Sigma rule 0."""
    found: dict[tuple[str, int], tuple[str, int]] = {}
    for kind, key in (("sigma", "sigma_rules"), ("xql", "xql_queries")):
        for i, item in enumerate(draft.get(key, [])):
            origin = item.get("based_on")
            if origin:
                found[(kind, i)] = (origin["kind"], origin["index"])
                found[(origin["kind"], origin["index"])] = (kind, i)
    return found


def _as_draft(which: str, title: str, purpose: str, text: str) -> SigmaDraft | XqlDraft:
    if which == "sigma":
        return SigmaDraft(title=title, purpose=purpose, yaml=text)
    return XqlDraft(title=title, purpose=purpose, query=text)


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def lead_for_article(conn: sqlite3.Connection, article_id: int) -> sqlite3.Row | None:
    """The lead written from this article alone (joint leads don't count)."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM leads WHERE article_id = ? ORDER BY id DESC LIMIT 1", (article_id,)
    ).fetchone()
    return row


@dataclass(frozen=True)
class NewSource:
    """A source about to be added to a lead: a news article, a link, or pasted text."""

    key: str  # "url:<canonical address>" or "text:<hash>", unique within a lead
    title: str
    url: str = ""
    article_id: int | None = None
    text: str = ""  # pasted text


def source_for_article(conn: sqlite3.Connection, article_id: int) -> NewSource:
    article = conn.execute(
        "SELECT id, url, title FROM articles WHERE id = ?", (article_id,)
    ).fetchone()
    if article is None:
        raise LookupError(article_id)
    return NewSource(
        key="url:" + canonical_article_url(article["url"]),
        title=article["title"],
        url=article["url"],
        article_id=int(article["id"]),
    )


def source_for_url(conn: sqlite3.Connection, url: str) -> NewSource:
    """A link, matched to the news article it points at when there is one. Raises ValueError for
    addresses that aren't http or https."""
    canonical = canonical_article_url(url)
    article = conn.execute(
        "SELECT id FROM articles WHERE canonical_url = ?", (canonical,)
    ).fetchone()
    if article is not None:
        return source_for_article(conn, int(article["id"]))
    clean = url.strip()
    return NewSource(key="url:" + canonical, title=clean, url=clean)


def source_for_text(text: str, title: str, url: str = "") -> NewSource:
    name = " ".join(title.split())[:200] or "Pasted text"
    return NewSource(key=text_key(text), title=name, url=url.strip(), text=text.strip())


def add_source_row(
    conn: sqlite3.Connection, lead_id: int, source: NewSource, read: ReadSource | None = None
) -> None:
    """List a source on a lead. With `read`, also keep what was learned reading it: a fetched
    page's text and title, and whether the article or only its summary was used."""
    text, text_source, note, title = source.text, "pasted" if source.text else "", "", source.title
    if read is not None:
        text_source, note, title = read.text_source, read.note, read.title
        if source.article_id is None:
            text = read.text
    conn.execute(
        "INSERT OR IGNORE INTO lead_sources(lead_id, article_id, url, title, source_key, text, "
        "text_source, note) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        (lead_id, source.article_id, source.url, title, source.key, text, text_source, note),
    )


def sources_of(conn: sqlite3.Connection, lead_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT s.*, f.title AS feed_title FROM lead_sources s "
            "LEFT JOIN articles a ON a.id = s.article_id LEFT JOIN feeds f ON f.id = a.feed_id "
            "WHERE s.lead_id = ? ORDER BY s.id",
            (lead_id,),
        )
    )


def stored_text(conn: sqlite3.Connection, lead_id: int) -> str:
    """All the source text Hunt Desk already has for a lead, without fetching anything."""
    rows = conn.execute(
        "SELECT COALESCE(t.text, s.text) AS text FROM lead_sources s "
        "LEFT JOIN article_text t ON t.article_id = s.article_id WHERE s.lead_id = ?",
        (lead_id,),
    )
    return "\n\n".join(r["text"] or "" for r in rows)


def create_for_article(conn: sqlite3.Connection, article_id: int) -> tuple[int, bool]:
    """The lead for this article: (id, needs_writing). An article only ever has one lead of its
    own; a failed one is reused when the hunter tries again."""
    source = source_for_article(conn, article_id)
    existing = lead_for_article(conn, article_id)
    if existing is not None:
        if existing["state"] in {"writing", "ready"}:
            return int(existing["id"]), False
        reset(conn, int(existing["id"]))
        return int(existing["id"]), True
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO leads(article_id, source_url, source_title, title, source_key) "
            "VALUES(?, ?, ?, ?, ?)",
            (article_id, source.url, source.title, source.title, source.key),
        )
        lead_id = int(cursor.lastrowid or 0)
        add_source_row(conn, lead_id, source)
    return lead_id, True


def text_key(text: str) -> str:
    """Pasted text is the same text however it's spaced or capitalised."""
    normal = " ".join(text.split()).lower()
    return "text:" + hashlib.sha256(normal.encode("utf-8")).hexdigest()


def joint_key(keys: list[str]) -> str:
    """The same set of articles is the same joint lead, in whatever order they were picked."""
    joined = "\n".join(sorted(set(keys)))
    return "joint:" + hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _existing(conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM leads WHERE source_key = ? ORDER BY id DESC LIMIT 1", (key,)
    ).fetchone()
    return row


@dataclass(frozen=True)
class Created:
    lead_id: int
    needs_writing: bool
    already_had: bool  # an earlier lead was written from the same page or text


def _reuse(conn: sqlite3.Connection, row: sqlite3.Row) -> Created:
    if row["state"] in {"writing", "ready"}:
        return Created(int(row["id"]), False, True)
    reset(conn, int(row["id"]))
    return Created(int(row["id"]), True, True)


def _create(conn: sqlite3.Connection, source: NewSource) -> Created:
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO leads(source_url, source_title, title, source_key) VALUES(?, ?, ?, ?)",
            (source.url, source.title, source.title, source.key),
        )
        lead_id = int(cursor.lastrowid or 0)
        add_source_row(conn, lead_id, source)
    return Created(lead_id, True, False)


def create_from_url(conn: sqlite3.Connection, url: str) -> Created:
    """A lead for a web page the hunter pasted. If the page is already in the news, this is the
    same as choosing Write lead on that article. Raises ValueError for addresses that aren't
    http or https."""
    source = source_for_url(conn, url)
    if source.article_id is not None:
        had = lead_for_article(conn, source.article_id) is not None
        lead_id, needs = create_for_article(conn, source.article_id)
        return Created(lead_id, needs, had)
    existing = _existing(conn, source.key)
    if existing is not None:
        return _reuse(conn, existing)
    return _create(conn, source)


def create_from_text(conn: sqlite3.Connection, text: str, title: str, url: str = "") -> Created:
    """A lead for text the hunter pasted, optionally with the address it came from."""
    source = source_for_text(text, title, url)
    existing = _existing(conn, source.key)
    if existing is not None:
        return _reuse(conn, existing)
    return _create(conn, source)


def joint_title(count: int) -> str:
    return f"Joint lead from {count} articles"


def create_joint(conn: sqlite3.Connection, article_ids: list[int]) -> Created:
    """One lead written from several news articles together. Picking the same articles again
    opens the same lead."""
    sources = [source_for_article(conn, i) for i in dict.fromkeys(article_ids)]
    if len(sources) < 2:
        raise ValueError("A joint lead needs at least two articles.")
    sources = sources[:MAX_AT_ONCE]
    key = joint_key([s.key for s in sources])
    existing = _existing(conn, key)
    if existing is not None:
        return _reuse(conn, existing)
    title = joint_title(len(sources))
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO leads(source_url, source_title, title, source_key) VALUES('', ?, ?, ?)",
            (title, title, key),
        )
        lead_id = int(cursor.lastrowid or 0)
        for source in sources:
            add_source_row(conn, lead_id, source)
    return Created(lead_id, True, False)


def reset(conn: sqlite3.Connection, lead_id: int) -> None:
    conn.execute(
        "UPDATE leads SET state = 'writing', problem = '', updated_at = ? WHERE id = ?",
        (now_iso(), lead_id),
    )


def mark_interrupted(conn: sqlite3.Connection) -> int:
    """Leads left 'writing' when the app last stopped can never finish; say so."""
    cursor = conn.execute(
        "UPDATE leads SET state = 'failed', problem = ? WHERE state = 'writing'", (CLOSED_MESSAGE,)
    )
    return cursor.rowcount


@dataclass(frozen=True)
class ReadSource:
    """A source with its text, ready to send to Claude."""

    row_id: int | None  # its lead_sources row, once it has one
    key: str
    url: str
    title: str
    feed: str
    text: str
    text_source: str  # "page", "summary", or "pasted"
    note: str = ""


class SourceUnreadable(Exception):
    """A source had no text to work from. The message is safe to show to the hunter."""


def iocs_from(sources: list[ReadSource], proposed: Sequence[tuple[str, str, str]]) -> list[IOCRow]:
    """Indicators found in the sources (each ignoring its own website) plus Claude's."""
    found = []
    for source in sources:
        found += extract(source.text, ignore_domains=frozenset({host_of(source.url)}))
    unique = list(dict.fromkeys(found))
    everything = "\n\n".join(s.text for s in sources)
    return merge(unique, proposed, everything)


def plan_fields(draft: dict[str, Any]) -> dict[str, Any]:
    """The lead without its detection content: what Claude rewrites on an update."""
    return {k: v for k, v in draft.items() if k not in {"sigma_rules", "xql_queries"}}


def build_body(draft: LeadDraft, sources: list[ReadSource], *, model: str) -> dict[str, Any]:
    proposed = [(i.type, i.value, i.context) for i in draft.iocs]
    iocs = [asdict(r) for r in iocs_from(sources, proposed)]
    return {
        "draft": {**draft.model_dump(), "sigma_rules": [], "xql_queries": []},
        "iocs": iocs,
        "sigma": [],
        "xql": [],
        "model": model,
    }


def all_source_text(sources: list[ReadSource]) -> str:
    """Every source's text in one block, each headed with where it came from."""
    if len(sources) == 1:
        return sources[0].text
    return "\n\n".join(
        f"--- Source {n}: {s.title} ({s.url or 'pasted text'}) ---\n{s.text}"
        for n, s in enumerate(sources, start=1)
    )


class LeadWriter:
    def __init__(self, conn: sqlite3.Connection, fetcher: SafeFetcher, ai: AIClient | None) -> None:
        self._conn = conn
        self._fetcher = fetcher
        self._ai = ai
        self._gate = asyncio.Semaphore(CONCURRENCY)
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._asked_at: dict[int, float] = {}
        self.progress: dict[int, str] = {}
        self.finished: list[Finished] = []

    @property
    def available(self) -> bool:
        return self._ai is not None

    def use(self, ai: AIClient | None) -> None:
        """Switch to another Claude client, after the user changes their key. Only call this
        while nothing is running."""
        self._ai = ai

    def start(self, lead_id: int) -> bool:
        if self._ai is None or lead_id in self._tasks:
            return False
        self.progress[lead_id] = "Waiting for another lead to finish…"
        self._asked_at[lead_id] = time.monotonic()
        task = asyncio.create_task(self._run(lead_id))
        self._tasks[lead_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(lead_id, None))
        return True

    async def wait(self, lead_id: int | None = None) -> None:
        if lead_id is None:
            tasks = list(self._tasks.values())
        else:
            task = self._tasks.get(lead_id)
            tasks = [task] if task else []
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def stop(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def recent(self) -> list[Finished]:
        now = datetime.now(UTC)
        self.finished = [f for f in self.finished if (now - f.at).total_seconds() < RECENT_SECONDS]
        return self.finished

    async def _run(self, lead_id: int) -> None:
        ok = False
        try:
            async with self._gate:
                ok = await self._write(lead_id)
        except (AIUnavailable, ledger.SpendLimitReached) as exc:
            self._fail(lead_id, "failed", str(exc))
        except asyncio.CancelledError:
            self._fail(lead_id, "failed", CLOSED_MESSAGE)
            raise
        except Exception as exc:
            # Log where it broke, never the message: it could quote article text.
            log.error(
                "Writing lead %s failed with %s:\n%s",
                lead_id,
                type(exc).__name__,
                "".join(traceback.format_tb(exc.__traceback__)),
            )
            self._fail(lead_id, "failed", UNEXPECTED_MESSAGE)
        finally:
            self.progress.pop(lead_id, None)
            row = self._conn.execute("SELECT title FROM leads WHERE id = ?", (lead_id,)).fetchone()
            if row is not None:
                message = f"Lead ready: {row['title']}." if ok else "A lead couldn't be written."
                self.finished.append(
                    Finished(lead_id, row["title"], ok, datetime.now(UTC), message)
                )

    def _start_job(self, lead_id: int, label: str, progress: str, job: Any) -> bool:
        """Run one add-on or update for a lead in the background. A lead has one job at a time."""
        if self._ai is None or lead_id in self._tasks:
            job.close()
            return False
        self.progress[lead_id] = progress
        task = asyncio.create_task(self._run_job(lead_id, label, job))
        self._tasks[lead_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(lead_id, None))
        return True

    def start_extend(
        self, lead_id: int, kind: ExtendKind, index: int | None = None, activity: str = ""
    ) -> bool:
        """Add Sigma rules or XQL queries to a lead: more of them, a translation of one, or one
        for activity the hunter pasted."""
        if self._ai is None or lead_id in self._tasks:
            return False
        job = self._extend(lead_id, kind, index, activity)
        return self._start_job(lead_id, kind, EXTEND_PROGRESS[kind], job)

    def start_thorough(self, lead_id: int, which: DetectionKind) -> bool:
        """Write Sigma rules or XQL queries in thorough mode: plan, draft, check, review."""
        if self._ai is None or lead_id in self._tasks:
            return False
        job = self._thorough(lead_id, which)
        return self._start_job(lead_id, f"thorough {which}", THOROUGH_PROGRESS[which], job)

    def start_review(self, lead_id: int, which: DetectionKind) -> bool:
        """Review the Sigma rules or XQL queries a lead already has, and propose changes."""
        if self._ai is None or lead_id in self._tasks:
            return False
        progress = REVIEW_PROGRESS.format(things="rules" if which == "sigma" else "queries")
        return self._start_job(lead_id, f"review {which}", progress, self._review(lead_id, which))

    def start_revise(self, lead_id: int, sources: list[NewSource]) -> bool:
        """Add sources to a finished lead and have Claude update it with what they say."""
        if self._ai is None or lead_id in self._tasks:
            return False
        return self._start_job(lead_id, "update", REVISE_PROGRESS, self._revise(lead_id, sources))

    def start_regenerate(self, lead_id: int) -> bool:
        """Write a finished lead again from scratch, from all its sources. Sigma rules and XQL
        queries are left for the hunter to ask for again."""
        if self._ai is None or lead_id in self._tasks:
            return False
        return self._start_job(lead_id, "rewrite", REGENERATE_PROGRESS, self._regenerate(lead_id))

    async def _run_job(self, lead_id: int, label: str, job: Any) -> None:
        ok, message = False, UNEXPECTED_EXTRA
        started = time.monotonic()
        try:
            async with self._gate:
                ok, message = await job
        except (AIUnavailable, ledger.SpendLimitReached) as exc:
            message = str(exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error(
                "Adding to lead %s failed with %s:\n%s",
                lead_id,
                type(exc).__name__,
                "".join(traceback.format_tb(exc.__traceback__)),
            )
        finally:
            self.progress.pop(lead_id, None)
            # Timings only, like the lead log line: nothing the lead or article says.
            log.info(
                "Lead %s %s %s in %.1fs",
                lead_id,
                label,
                "added" if ok else "added nothing",
                time.monotonic() - started,
            )
            row = self._conn.execute("SELECT title FROM leads WHERE id = ?", (lead_id,)).fetchone()
            if row is not None:
                self.finished.append(
                    Finished(lead_id, row["title"], ok, datetime.now(UTC), message)
                )

    async def _read(
        self,
        *,
        key: str,
        url: str,
        title: str,
        article_id: int | None,
        text: str,
        text_source: str,
        note: str = "",
        feed: str = "",
        row_id: int | None = None,
    ) -> ReadSource:
        """A source's text: the article (cached), the pasted text, or the page behind a link."""
        conn = self._conn
        if article_id is not None:
            got = await article_text(conn, self._fetcher, article_id)
            if not feed:
                feed_row = conn.execute(
                    "SELECT f.title FROM articles a JOIN feeds f ON f.id = a.feed_id "
                    "WHERE a.id = ?",
                    (article_id,),
                ).fetchone()
                feed = feed_row["title"] if feed_row else ""
            return ReadSource(row_id, key, url, title, feed, got.text, got.source, got.note)
        if text:
            return ReadSource(row_id, key, url, title, "", text, text_source or "pasted", note)
        page = await fetch_page(self._fetcher, url)
        if not page.text:
            raise SourceUnreadable(unreadable_page_message(page.note))
        if page.title and title == url:
            title = page.title
        if row_id is not None:
            # Kept, so trying again or updating the lead doesn't fetch the page again.
            conn.execute(
                "UPDATE lead_sources SET text = ?, text_source = 'page', title = ? WHERE id = ?",
                (page.text, title, row_id),
            )
        return ReadSource(row_id, key, url, title, "", page.text, "page")

    async def _read_rows(self, rows: list[sqlite3.Row]) -> list[ReadSource]:
        return [
            await self._read(
                key=r["source_key"],
                url=r["url"],
                title=r["title"],
                article_id=r["article_id"],
                text=r["text"],
                text_source=r["text_source"],
                note=r["note"],
                feed=r["feed_title"] or "",
                row_id=r["id"],
            )
            for r in rows
        ]

    @staticmethod
    def _for_claude(sources: list[ReadSource]) -> list[LeadSource]:
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        return [
            LeadSource(
                url=s.url,
                title=s.title,
                feed=s.feed,
                text=s.text,
                text_source=s.text_source,
                today=today,
            )
            for s in sources
            if s.text.strip()
        ]

    async def _extend(
        self, lead_id: int, kind: ExtendKind, index: int | None, activity: str
    ) -> tuple[bool, str]:
        assert self._ai is not None
        conn = self._conn
        settings = load_settings(conn)
        ledger.check_budget(conn, settings.daily_cap_usd)
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if lead is None or lead["state"] != "ready":
            return False, "That lead isn't finished yet."
        body = json.loads(lead["body"] or "{}")
        draft: dict[str, Any] = body["draft"]
        rules, queries = draft.setdefault("sigma_rules", []), draft.setdefault("xql_queries", [])
        which, _most = EXTEND_LIMITS[kind]

        item = ""
        if kind == "sigma_to_xql":
            if index is None or not 0 <= index < len(rules):
                return False, "That Sigma rule no longer exists."
            item = rules[index]["yaml"]
        elif kind == "xql_to_sigma":
            if index is None or not 0 <= index < len(queries):
                return False, "That XQL query no longer exists."
            item = queries[index]["query"]
        if which == "xql" and len(queries) >= MAX_XQL_QUERIES:
            return False, f"This lead already has {MAX_XQL_QUERIES} XQL queries."
        if which == "sigma" and len(rules) >= MAX_SIGMA_RULES:
            return False, f"This lead already has {MAX_SIGMA_RULES} Sigma rules."

        article = ""
        if kind in {"more_sigma", "more_xql"}:
            article = all_source_text(await self._read_rows(sources_of(conn, lead_id)))

        request = ExtendRequest(
            kind=kind,
            lead=lead_context(draft),
            existing=existing_detections(draft),
            item=item,
            article=article,
            activity=activity[:MAX_ACTIVITY_CHARS],
            source_url=lead["source_url"],
            today=datetime.now(UTC).strftime("%Y-%m-%d"),
        )
        response = await self._ai.extend(request)
        cost = self._record(response.usage)

        def add_cost() -> None:
            conn.execute("UPDATE leads SET cost_usd = cost_usd + ? WHERE id = ?", (cost, lead_id))

        if response.refused:
            add_cost()
            return False, "Claude declined to write that (its safety checks flagged it)."
        new_rules, checks, fix_cost = await self._check_rules(
            response.sigma_rules[: MAX_SIGMA_RULES - len(rules)], settings.daily_cap_usd
        )
        cost += fix_cost
        new_queries = response.xql_queries[: MAX_XQL_QUERIES - len(queries)]
        if not new_rules and not new_queries:
            add_cost()
            if kind in {"more_sigma", "more_xql"} and (rules if which == "sigma" else queries):
                what = "rules" if which == "sigma" else "queries"
                return False, (
                    f"Claude found nothing in the sources that the {what} on "
                    f"“{lead['title']}” don't already cover."
                )
            return False, "Claude didn't send back anything to add. Try again."

        extra: dict[str, Any] = {}
        if kind == "sigma_to_xql":
            extra = {"based_on": {"kind": "sigma", "index": index}}
        elif kind == "xql_to_sigma":
            extra = {"based_on": {"kind": "xql", "index": index}}
        elif kind in {"activity_sigma", "activity_xql"}:
            extra = {"from_activity": activity[:MAX_ACTIVITY_CHARS]}
        with transaction(conn):
            # Read the body again: the hunter may have edited indicators in the meantime.
            latest = json.loads(
                conn.execute("SELECT body FROM leads WHERE id = ?", (lead_id,)).fetchone()["body"]
            )
            d = latest["draft"]
            d.setdefault("sigma_rules", []).extend(
                {**rule.model_dump(), **extra} for rule in new_rules
            )
            d.setdefault("xql_queries", []).extend(
                {**query.model_dump(), **extra} for query in new_queries
            )
            latest.setdefault("sigma", []).extend(checks)
            latest.setdefault("xql", []).extend(asdict(lint_xql(q.query)) for q in new_queries)
            conn.execute(
                "UPDATE leads SET body = ?, cost_usd = cost_usd + ?, updated_at = ? WHERE id = ?",
                (json.dumps(latest), cost, now_iso(), lead_id),
            )
        title = lead["title"]
        if kind == "sigma_to_xql":
            return True, f"Added a matching XQL query to “{title}”."
        if kind == "xql_to_sigma":
            return True, f"Added a matching Sigma rule to “{title}”."
        if kind == "activity_sigma":
            return True, f"Added a Sigma rule for your activity to “{title}”."
        if kind == "activity_xql":
            return True, f"Added an XQL query for your activity to “{title}”."
        if which == "sigma":
            noun = "Sigma rule" if len(new_rules) == 1 else "Sigma rules"
            return True, f"Added {len(new_rules)} {noun} to “{title}”."
        noun = "XQL query" if len(new_queries) == 1 else "XQL queries"
        return True, f"Added {len(new_queries)} {noun} to “{title}”."

    def _ready_lead(self, lead_id: int) -> sqlite3.Row | None:
        lead = self._conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return lead if lead is not None and lead["state"] == "ready" else None

    async def _check_drafts(
        self, which: DetectionKind, drafts: list[Any], cap: float, *, repair: bool
    ) -> tuple[list[Any], list[dict[str, Any]], float]:
        """Hunt Desk's own checks: pySigma (with one repair call when `repair`) or the XQL lint."""
        if which == "xql":
            return drafts, [asdict(lint_xql(d.query)) for d in drafts], 0.0
        if repair:
            return await self._check_rules(drafts, cap)
        checks = []
        for d in drafts:
            result = check_sigma(d.yaml)
            checks.append({"ok": result.ok, "problems": result.problems, "fixed": False})
        return drafts, checks, 0.0

    def _request_basics(self, lead: sqlite3.Row, draft: dict[str, Any]) -> dict[str, Any]:
        return {
            "lead": lead_context(draft),
            "profile": load_settings(self._conn).profile,
            "source_url": lead["source_url"],
            "today": datetime.now(UTC).strftime("%Y-%m-%d"),
        }

    async def _thorough(self, lead_id: int, which: DetectionKind) -> tuple[bool, str]:
        assert self._ai is not None
        conn = self._conn
        cap = load_settings(conn).daily_cap_usd
        ledger.check_budget(conn, cap)
        lead = self._ready_lead(lead_id)
        if lead is None:
            return False, "That lead isn't finished yet."
        body = json.loads(lead["body"] or "{}")
        draft: dict[str, Any] = body["draft"]
        existing = draft.get(thorough.LIST_KEY[which], [])
        most = MAX_SIGMA_RULES if which == "sigma" else MAX_XQL_QUERIES
        room = min(thorough.THOROUGH_MOST_NEW, most - len(existing))
        if room <= 0:
            return False, f"This lead already has {thorough.counted(which, most)}."
        article = all_source_text(await self._read_rows(sources_of(conn, lead_id)))
        basics = self._request_basics(lead, draft)
        title = lead["title"]
        cost = 0.0

        def add_cost() -> None:
            conn.execute("UPDATE leads SET cost_usd = cost_usd + ? WHERE id = ?", (cost, lead_id))

        # Step 1: map the behaviour and draft.
        drafted = await self._ai.draft_thorough(
            ThoroughRequest(
                which=which,
                existing=thorough.existing_text(existing, which),
                article=article,
                room=room,
                **basics,
            )
        )
        cost += self._record(drafted.usage)
        if drafted.plan is None:
            add_cost()
            if drafted.refused:
                return False, "Claude declined to write that (its safety checks flagged it)."
            return False, "Claude's answer was cut off before it finished. Try again."
        plan = drafted.plan
        drafts: list[SigmaDraft | XqlDraft] = []
        drafts += plan.sigma_rules if which == "sigma" else plan.xql_queries
        drafts = drafts[:room]
        drafts, checks, _ = await self._check_drafts(which, drafts, cap, repair=False)

        # Step 2: a separate review of the drafts against the sources and the existing items.
        changes: list[dict[str, str]] = []
        note = ""
        review = None
        if drafts:
            self.progress[lead_id] = THOROUGH_REVIEW_PROGRESS.format(
                things="rules" if which == "sigma" else "queries"
            )
            ledger.check_budget(conn, cap)
            reviewed = await self._ai.review_detections(
                ReviewRequest(
                    which=which,
                    judge="new",
                    article=article,
                    items=thorough.review_items(
                        which, existing, body.get(which, []), drafts, checks
                    ),
                    room=room,
                    plan=thorough.plan_text(plan),
                    **basics,
                )
            )
            cost += self._record(reviewed.usage)
            review = reviewed.review
        if review is not None:
            outcome = thorough.settle_new(drafts, review, which, room)
            final, changes = outcome.kept, outcome.changes
        else:
            final = drafts
            changes = [{"title": d.title, "action": "added", "why": ""} for d in drafts]
            if drafts:
                note = (
                    "The second review didn't finish, so these weren't reviewed. Check them "
                    "closely."
                )
        final, final_checks, fix_cost = await self._check_drafts(which, final, cap, repair=True)
        cost += fix_cost
        report = thorough.panel("write", review, changes, at=now_iso(), plan=plan, note=note)

        with transaction(conn):
            latest = json.loads(
                conn.execute("SELECT body FROM leads WHERE id = ?", (lead_id,)).fetchone()["body"]
            )
            d = latest["draft"]
            items = d.setdefault(thorough.LIST_KEY[which], [])
            # Something else may have been added meanwhile: stay within the limit.
            final = final[: max(0, most - len(items))]
            items.extend(item.model_dump() for item in final)
            latest.setdefault(which, []).extend(final_checks[: len(final)])
            latest.setdefault("reviews", {})[which] = report
            conn.execute(
                "UPDATE leads SET body = ?, cost_usd = cost_usd + ?, updated_at = ? WHERE id = ?",
                (json.dumps(latest), cost, now_iso(), lead_id),
            )
        if not final:
            return True, (
                f"Thorough mode found nothing worth adding to “{title}”. The coverage review "
                f"on the {'Sigma' if which == 'sigma' else 'XQL'} tab says why."
            )
        dropped = sum(1 for c in changes if c["action"] == "dropped")
        extra = f", and dropped {dropped} weak or duplicate draft{'s' if dropped != 1 else ''}"
        return True, (
            f"Added {thorough.counted(which, len(final))} to “{title}” in thorough mode"
            f"{extra if dropped else ''}."
        )

    async def _review(self, lead_id: int, which: DetectionKind) -> tuple[bool, str]:
        assert self._ai is not None
        conn = self._conn
        cap = load_settings(conn).daily_cap_usd
        ledger.check_budget(conn, cap)
        lead = self._ready_lead(lead_id)
        if lead is None:
            return False, "That lead isn't finished yet."
        body = json.loads(lead["body"] or "{}")
        draft: dict[str, Any] = body["draft"]
        existing = draft.get(thorough.LIST_KEY[which], [])
        if not existing:
            return False, f"This lead has no {thorough.noun(which, 2)} to review yet."
        most = MAX_SIGMA_RULES if which == "sigma" else MAX_XQL_QUERIES
        room = max(2, min(thorough.THOROUGH_MOST_NEW, most - len(existing)))
        article = all_source_text(await self._read_rows(sources_of(conn, lead_id)))
        title = lead["title"]
        reviewed = await self._ai.review_detections(
            ReviewRequest(
                which=which,
                judge="existing",
                article=article,
                items=thorough.review_items(which, existing, body.get(which, [])),
                room=room,
                **self._request_basics(lead, draft),
            )
        )
        cost = self._record(reviewed.usage)
        review = reviewed.review
        if review is None:
            conn.execute("UPDATE leads SET cost_usd = cost_usd + ? WHERE id = ?", (cost, lead_id))
            if reviewed.refused:
                return False, "Claude declined to review these (its safety checks flagged it)."
            return False, "Claude's answer was cut off before it finished. Try again."

        proposal = thorough.proposal_from(existing, review, which)
        fixes = [i for i in proposal["items"] if i["action"] == "fix"]
        fix_drafts = [_as_draft(which, i["title"], "", i["text"]) for i in fixes]
        new_drafts = thorough.new_from_review(review, which)
        checked, checks, fix_cost = await self._check_drafts(
            which, [*fix_drafts, *new_drafts], cap, repair=True
        )
        cost += fix_cost
        for item, d, check in zip(fixes, checked, checks, strict=False):
            item["text"], item["check"] = thorough.text_of(d), check
            item["new_title"] = thorough.title_from(which, item["text"], item["title"])
        for d, check in zip(checked[len(fixes) :], checks[len(fixes) :], strict=True):
            proposal["new"].append(
                {
                    "title": d.title,
                    "purpose": d.purpose,
                    "text": thorough.text_of(d),
                    "check": check,
                }
            )
        pending = thorough.has_changes(proposal)
        report = thorough.panel("review", review, thorough.proposal_changes(proposal), at=now_iso())
        report["pending"] = pending

        with transaction(conn):
            latest = json.loads(
                conn.execute("SELECT body FROM leads WHERE id = ?", (lead_id,)).fetchone()["body"]
            )
            latest.setdefault("reviews", {})[which] = report
            proposals = latest.setdefault("proposals", {})
            proposals.pop(which, None)
            current = latest["draft"].get(thorough.LIST_KEY[which], [])
            if pending and thorough.fingerprint(current, which) == proposal["fingerprint"]:
                proposals[which] = proposal
            conn.execute(
                "UPDATE leads SET body = ?, cost_usd = cost_usd + ?, updated_at = ? WHERE id = ?",
                (json.dumps(latest), cost, now_iso(), lead_id),
            )
        tab = "Sigma" if which == "sigma" else "XQL"
        if not pending:
            return True, (
                f"The review found nothing to change in the {thorough.noun(which, 2)} on "
                f"“{title}”. Its coverage notes are on the {tab} tab."
            )
        return True, (
            f"The review suggests changes to the {thorough.noun(which, 2)} on “{title}”. Check "
            f"them on the {tab} tab, then apply or discard them."
        )

    async def _revise(self, lead_id: int, new: list[NewSource]) -> tuple[bool, str]:
        assert self._ai is not None
        conn = self._conn
        settings = load_settings(conn)
        ledger.check_budget(conn, settings.daily_cap_usd)
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if lead is None or lead["state"] != "ready":
            return False, "That lead isn't finished yet."
        rows = sources_of(conn, lead_id)
        have = {r["source_key"] for r in rows}
        fresh = [n for n in dict.fromkeys(new) if n.key not in have]
        if not fresh:
            return False, f"Those are already sources of “{lead['title']}”."
        room = MAX_SOURCES - len(rows)
        if room <= 0:
            return False, f"“{lead['title']}” already has {MAX_SOURCES} sources, the most it can."
        fresh = fresh[:room]
        try:
            new_read = [
                await self._read(
                    key=n.key,
                    url=n.url,
                    title=n.title,
                    article_id=n.article_id,
                    text=n.text,
                    text_source="pasted" if n.text else "",
                )
                for n in fresh
            ]
        except SourceUnreadable as exc:
            return False, str(exc)
        if not any(r.text.strip() for r in new_read):
            return False, NO_TEXT_MESSAGE
        old_read = []
        for row in rows:
            with contextlib.suppress(SourceUnreadable, LookupError):
                old_read += await self._read_rows([row])

        body = json.loads(lead["body"] or "{}")
        current = json.dumps(plan_fields(body.get("draft") or {}), ensure_ascii=False)
        started = time.monotonic()
        response = await self._ai.write_lead(
            self._for_claude(new_read), settings.profile, current=current
        )
        cost = self._record(response.usage)
        if response.refused or response.draft is None:
            conn.execute("UPDATE leads SET cost_usd = cost_usd + ? WHERE id = ?", (cost, lead_id))
            if response.refused:
                return False, (
                    "Claude declined to update the lead from that source (its safety checks "
                    "flagged it). The lead is unchanged."
                )
            return False, "Claude's answer was cut off, so the lead is unchanged. Try again."

        draft = response.draft
        proposed = [(i.type, i.value, i.context) for i in draft.iocs]
        found = []
        for source in new_read:
            found += extract(source.text, ignore_domains=frozenset({host_of(source.url)}))
        new_rows = merge(
            list(dict.fromkeys(found)), proposed, all_source_text([*old_read, *new_read])
        )
        with transaction(conn):
            latest = json.loads(
                conn.execute("SELECT body FROM leads WHERE id = ?", (lead_id,)).fetchone()["body"]
            )
            old = latest.get("draft") or {}
            latest["draft"] = {
                **draft.model_dump(),
                "sigma_rules": old.get("sigma_rules", []),
                "xql_queries": old.get("xql_queries", []),
            }
            added = merge_new(latest, new_rows)
            latest["model"] = response.model
            for n, r in zip(fresh, new_read, strict=True):
                add_source_row(conn, lead_id, n, r)
            conn.execute(
                "UPDATE leads SET title = ?, body = ?, model = ?, cost_usd = cost_usd + ?, "
                "updated_at = ? WHERE id = ?",
                (draft.title, json.dumps(latest), response.model, cost, now_iso(), lead_id),
            )
        log.info(
            "Lead %s updated from %d new source(s): Claude %.1fs",
            lead_id,
            len(fresh),
            time.monotonic() - started,
        )
        what = "source" if len(fresh) == 1 else "sources"
        message = f"Updated “{draft.title}” with {len(fresh)} new {what}"
        if added:
            message += f" and {added} new indicator{'s' if added != 1 else ''}"
        return True, message + "."

    async def _regenerate(self, lead_id: int) -> tuple[bool, str]:
        """Like writing the lead the first time, but the old lead stays until the new one is
        ready, and the hunter's own indicator changes carry over."""
        assert self._ai is not None
        conn = self._conn
        settings = load_settings(conn)
        ledger.check_budget(conn, settings.daily_cap_usd)
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if lead is None or lead["state"] != "ready":
            return False, "That lead isn't finished yet."
        started = time.monotonic()
        try:
            read = await self._read_rows(sources_of(conn, lead_id))
        except SourceUnreadable as exc:
            return False, f"{exc} The lead is unchanged."
        sources = self._for_claude(read)
        if not sources:
            return False, f"{NO_TEXT_MESSAGE} The lead is unchanged."
        read_seconds = time.monotonic() - started

        response = await self._ai.write_lead(sources, settings.profile)
        cost = self._record(response.usage)
        if response.refused or response.draft is None:
            conn.execute("UPDATE leads SET cost_usd = cost_usd + ? WHERE id = ?", (cost, lead_id))
            if response.refused:
                return False, (
                    "Claude declined to rewrite the lead (its safety checks flagged it). The lead "
                    "is unchanged."
                )
            return False, "Claude's answer was cut off, so the lead is unchanged. Try again."

        draft = response.draft
        fresh = build_body(draft, read, model=response.model)
        with transaction(conn):
            # Read the body again, so nothing the hunter changed meanwhile is lost.
            latest = json.loads(
                conn.execute("SELECT body FROM leads WHERE id = ?", (lead_id,)).fetchone()["body"]
                or "{}"
            )
            carry_over(latest, fresh)
            for r in read:
                if r.row_id is not None:
                    conn.execute(
                        "UPDATE lead_sources SET text_source = ?, note = ? WHERE id = ?",
                        (r.text_source, r.note, r.row_id),
                    )
            conn.execute(
                "UPDATE leads SET title = ?, body = ?, model = ?, cost_usd = cost_usd + ?, "
                "updated_at = ? WHERE id = ?",
                (draft.title, json.dumps(fresh), response.model, cost, now_iso(), lead_id),
            )
        # Timings only: nothing about what the sources or lead say.
        log.info(
            "Lead %s written again from %d source(s): read %.1fs, Claude %.1fs",
            lead_id,
            len(read),
            read_seconds,
            time.monotonic() - started - read_seconds,
        )
        what = "source" if len(read) == 1 else f"{len(read)} sources"
        return True, f"Rewrote “{draft.title}” from its {what}."

    async def _check_rules(
        self, rules: list[SigmaDraft], cap: float
    ) -> tuple[list[SigmaDraft], list[dict[str, Any]], float]:
        """Check each rule with pySigma. A rule that fails gets one fix from Claude, kept if it
        helps. Returns the rules, each one's check result, and what the fixes cost."""
        assert self._ai is not None
        checked = list(rules)
        results: list[dict[str, Any]] = []
        cost = 0.0
        for i, rule in enumerate(checked):
            result = check_sigma(rule.yaml)
            fixed = False
            if not result.ok:
                ledger.check_budget(self._conn, cap)
                repair = await self._ai.fix_sigma(rule.yaml, result.problems)
                cost += self._record(repair.usage)
                if repair.yaml:
                    retry = check_sigma(repair.yaml)
                    if retry.ok or len(retry.problems) < len(result.problems):
                        checked[i] = rule.model_copy(update={"yaml": repair.yaml})
                        result, fixed = retry, True
            results.append({"ok": result.ok, "problems": result.problems, "fixed": fixed})
        return checked, results, cost

    def _fail(self, lead_id: int, state: str, message: str) -> None:
        self._conn.execute(
            "UPDATE leads SET state = ?, problem = ?, updated_at = ? WHERE id = ?",
            (state, message, now_iso(), lead_id),
        )

    def _record(self, usage: list[Usage]) -> float:
        for u in usage:
            ledger.record(self._conn, "lead", u)
        return sum(u.cost_usd for u in usage)

    async def _write(self, lead_id: int) -> bool:
        assert self._ai is not None
        conn = self._conn
        settings = load_settings(conn)
        ledger.check_budget(conn, settings.daily_cap_usd)
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if lead is None:
            return False
        rows = sources_of(conn, lead_id)
        self.progress[lead_id] = (
            "Reading the article…" if len(rows) == 1 else f"Reading the {len(rows)} articles…"
        )
        started = time.monotonic()
        asked = self._asked_at.pop(lead_id, started)
        log.info("Lead %s started %.1fs after it was asked for", lead_id, started - asked)
        try:
            read = await self._read_rows(rows)
        except SourceUnreadable as exc:
            self._fail(lead_id, "failed", str(exc))
            return False
        if len(read) == 1 and lead["source_title"] == lead["source_url"] != read[0].title:
            conn.execute(
                "UPDATE leads SET source_title = ?, title = ? WHERE id = ?",
                (read[0].title, read[0].title, lead_id),
            )
        read_seconds = time.monotonic() - started
        if not any(r.text.strip() for r in read):
            self._fail(lead_id, "failed", NO_TEXT_MESSAGE)
            return False

        self.progress[lead_id] = "Claude is writing the lead. This usually takes a minute or two…"
        response = await self._ai.write_lead(self._for_claude(read), settings.profile)
        write_seconds = time.monotonic() - started - read_seconds
        cost = self._record(response.usage)
        if response.refused:
            self._fail(lead_id, "declined", DECLINED_MESSAGE)
            conn.execute("UPDATE leads SET cost_usd = cost_usd + ? WHERE id = ?", (cost, lead_id))
            return False
        if response.draft is None:
            self._fail(lead_id, "failed", TRUNCATED_MESSAGE)
            conn.execute("UPDATE leads SET cost_usd = cost_usd + ? WHERE id = ?", (cost, lead_id))
            return False

        draft = response.draft
        body = build_body(draft, read, model=response.model)
        # Timings only: nothing about what the article or lead says.
        log.info(
            "Lead %s ready: read %.1fs (%s), Claude %.1fs",
            lead_id,
            read_seconds,
            ", ".join(r.text_source for r in read),
            write_seconds,
        )
        with transaction(conn):
            for r in read:
                if r.row_id is not None:
                    conn.execute(
                        "UPDATE lead_sources SET text_source = ?, note = ? WHERE id = ?",
                        (r.text_source, r.note, r.row_id),
                    )
            conn.execute(
                "UPDATE leads SET state = 'ready', problem = '', title = ?, body = ?, model = ?, "
                "cost_usd = cost_usd + ?, updated_at = ? WHERE id = ?",
                (draft.title, json.dumps(body), response.model, cost, now_iso(), lead_id),
            )
        return True
