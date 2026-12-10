from __future__ import annotations

import html
import json
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from huntdesk import ioc_edits
from huntdesk.app import create_app
from huntdesk.config import Config
from huntdesk.iocs import IOCRow
from tests.conftest import FIXTURES, SAME_ORIGIN
from tests.unit.test_leads import _lead_from_news, _wait_idle


def _row(kind: str, value: str, **extra: Any) -> dict[str, Any]:
    row = IOCRow(kind, value, value.replace(".", "[.]"), True, "", **extra)
    return asdict(row)


def _body() -> dict[str, Any]:
    return {"iocs": [_row("domain", "evil.net"), _row("ipv4", "45.83.12.7")]}


def test_add_works_out_the_type_and_refuses_duplicates() -> None:
    body = _body()
    row = ioc_edits.add(body, "auto", " hxxps://bad[.]example/x ", "stage 2", "see bad.example")
    assert (row.type, row.value, row.defanged) == (
        "url",
        "https://bad.example/x",
        "hxxps[:]//bad[.]example/x",
    )
    assert row.by_hunter == "added"
    assert not row.in_article  # the URL itself isn't in the text
    with pytest.raises(ioc_edits.IOCProblem, match="already in the list"):
        ioc_edits.add(body, "auto", "EVIL[.]NET", "", "")
    with pytest.raises(ioc_edits.IOCProblem, match="already in the list"):
        ioc_edits.add(body, "other", "evil.net", "", "")  # same value, other type
    with pytest.raises(ioc_edits.IOCProblem, match="Type the indicator"):
        ioc_edits.add(body, "auto", "   ", "", "")
    with pytest.raises(ioc_edits.IOCProblem, match="Choose a type"):
        ioc_edits.add(body, "nonsense", "x", "", "")
    with pytest.raises(ioc_edits.IOCProblem, match="longer than"):
        ioc_edits.add(body, "other", "x" * 501, "", "")
    assert len(body["iocs"]) == 3


def test_add_notes_when_the_value_is_in_the_sources() -> None:
    body = _body()
    row = ioc_edits.add(body, "file_name", "stage2.bin", "", "It drops STAGE2.BIN in /tmp.")
    assert row.in_article


def test_edit_changes_a_row_and_remembers_the_old_value() -> None:
    body = _body()
    row = ioc_edits.edit(body, 0, "evil.net", "domain", "evil[.]org", "the real C2")
    assert (row.value, row.context, row.by_hunter, row.in_article) == (
        "evil.org",
        "the real C2",
        "edited",
        False,
    )
    assert body["ioc_removed"] == ["evil.net"]
    # Only the context changed: still found in the article.
    again = ioc_edits.edit(body, 1, "45.83.12.7", "ipv4", "45.83.12.7", "scanner")
    assert again.in_article and again.by_hunter == "edited"
    # Saving without changes doesn't mark a row as edited.
    body2 = _body()
    same = ioc_edits.edit(body2, 0, "evil.net", "domain", "evil.net", "")
    assert same.by_hunter == ""


def test_edit_refuses_stale_rows_and_duplicates() -> None:
    body = _body()
    with pytest.raises(ioc_edits.IOCProblem, match="list changed"):
        ioc_edits.edit(body, 0, "something-else.net", "domain", "x.net", "")
    with pytest.raises(ioc_edits.IOCProblem, match="list changed"):
        ioc_edits.edit(body, 7, "evil.net", "domain", "x.net", "")
    with pytest.raises(ioc_edits.IOCProblem, match="already in the list"):
        ioc_edits.edit(body, 0, "evil.net", "ipv4", "45.83.12.7", "")


def test_delete_is_all_or_nothing_and_remembered() -> None:
    body = _body()
    with pytest.raises(ioc_edits.IOCProblem):
        ioc_edits.delete(body, [(0, "evil.net"), (1, "changed")])
    assert len(body["iocs"]) == 2
    gone = ioc_edits.delete(body, [(0, "evil.net")])
    assert [g.value for g in gone] == ["evil.net"]
    assert [r["value"] for r in body["iocs"]] == ["45.83.12.7"]
    assert body["ioc_removed"] == ["evil.net"]
    # Adding it back by hand forgets that it was deleted.
    ioc_edits.add(body, "domain", "evil.net", "", "")
    assert body["ioc_removed"] == []


def test_merge_new_skips_deleted_and_confirms_suggestions() -> None:
    body = {
        "iocs": [{**_row("domain", "guess.net"), "in_article": False}],
        "ioc_removed": ["gone.net"],
    }
    new = [
        IOCRow("domain", "gone.net", "gone[.]net", True, ""),
        IOCRow("domain", "guess.net", "guess[.]net", True, ""),
        IOCRow("ipv4", "8.8.4.4", "8[.]8[.]4[.]4", True, ""),
    ]
    assert ioc_edits.merge_new(body, new) == 1
    assert [(r["value"], r["in_article"]) for r in body["iocs"]] == [
        ("guess.net", True),
        ("8.8.4.4", True),
    ]


# ---- Pages -----------------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = Config(
        data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False, fake_ai=True
    )
    with TestClient(create_app(config), headers=SAME_ORIGIN) as c:
        yield c


def _iocs(client: TestClient, lead_id: int) -> list[dict[str, Any]]:
    row = client.app.state.services.conn.execute(
        "SELECT body FROM leads WHERE id = ?", (lead_id,)
    ).fetchone()
    return json.loads(row["body"])["iocs"]  # type: ignore[no-any-return]


def test_carry_over_keeps_the_hunters_work_in_a_rewritten_lead() -> None:
    old = {
        "iocs": [
            {**_row("domain", "evil.net", by_hunter="edited"), "context": "Our proxy saw it"},
            _row("ipv4", "45.83.12.7"),
            _row("domain", "mine.example.org", by_hunter="added"),
        ],
        "ioc_removed": ["gone.example.com"],
    }
    new = {
        "iocs": [
            _row("domain", "gone.example.com"),
            _row("domain", "evil.net"),
            _row("sha256", "a" * 64),
        ]
    }
    assert ioc_edits.carry_over(old, new) == 2
    assert [(r.value, r.by_hunter, r.context) for r in ioc_edits.rows(new)] == [
        ("evil.net", "edited", "Our proxy saw it"),  # the hunter's copy wins, in Claude's place
        ("a" * 64, "", ""),
        ("mine.example.org", "added", ""),
    ]
    assert new["ioc_removed"] == ["gone.example.com"]  # 45.83.12.7 wasn't found again: gone


def test_add_edit_and_delete_on_the_lead_page(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    page = client.get(f"/leads/{lead_id}?tab=iocs").text
    assert "Add an indicator" in page
    assert '<option value="auto">Work it out for me</option>' in page
    before = len(_iocs(client, lead_id))

    added = html.unescape(
        client.post(
            f"/leads/{lead_id}/iocs/add",
            data={"kind": "auto", "value": "c2-backup[.]example", "context": "backup C2"},
        ).text
    )
    assert "Added c2-backup[.]example (Domain)." in added
    assert "Added by you" in added
    rows = _iocs(client, lead_id)
    assert len(rows) == before + 1 and rows[-1]["by_hunter"] == "added"
    dup = client.post(f"/leads/{lead_id}/iocs/add", data={"value": "c2-backup.example"})
    assert "is already in the list" in html.unescape(dup.text)

    index = len(rows) - 1
    form = client.get(f"/leads/{lead_id}?tab=iocs&edit={index}").text
    assert "Edit indicator" in form
    assert f'action="/leads/{lead_id}/iocs/{index}/edit"' in form
    edited = client.post(
        f"/leads/{lead_id}/iocs/{index}/edit",
        data={"was": "c2-backup.example", "kind": "domain", "value": "c2-main.example"},
    )
    assert "Saved c2-main[.]example." in html.unescape(edited.text)
    stale = client.post(
        f"/leads/{lead_id}/iocs/{index}/edit",
        data={"was": "c2-backup.example", "kind": "domain", "value": "x.example"},
        follow_redirects=False,
    )
    assert f"edit={index}" in stale.headers["location"]

    picks = [f"0:{rows[0]['value']}", f"{index}:c2-main.example"]
    confirm = html.unescape(
        client.post(f"/leads/{lead_id}/iocs/delete", data={"picks": picks}).text
    )
    assert "Delete 2 indicators?" in confirm
    assert "won\u2019t bring them back" in confirm
    assert len(_iocs(client, lead_id)) == before + 1  # nothing gone yet
    done = client.post(f"/leads/{lead_id}/iocs/delete", data={"picks": picks, "confirmed": "true"})
    assert "Deleted 2 indicators." in html.unescape(done.text)
    assert len(_iocs(client, lead_id)) == before - 1

    none = client.post(f"/leads/{lead_id}/iocs/delete", data={})
    assert "Select at least one indicator." in html.unescape(none.text)


def test_indicators_are_locked_while_claude_works_on_the_lead(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    services = client.app.state.services
    services.leads._ai.lead_delay = 0.5
    client.post(f"/leads/{lead_id}/extend", data={"kind": "more_sigma"}, follow_redirects=False)
    page = client.get(f"/leads/{lead_id}?tab=iocs").text
    assert "You can change indicators once Claude has finished." in page
    blocked = client.post(f"/leads/{lead_id}/iocs/add", data={"value": "late.example"})
    assert "Claude is working on this lead" in html.unescape(blocked.text)
    _wait_idle(client, lead_id)
    assert not any(r["value"] == "late.example" for r in _iocs(client, lead_id))
