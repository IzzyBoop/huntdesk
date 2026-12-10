from __future__ import annotations

import html
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from huntdesk.ai.client import ExtendRequest, ExtendResponse
from huntdesk.ai.leadgen import MAX_SIGMA_RULES, existing_detections, lead_context, pairs
from huntdesk.ai.pricing import Usage
from huntdesk.app import create_app
from huntdesk.config import Config
from huntdesk.settings import Settings, save_settings
from tests.conftest import FIXTURES, SAME_ORIGIN
from tests.unit.test_leads import _add_detections, _lead_from_news


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = Config(
        data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False, fake_ai=True
    )
    with TestClient(create_app(config), headers=SAME_ORIGIN) as c:
        yield c


def _body(client: TestClient, lead_id: int) -> dict:  # type: ignore[type-arg]
    row = client.app.state.services.conn.execute(
        "SELECT body FROM leads WHERE id = ?", (lead_id,)
    ).fetchone()
    return json.loads(row["body"])  # type: ignore[no-any-return]


def _cost(client: TestClient, lead_id: int) -> float:
    row = client.app.state.services.conn.execute(
        "SELECT cost_usd FROM leads WHERE id = ?", (lead_id,)
    ).fetchone()
    return float(row[0])


def _wait_idle(client: TestClient, lead_id: int) -> None:
    for _ in range(200):
        if not client.get(f"/leads/{lead_id}/progress").json()["busy"]:
            return
        client.portal.call(lambda: __import__("anyio").sleep(0.05))
    raise AssertionError("Claude never finished the add-on")


def _extend(client: TestClient, lead_id: int, kind: str, index: int = -1) -> str:
    response = client.post(
        f"/leads/{lead_id}/extend", data={"kind": kind, "index": str(index)}, follow_redirects=False
    )
    assert response.status_code == 303
    _wait_idle(client, lead_id)
    return str(response.headers["location"])


def _lead_with_detections(client: TestClient) -> int:
    """A lead with the 2 Sigma rules and 2 XQL queries the fake writes when asked."""
    lead_id = _lead_from_news(client)
    _add_detections(client, lead_id)
    return lead_id


def test_sigma_rule_to_matching_xql(client: TestClient) -> None:
    lead_id = _lead_with_detections(client)
    before = _body(client, lead_id)
    cost_before = _cost(client, lead_id)
    location = _extend(client, lead_id, "sigma_to_xql", 0)
    assert location == f"/leads/{lead_id}?tab=xql"

    body = _body(client, lead_id)
    queries = body["draft"]["xql_queries"]
    assert len(queries) == len(before["draft"]["xql_queries"]) + 1
    assert queries[-1]["based_on"] == {"kind": "sigma", "index": 0}
    assert len(body["xql"]) == len(queries)  # every query has its check result
    assert _cost(client, lead_id) > cost_before

    ai = client.app.state.services.leads._ai
    request = ai.extend_calls[-1]
    assert request.kind == "sigma_to_xql"
    assert request.item == before["draft"]["sigma_rules"][0]["yaml"]
    assert request.article == ""  # translating doesn't need the article

    new = len(queries)
    xql_tab = html.unescape(client.get(f"/leads/{lead_id}?tab=xql").text)
    assert "Written from Sigma rule:" in xql_tab
    assert f'href="/leads/{lead_id}?tab=sigma#sigma-1"' in xql_tab
    sigma_tab = html.unescape(client.get(f"/leads/{lead_id}?tab=sigma").text)
    assert f'href="/leads/{lead_id}?tab=xql#xql-{new}"' in sigma_tab
    # Rule 1 already has its match, so only rule 2 still offers the button.
    assert sigma_tab.count("Write matching XQL<span") == 1

    status = client.get("/status").json()
    assert status["message"] == f"Added a matching XQL query to “{_title(client, lead_id)}”."


def _title(client: TestClient, lead_id: int) -> str:
    row = client.app.state.services.conn.execute(
        "SELECT title FROM leads WHERE id = ?", (lead_id,)
    ).fetchone()
    return str(row[0])


def test_xql_query_to_matching_sigma(client: TestClient) -> None:
    lead_id = _lead_with_detections(client)
    _extend(client, lead_id, "xql_to_sigma", 1)
    body = _body(client, lead_id)
    rules = body["draft"]["sigma_rules"]
    assert rules[-1]["based_on"] == {"kind": "xql", "index": 1}
    assert body["sigma"][-1]["ok"] is True
    assert len(body["sigma"]) == len(rules)
    xql_tab = html.unescape(client.get(f"/leads/{lead_id}?tab=xql").text)
    assert "Matching Sigma rule:" in xql_tab
    assert xql_tab.count("Write matching Sigma rule<span") == 1


def test_sigma_rules_are_written_on_request_checked_and_fixed(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    ai = client.app.state.services.leads._ai
    assert _body(client, lead_id)["draft"]["sigma_rules"] == []
    _extend(client, lead_id, "more_sigma")
    body = _body(client, lead_id)
    rules = body["draft"]["sigma_rules"]
    assert [r["title"] for r in rules] == ["Stdin JXA", "Needs a fix"]
    assert "based_on" not in rules[0]
    assert body["sigma"] == [
        {"ok": True, "problems": [], "fixed": False},
        {"ok": True, "problems": [], "fixed": True},
    ]
    assert len(ai.fix_calls) == 1
    request = ai.extend_calls[-1]
    assert "45.83.12.7" in request.article  # reads the sources
    assert request.existing == "(none yet)"
    assert client.get("/status").json()["message"].startswith("Added 2 Sigma rules")

    _extend(client, lead_id, "more_sigma")
    assert len(_body(client, lead_id)["draft"]["sigma_rules"]) == 4
    assert "Sigma rule 1:" in ai.extend_calls[-1].existing  # sees the rules it shouldn't repeat


def test_xql_queries_are_written_on_request_and_linted(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    location = _extend(client, lead_id, "more_xql")
    assert location == f"/leads/{lead_id}?tab=xql"
    body = _body(client, lead_id)
    assert [q["title"] for q in body["draft"]["xql_queries"]] == ["Sweep", "Odd field"]
    assert body["xql"][0]["unknown_fields"] == []
    assert body["xql"][1]["unknown_fields"] == ["made_up_field"]
    assert body["draft"]["sigma_rules"] == []
    assert "45.83.12.7" in client.app.state.services.leads._ai.extend_calls[-1].article
    assert client.get("/status").json()["message"].startswith("Added 2 XQL queries")
    xql_tab = client.get(f"/leads/{lead_id}?tab=xql").text
    assert "Unvalidated: Hunt Desk can only check" in xql_tab
    assert ">Write more XQL queries</button>" in xql_tab


@pytest.mark.parametrize(
    ("kind", "tab", "key", "message"),
    [
        ("activity_sigma", "sigma", "sigma_rules", "Added a Sigma rule for your activity"),
        ("activity_xql", "xql", "xql_queries", "Added an XQL query for your activity"),
    ],
)
def test_rule_or_query_for_pasted_activity(
    client: TestClient, kind: str, tab: str, key: str, message: str
) -> None:
    lead_id = _lead_from_news(client)
    activity = 'osascript -l JavaScript -e "run()"\nevil-cdn[.]example'
    page = client.get(f"/leads/{lead_id}?tab={tab}").text
    assert "for specific activity</h2>" in page
    assert f'name="kind" value="{kind}"' in page
    response = client.post(
        f"/leads/{lead_id}/extend",
        data={"kind": kind, "activity": f"  {activity}  "},
        follow_redirects=False,
    )
    assert response.headers["location"] == f"/leads/{lead_id}?tab={tab}"
    _wait_idle(client, lead_id)
    request = client.app.state.services.leads._ai.extend_calls[-1]
    assert (request.kind, request.activity, request.article) == (kind, activity, "")
    items = _body(client, lead_id)["draft"][key]
    assert len(items) == 1
    assert items[0]["from_activity"] == activity
    assert client.get("/status").json()["message"].startswith(message)
    shown = html.unescape(client.get(f"/leads/{lead_id}?tab={tab}").text)
    assert "Written for activity you pasted" in shown
    assert 'osascript -l JavaScript -e "run()"' in shown


def test_pasted_activity_must_be_there_and_not_too_long(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    empty = client.post(f"/leads/{lead_id}/extend", data={"kind": "activity_sigma"})
    assert "Paste the activity first" in html.unescape(empty.text)
    long = client.post(
        f"/leads/{lead_id}/extend", data={"kind": "activity_xql", "activity": "x" * 10_001}
    )
    assert "more than 10,000 characters" in html.unescape(long.text)
    assert client.app.state.services.leads._ai.extend_calls == []


def test_declined_extension_changes_nothing_but_the_cost(client: TestClient) -> None:
    lead_id = _lead_with_detections(client)
    client.app.state.services.leads._ai.refuse_extend = True
    before = _body(client, lead_id)
    cost_before = _cost(client, lead_id)
    _extend(client, lead_id, "more_sigma")
    assert _body(client, lead_id) == before
    assert _cost(client, lead_id) > cost_before
    assert "Claude declined to write that" in client.get("/status").json()["message"]


def test_nothing_new_to_add(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    lead_id = _lead_from_news(client)
    ai = client.app.state.services.leads._ai

    async def nothing(request: ExtendRequest) -> ExtendResponse:
        return ExtendResponse(usage=[Usage(model="claude-opus-5-5", input_tokens=10)])

    monkeypatch.setattr(ai, "extend", nothing)
    before = _body(client, lead_id)
    _extend(client, lead_id, "more_sigma")
    assert _body(client, lead_id) == before
    message = client.get("/status").json()["message"]
    assert message == "Claude didn't send back anything to add. Try again."

    monkeypatch.undo()
    _add_detections(client, lead_id)
    monkeypatch.setattr(ai, "extend", nothing)
    _extend(client, lead_id, "more_xql")
    message = client.get("/status").json()["message"]
    assert message.startswith("Claude found nothing in the sources that the queries on")


def test_rule_limit(client: TestClient) -> None:
    lead_id = _lead_with_detections(client)
    conn = client.app.state.services.conn
    body = _body(client, lead_id)
    body["draft"]["sigma_rules"] = body["draft"]["sigma_rules"][:1] * MAX_SIGMA_RULES
    body["sigma"] = body["sigma"][:1] * MAX_SIGMA_RULES
    conn.execute("UPDATE leads SET body = ? WHERE id = ?", (json.dumps(body), lead_id))
    page = client.get(f"/leads/{lead_id}?tab=sigma").text
    assert "the most Sigma rules it can hold" in page
    _extend(client, lead_id, "more_sigma")
    assert len(_body(client, lead_id)["draft"]["sigma_rules"]) == MAX_SIGMA_RULES
    assert "already has 12 Sigma rules" in client.get("/status").json()["message"]


def test_one_job_per_lead_at_a_time(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    services = client.app.state.services
    services.leads._ai.lead_delay = 0.5
    client.post(f"/leads/{lead_id}/extend", data={"kind": "more_sigma"}, follow_redirects=False)
    progress = client.get(f"/leads/{lead_id}/progress").json()
    assert progress == {
        "state": "ready",
        "busy": True,
        "message": "Claude is writing Sigma rules…",
    }
    page = client.get(f"/leads/{lead_id}?tab=sigma").text
    assert "Claude is writing Sigma rules…" in page
    assert "disabled>Write Sigma rules" in page
    second = client.post(f"/leads/{lead_id}/extend", data={"kind": "sigma_to_xql", "index": "0"})
    assert "Claude is already working on this lead" in html.unescape(second.text)
    _wait_idle(client, lead_id)
    assert len(services.leads._ai.extend_calls) == 1
    assert len(_body(client, lead_id)["draft"]["sigma_rules"]) == 2


def test_extend_refuses_bad_requests(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    assert client.post(f"/leads/{lead_id}/extend", data={"kind": "nonsense"}).status_code == 200
    _extend(client, lead_id, "sigma_to_xql", 99)
    assert "That Sigma rule no longer exists." in client.get("/status").json()["message"]
    assert client.post("/leads/999/extend", data={"kind": "more_sigma"}).url.path == "/leads"
    save_settings(client.app.state.services.conn, Settings(daily_cap_usd=0))
    over = client.post(f"/leads/{lead_id}/extend", data={"kind": "more_sigma"})
    assert "spending limit" in over.text


def test_context_helpers() -> None:
    draft = {
        "title": "T",
        "summary": "S",
        "hypothesis": "H",
        "hunt_steps": [{"title": "Step", "detail": "Do it"}],
        "sigma_rules": [
            {"title": "R", "yaml": "title: R", "based_on": {"kind": "xql", "index": 0}}
        ],
        "xql_queries": [{"title": "Q", "query": "dataset = xdr_data"}],
    }
    assert "- Step: Do it" in lead_context(draft)
    assert "Sigma rule 1: R\ntitle: R" in existing_detections(draft)
    assert "XQL query 1: Q" in existing_detections(draft)
    assert pairs(draft) == {("sigma", 0): ("xql", 0), ("xql", 0): ("sigma", 0)}
    assert existing_detections({}) == "(none yet)"


def test_add_ons_log_timings_but_nothing_they_say(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    lead_id = _lead_with_detections(client)
    title = _body(client, lead_id)["draft"]["title"]
    caplog.set_level("INFO", logger="huntdesk.ai.leadgen")
    _extend(client, lead_id, "sigma_to_xql", 0)
    client.app.state.services.leads._ai.refuse_extend = True
    _extend(client, lead_id, "more_sigma")
    lines = [r.getMessage() for r in caplog.records if "sigma" in r.getMessage()]
    assert any(f"Lead {lead_id} sigma_to_xql added in " in line for line in lines)
    assert any(f"Lead {lead_id} more_sigma added nothing in " in line for line in lines)
    assert not any(title in r.getMessage() for r in caplog.records)
