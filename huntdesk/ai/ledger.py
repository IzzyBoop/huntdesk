"""Records what each Claude call cost, and enforces the daily spending limit."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from huntdesk.ai.pricing import Usage


class SpendLimitReached(Exception):
    """Today's spending limit has been reached. The message is safe to show to the user."""


def record(conn: sqlite3.Connection, purpose: str, usage: Usage) -> None:
    conn.execute(
        "INSERT INTO ai_usage(purpose, model, input_tokens, output_tokens, cache_read_tokens, "
        "cache_write_tokens, cost_usd) VALUES(?, ?, ?, ?, ?, ?, ?)",
        (
            purpose,
            usage.model,
            usage.input_tokens,
            usage.output_tokens,
            usage.cache_read_tokens,
            usage.cache_write_tokens,
            usage.cost_usd,
        ),
    )


def spent_today(conn: sqlite3.Connection, now: datetime | None = None) -> float:
    """Estimated spend so far today. Days run midnight to midnight UTC."""
    day = (now or datetime.now(UTC)).strftime("%Y-%m-%d")
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0) FROM ai_usage WHERE substr(at, 1, 10) = ?", (day,)
    ).fetchone()
    return float(row[0])


def usage_today(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    return conn.execute(
        "SELECT purpose, model, COUNT(*) AS calls, SUM(input_tokens + cache_read_tokens + "
        "cache_write_tokens) AS tokens_in, SUM(output_tokens) AS tokens_out, "
        "SUM(cost_usd) AS cost FROM ai_usage WHERE substr(at, 1, 10) = ? "
        "GROUP BY purpose, model ORDER BY purpose",
        (day,),
    ).fetchall()


def check_budget(conn: sqlite3.Connection, cap_usd: float) -> None:
    spent = spent_today(conn)
    if spent >= cap_usd:
        raise SpendLimitReached(
            f"Today's Claude spending limit (${cap_usd:.2f}) has been reached, so Claude work is "
            "paused until midnight UTC. You can raise the limit in Settings."
        )
