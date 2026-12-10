from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import keyring
import pytest

from huntdesk.db import connect, migrate
from huntdesk.feeds.opml import ImportResult, import_opml, parse_opml
from tests.memory_keyring import MemoryKeyring

FIXTURES = Path(__file__).parent / "fixtures"

# What a browser sends with a form post from Hunt Desk's own pages. Test clients send it by
# default, because Hunt Desk refuses posts that don't say where they came from.
SAME_ORIGIN = {"origin": "http://testserver"}


@pytest.fixture(autouse=True)
def memory_keyring(monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryKeyring]:
    """Every test gets an empty in-memory password store, never the real Keychain, and no
    ANTHROPIC_API_KEY from the shell it was started in."""
    store = MemoryKeyring()
    keyring.set_keyring(store)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    yield store


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = connect(tmp_path / "test.sqlite3")
    migrate(c)
    yield c
    c.close()


@pytest.fixture
def opml_bytes() -> bytes:
    return (FIXTURES / "subscriptions.opml").read_bytes()


def import_blogs(conn: sqlite3.Connection, data: bytes) -> ImportResult:
    """Import the test feed list the way most tests want it: the Blogs folder only, with
    "[DO NOT USE]" feeds switched off."""
    return import_opml(conn, parse_opml(data), {"Blogs"}, switch_off_marked=True)
