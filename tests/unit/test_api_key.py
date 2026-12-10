from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import anthropic
import httpx2
import keyring
import pytest
from fastapi.testclient import TestClient

from huntdesk.ai import client as ai_client
from huntdesk.ai import keystore
from huntdesk.ai.client import ClaudeAI, check_credentials
from huntdesk.app import create_app
from huntdesk.config import Config
from tests.conftest import FIXTURES, SAME_ORIGIN
from tests.memory_keyring import MemoryKeyring

GOOD = "sk-ant-api03-made-up-test-key-1a2b"


def _config(tmp_path: Path, fake_ai: bool = True) -> Config:
    return Config(
        data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False, fake_ai=fake_ai
    )


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(_config(tmp_path)), headers=SAME_ORIGIN) as c:
        yield c


@pytest.fixture
def no_sign_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No ANTHROPIC_API_KEY and no `ant auth login` profile, as on a fresh computer."""
    monkeypatch.setenv("ANTHROPIC_PROFILE", "no-such-profile-for-tests")
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-config"))


def _save(client: TestClient, key: str):
    return client.post("/settings/key", data={"api_key": key})


@pytest.mark.parametrize(
    ("pasted", "ok"),
    [
        (f"  {GOOD}\n", True),
        ("hello", False),
        ("sk-ant-has a space", False),
        ("sk-ant-" + "x" * 400, False),
        ("", False),
    ],
)
def test_only_text_shaped_like_a_key_is_accepted(pasted: str, ok: bool) -> None:
    if ok:
        assert keystore.clean_key(pasted) == GOOD
    else:
        with pytest.raises(ValueError, match="sk-ant-"):
            keystore.clean_key(pasted)


def test_settings_say_when_there_is_no_key(client: TestClient) -> None:
    page = client.get("/settings").text
    assert "Claude API key" in page
    assert "No key yet, so scoring and lead writing are off." in page
    assert "Remove saved key" not in page


def test_a_checked_key_is_saved_only_in_the_password_store(
    client: TestClient, memory_keyring: MemoryKeyring, tmp_path: Path
) -> None:
    response = _save(client, GOOD)
    assert "Saved. Hunt Desk now uses your key ending in 1a2b." in response.text
    assert memory_keyring.items == {(keystore.SERVICE, keystore.ACCOUNT): GOOD}

    page = client.get("/settings").text
    assert "Using the key you saved here, ending in <strong>1a2b</strong>." in page
    assert GOOD not in page
    assert "Remove saved key" in page
    # Not in the database, the log, or anything else in the data folder.
    conn = client.app.state.services.conn
    assert not [line for line in conn.iterdump() if "made-up-test-key" in line]
    client.post("/settings/backup")
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert b"made-up-test-key" not in path.read_bytes(), path


def test_a_key_anthropic_refuses_is_not_saved(
    client: TestClient, memory_keyring: MemoryKeyring
) -> None:
    response = _save(client, "sk-ant-api03-bad-key-9z9z")
    assert response.status_code == 400
    assert "Anthropic didn&#39;t accept that key." in response.text
    assert 'aria-invalid="true"' in response.text
    assert memory_keyring.items == {}


def test_text_that_isnt_a_key_is_explained(client: TestClient) -> None:
    response = _save(client, "my password")
    assert response.status_code == 400
    assert "Keys start with sk-ant-." in response.text


def test_the_key_cant_change_while_claude_is_working(
    client: TestClient, memory_keyring: MemoryKeyring
) -> None:
    client.app.state.services.leads.progress[1] = "Writing…"
    response = _save(client, GOOD)
    assert response.status_code == 409
    assert "Claude is busy right now." in response.text
    assert memory_keyring.items == {}


def test_testing_and_removing_the_saved_key(
    client: TestClient, memory_keyring: MemoryKeyring
) -> None:
    nothing = client.post("/settings/key/test")
    assert "There\u2019s no key to test yet." in nothing.text

    _save(client, GOOD)
    assert "It works: Anthropic accepted the key." in client.post("/settings/key/test").text

    removed = client.post("/settings/key/remove")
    assert "Removed the saved key. Scoring and lead writing are off until you add a key." in (
        removed.text
    )
    assert memory_keyring.items == {}
    assert "No key yet" in client.get("/settings").text


def test_a_saved_key_is_used_from_the_next_start(tmp_path: Path, no_sign_in: None) -> None:
    keyring.set_password(keystore.SERVICE, keystore.ACCOUNT, GOOD)
    with TestClient(create_app(_config(tmp_path, fake_ai=False)), headers=SAME_ORIGIN) as c:
        services = c.app.state.services
        assert services.credential.source == "saved"
        assert services.credential.ending == "1a2b"
        assert isinstance(services.ai, ClaudeAI)
        assert services.ai._client.api_key == GOOD
        assert services.ai_problem == ""


def test_a_saved_key_wins_over_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-the-shell")
    with TestClient(create_app(_config(tmp_path, fake_ai=False)), headers=SAME_ORIGIN) as c:
        assert c.app.state.services.credential.source == "env"
        assert "Using the key in <code>ANTHROPIC_API_KEY</code>" in c.get("/settings").text
    keyring.set_password(keystore.SERVICE, keystore.ACCOUNT, GOOD)
    with TestClient(create_app(_config(tmp_path, fake_ai=False)), headers=SAME_ORIGIN) as c:
        assert c.app.state.services.ai._client.api_key == GOOD


def test_saving_a_key_switches_claude_on_without_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_sign_in: None
) -> None:
    async def accepted(key: str | None) -> str:
        return ""

    monkeypatch.setattr("huntdesk.app.check_credentials", accepted)
    with TestClient(create_app(_config(tmp_path, fake_ai=False)), headers=SAME_ORIGIN) as c:
        services = c.app.state.services
        assert services.ai is None
        assert "set up yet, so scoring" in c.get("/news").text

        _save(c, GOOD)
        assert isinstance(services.ai, ClaudeAI)
        assert services.triage.available and services.leads.available
        assert "set up yet, so scoring" not in c.get("/news").text

        c.post("/settings/key/remove")
        assert services.ai is None
        assert not services.triage.available


def test_a_password_store_that_fails_is_explained(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*_args: object) -> None:
        raise keyring.errors.KeyringLocked("locked")

    monkeypatch.setattr(keyring, "set_password", locked)
    response = _save(client, GOOD)
    assert "couldn\u2019t save the key in this computer\u2019s password store" in response.text
    assert "made-up-test-key" not in response.text


def _anthropic_answering(status: int, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.url.path)
        if status == 0:
            raise httpx2.ConnectError("offline", request=request)
        body = {"data": [], "has_more": False, "first_id": None, "last_id": None}
        if status != 200:
            body = {"type": "error", "error": {"type": "authentication_error", "message": "no"}}
        return httpx2.Response(status, json=body)

    def make(api_key: str | None, **options: object) -> anthropic.AsyncAnthropic:
        return anthropic.AsyncAnthropic(
            api_key=api_key,
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(reply)),
        )

    monkeypatch.setattr(ai_client, "_anthropic", make)
    return seen


@pytest.mark.parametrize(
    ("status", "says"),
    [
        (200, ""),
        (401, "Anthropic didn't accept that key."),
        (403, "won't let it be used here"),
        (0, "couldn't reach Anthropic"),
        (529, "error 529"),
    ],
)
def test_checking_a_key_asks_anthropic_for_its_model_list(
    status: int, says: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _anthropic_answering(status, monkeypatch)
    problem = asyncio.run(check_credentials(GOOD))
    assert seen == ["/v1/models"]
    assert (says in problem) if says else problem == ""
