"""Starts a real Hunt Desk server for browser tests. It never touches the network: every outbound
request is answered from generated fixture files."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, Response

from tests.conftest import FIXTURES

ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _write_fresh_feeds(web: Path) -> None:
    """Copy the fixture feeds, re-dated to the last few days so they're always 'recent'."""
    shutil.copytree(FIXTURES / "web", web)
    now = datetime.now(UTC)
    rss = web / "feeds.example.com/research.xml"
    text = rss.read_text()
    for day in (1, 2, 3):
        old = f"0{day} Dec 2026 10:00:00 +0000"
        new = (now - timedelta(days=4 - day)).strftime("%d %b %Y %H:%M:%S +0000")
        text = text.replace(old, new)
    rss.write_text(text)
    atom = web / "blog.example.org/atom.xml"
    stamp = (now - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    atom.write_text(atom.read_text().replace("2026-12-05T08:00:00Z", stamp))
    added = web / "news.example.net/feed.xml"
    when = (now - timedelta(hours=3)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    added.write_text(added.read_text().replace("Fri, 05 Dec 2026 10:00:00 +0000", when))


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    web = tmp_path / "web"
    _write_fresh_feeds(web)
    port = _free_port()
    env = {
        **os.environ,
        "HUNTDESK_DATA": str(tmp_path / "data"),
        "HUNTDESK_TEST_FIXTURES": str(web),
        "HUNTDESK_NO_SCHEDULER": "1",
        # Never call the real Claude API from tests.
        "HUNTDESK_FAKE_AI": "1",
        "HUNTDESK_FAKE_LEAD_SECONDS": "1.5",
        "ANTHROPIC_API_KEY": "",
        # Keys saved in Settings go to an in-memory store, never the real Keychain.
        "PYTHON_KEYRING_BACKEND": "tests.memory_keyring.MemoryKeyring",
        "ANTHROPIC_PROFILE": "test-profile-that-does-not-exist",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "huntdesk", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                if httpx.get(f"{base}/news", timeout=0.5).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            raise RuntimeError("Hunt Desk didn't start")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        # Shown by pytest only when the test fails: the app's own log (timings, no content).
        log = tmp_path / "data" / "huntdesk.log"
        if log.exists():
            print("---- huntdesk.log ----\n" + log.read_text())


@pytest.fixture(autouse=True)
def browser_trail(page: Page) -> Iterator[None]:
    """Record what the page itself did (requests, responses, console, errors). pytest shows the
    printout only when a test fails, which helps with rare timing failures."""
    start = time.monotonic()
    trail: list[str] = []

    def note(text: str) -> None:
        trail.append(f"{time.monotonic() - start:6.2f}s {text}")

    page.on("request", lambda r: note(f"-> {r.method} {r.url}"))

    def response(r: Response) -> None:
        # The server's Date header and Chrome's timing tell a fresh response from a cached one.
        timing = r.request.timing
        note(
            f"<- {r.status} {r.url} date={r.headers.get('date', '-')} "
            f"sent={timing['requestStart']:.0f} got={timing['responseStart']:.0f}"
        )

    page.on("response", response)
    page.on("requestfailed", lambda r: note(f"!! {r.method} {r.url} {r.failure}"))
    page.on("console", lambda m: note(f"console {m.type}: {m.text}"))
    page.on("pageerror", lambda e: note(f"page error: {e}"))
    page.on(
        "framenavigated", lambda f: note(f"navigated: {f.url}") if f == page.main_frame else None
    )
    yield
    print("---- browser trail ----\n" + "\n".join(trail[-200:]))


@pytest.fixture
def opml_path() -> Path:
    return FIXTURES / "subscriptions.opml"
