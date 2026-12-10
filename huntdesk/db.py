"""SQLite storage. Schema changes are numbered migrations tracked in PRAGMA user_version."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

MIGRATIONS: list[str] = [
    # 1: feeds, articles, settings
    """
    CREATE TABLE feeds (
        id INTEGER PRIMARY KEY,
        title TEXT NOT NULL,
        xml_url TEXT NOT NULL UNIQUE,
        html_url TEXT,
        folder TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        etag TEXT,
        last_modified TEXT,
        last_fetch_at TEXT,
        last_status TEXT,
        last_error TEXT,
        added_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    );
    CREATE TABLE articles (
        id INTEGER PRIMARY KEY,
        feed_id INTEGER NOT NULL REFERENCES feeds(id) ON DELETE CASCADE,
        url TEXT NOT NULL,
        canonical_url TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        author TEXT,
        published_at TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        content_hash TEXT NOT NULL,
        fetched_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        dismissed INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX articles_published ON articles(published_at DESC);
    CREATE INDEX articles_hash ON articles(content_hash);
    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    # 2: items a feed listed that were deliberately not stored (over the per-check cap, or old
    # undated entries on a first check), so they're never treated as new later.
    """
    CREATE TABLE seen_urls (
        canonical_url TEXT PRIMARY KEY,
        feed_id INTEGER NOT NULL REFERENCES feeds(id) ON DELETE CASCADE,
        seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    );
    """,
    # 3: Claude's triage of each article, and a ledger of every Claude call's token use and cost.
    """
    CREATE TABLE triage (
        article_id INTEGER PRIMARY KEY REFERENCES articles(id) ON DELETE CASCADE,
        status TEXT NOT NULL CHECK (status IN ('scored', 'declined')),
        score INTEGER,
        why TEXT,
        huntable INTEGER,
        has_iocs INTEGER,
        platforms TEXT NOT NULL DEFAULT '[]',
        names TEXT NOT NULL DEFAULT '[]',
        techniques TEXT NOT NULL DEFAULT '[]',
        model TEXT NOT NULL,
        scored_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    );
    CREATE INDEX triage_score ON triage(score DESC);
    CREATE TABLE ai_usage (
        id INTEGER PRIMARY KEY,
        at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        purpose TEXT NOT NULL,
        model TEXT NOT NULL,
        input_tokens INTEGER NOT NULL,
        output_tokens INTEGER NOT NULL,
        cache_read_tokens INTEGER NOT NULL,
        cache_write_tokens INTEGER NOT NULL,
        cost_usd REAL NOT NULL
    );
    CREATE INDEX ai_usage_at ON ai_usage(at);
    """,
    # 4: hunt leads, and the cached full text of articles leads were written from.
    """
    CREATE TABLE article_text (
        article_id INTEGER PRIMARY KEY REFERENCES articles(id) ON DELETE CASCADE,
        text TEXT NOT NULL,
        source TEXT NOT NULL CHECK (source IN ('page', 'summary')),
        note TEXT NOT NULL DEFAULT '',
        fetched_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    );
    CREATE TABLE leads (
        id INTEGER PRIMARY KEY,
        article_id INTEGER REFERENCES articles(id) ON DELETE SET NULL,
        source_url TEXT NOT NULL,
        source_title TEXT NOT NULL,
        title TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'new'
            CHECK (status IN ('new', 'hunting', 'done', 'dropped')),
        state TEXT NOT NULL DEFAULT 'writing'
            CHECK (state IN ('writing', 'ready', 'failed', 'declined')),
        problem TEXT NOT NULL DEFAULT '',
        body TEXT NOT NULL DEFAULT '{}',
        model TEXT NOT NULL DEFAULT '',
        cost_usd REAL NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    );
    CREATE INDEX leads_article ON leads(article_id);
    CREATE INDEX leads_created ON leads(created_at DESC);
    """,
    # 5: what each lead was written from ("url:<canonical address>" or "text:<hash>"), so the same
    # page or pasted text never gets a second lead.
    """
    ALTER TABLE leads ADD COLUMN source_key TEXT NOT NULL DEFAULT '';
    UPDATE leads SET source_key = 'url:' || (
        SELECT canonical_url FROM articles WHERE articles.id = leads.article_id
    ) WHERE article_id IS NOT NULL;
    CREATE INDEX leads_source_key ON leads(source_key);
    """,
    # 6: a lead can be written from several articles, and more can be added later. The leads
    # row keeps its first source as before; this lists every source, the first one included.
    # `text` holds pasted text, or a fetched page that isn't in the news, so it's read once.
    """
    CREATE TABLE lead_sources (
        id INTEGER PRIMARY KEY,
        lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
        article_id INTEGER REFERENCES articles(id) ON DELETE SET NULL,
        url TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        source_key TEXT NOT NULL,
        text TEXT NOT NULL DEFAULT '',
        text_source TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        added_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        UNIQUE (lead_id, source_key)
    );
    CREATE INDEX lead_sources_article ON lead_sources(article_id);
    INSERT INTO lead_sources(lead_id, article_id, url, title, source_key, text, text_source,
        note, added_at)
    SELECT id, article_id, source_url, source_title,
        CASE WHEN source_key = '' THEN 'lead:' || id ELSE source_key END,
        COALESCE(json_extract(body, '$.source_text'), ''),
        COALESCE(json_extract(body, '$.text_source'), ''),
        COALESCE(json_extract(body, '$.text_note'), ''),
        created_at
    FROM leads
    """,
]


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, script in enumerate(MIGRATIONS, start=1):
        if number <= current:
            continue
        with transaction(conn):
            for statement in _split(script):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {number}")


def _split(script: str) -> list[str]:
    return [part.strip() for part in script.split(";") if part.strip()]


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run several writes as one unit: all of them land, or none do."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def get_setting(conn: sqlite3.Connection, key: str, default: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
