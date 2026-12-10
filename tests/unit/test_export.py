from __future__ import annotations

import html
import io
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import py7zr
import pytest
from fastapi.testclient import TestClient

from huntdesk import export
from huntdesk.app import create_app
from huntdesk.config import Config
from huntdesk.iocs import IOCRow, to_csv
from tests.conftest import FIXTURES, SAME_ORIGIN
from tests.unit.test_leads import _add_detections, _lead_from_news, _wait_for_lead
from tests.unit.test_new_lead import PASTED


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = Config(
        data_dir=tmp_path, fixture_dir=FIXTURES / "web", run_scheduler=False, fake_ai=True
    )
    with TestClient(create_app(config), headers=SAME_ORIGIN) as c:
        yield c


def _open(data: bytes, password: str | None = None) -> dict[str, str]:
    """Every file in a .7z, by path, read with py7zr into a throwaway folder."""
    import tempfile

    with (
        tempfile.TemporaryDirectory() as tmp,
        py7zr.SevenZipFile(io.BytesIO(data), "r", password=password) as archive,
    ):
        archive.extractall(path=tmp)
        root = Path(tmp)
        return {
            str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()
        }


def _sample(
    lead_id: int = 1, title: str = "Hunt: AMOS | stealer", **body: object
) -> export.LeadExport:
    draft = {
        "title": title,
        "summary": "A stealer\nthat uses osascript.",
        "hypothesis": "If AMOS is here, we'd see osascript reading stdin.",
        "platforms": ["macOS"],
        "names": ["AMOS"],
        "techniques": [{"id": "T1059.002", "name": "AppleScript", "how": "Runs JXA."}],
        "telemetry": ["Cortex XDR process events (macOS)"],
        "hunt_steps": [{"title": "Sweep", "detail": "Look for osascript -l JavaScript."}],
        "pivots": ["Pivot on the parent process."],
        "tools": [{"name": "osquery", "use": "Check LaunchAgents."}],
        "iocs": [],
        "sigma_rules": [{"title": "Stdin JXA", "purpose": "Fires.", "yaml": "title: Stdin JXA\n"}],
        "xql_queries": [
            {"title": "Sweep", "purpose": "Baseline.", "query": "dataset = xdr_data"},
            {"title": "Odd", "purpose": "Odd.", "query": "dataset = xdr_data | filter x = 1"},
        ],
        "false_positives": ["MDM scripts"],
        "confidence": "medium",
        "confidence_why": "One vendor report.",
    }
    full_body: dict[str, object] = {
        "draft": draft,
        "iocs": [
            {
                "type": "ipv4",
                "value": "45.83.12.7",
                "defanged": "45[.]83[.]12[.]7",
                "in_article": True,
                "context": "C2 | stage 2",
            },
            {
                "type": "domain",
                "value": "suggested-c2.test",
                "defanged": "suggested-c2[.]test",
                "in_article": False,
                "context": "",
            },
        ],
        "sigma": [{"ok": True, "problems": [], "fixed": False}],
        "xql": [
            {"problems": [], "unknown_fields": []},
            {"problems": [], "unknown_fields": ["x"]},
        ],
        "text_source": "page",
        **body,
    }
    return export.LeadExport(
        id=lead_id,
        title=title,
        status="hunting",
        source_url="https://feeds.example.com/posts/macos-stealer",
        source_title="New [macOS] stealer",
        created=date(2026, 12, 8),
        model_name="Claude Opus 5.5",
        body=full_body,
        feed="Example Research",
    )


def test_package_has_every_file() -> None:
    lead = _sample()
    files = _open(export.build_package([lead]))
    folder = "hunt-amos-stealer"
    assert sorted(files) == [
        f"{folder}/README.md",
        f"{folder}/hunt-process.md",
        f"{folder}/iocs.csv",
        f"{folder}/iocs.md",
        f"{folder}/sigma/01-stdin-jxa.yml",
        f"{folder}/sources.md",
        f"{folder}/xql/01-sweep.xql",
        f"{folder}/xql/02-odd.xql",
    ]
    readme = files[f"{folder}/README.md"]
    assert readme.startswith("# Hunt: AMOS | stealer\n\nA stealer that uses osascript.\n")
    assert "- Status: Hunting" in readme
    assert "- Confidence: Medium. One vendor report." in readme
    assert "Drafted by Claude Opus 5.5 with Hunt Desk on Dec 8, 2026." in readme
    assert "- T1059.002 AppleScript: Runs JXA." in readme
    assert "2 indicators, 1 of them suggested by Claude" in readme
    assert "- `sigma/01-stdin-jxa.yml`: Stdin JXA (passes pySigma checks)" in readme
    assert "- `xql/02-odd.xql`: Odd (check these fields exist: x)" in readme
    assert "run each one in Cortex before trusting a result" in readme
    assert "## Review before you run anything" in readme
    assert "XQL queries for Palo Alto Networks Cortex XDR" in readme
    assert "pySigma checks that each rule is well formed" in readme
    assert "[New \\[macOS\\] stealer](<https://feeds.example.com/posts/macos-stealer>)" in readme

    assert files[f"{folder}/sigma/01-stdin-jxa.yml"] == "title: Stdin JXA\n"
    assert files[f"{folder}/xql/01-sweep.xql"] == "dataset = xdr_data\n"
    rows = [IOCRow(**i) for i in lead.body["iocs"]]  # type: ignore[attr-defined]
    assert files[f"{folder}/iocs.csv"] == to_csv(rows)

    iocs = files[f"{folder}/iocs.md"]
    assert "| IP | `45[.]83[.]12[.]7` | Article | C2 \\| stage 2 |" in iocs
    assert "| Domain | `suggested-c2[.]test` | Claude |" in iocs
    assert "[VirusTotal](<https://www.virustotal.com/" in iocs

    process = files[f"{folder}/hunt-process.md"]
    assert "### 1. Sweep\n\nLook for osascript -l JavaScript." in process
    assert "- **osquery**: Check LaunchAgents." in process

    sources = files[f"{folder}/sources.md"]
    assert "- From the feed “Example Research”." in sources
    assert "- Written from the full page." in sources


def test_password_encrypts_files_and_their_names() -> None:
    data = export.build_package([_sample()], password="correct horse")
    with pytest.raises(py7zr.exceptions.PasswordRequired):
        py7zr.SevenZipFile(io.BytesIO(data), "r").getnames()
    with pytest.raises(Exception):  # py7zr raises different errors for a bad key
        _open(data, password="wrong password")
    assert b"hunt-amos-stealer" not in data
    assert "hunt-amos-stealer/README.md" in _open(data, password="correct horse")


def test_no_password_means_no_encryption() -> None:
    data = export.build_package([_sample()])
    archive = py7zr.SevenZipFile(io.BytesIO(data), "r")
    assert not archive.needs_password()
    archive.close()


def test_several_leads_get_a_folder_each() -> None:
    leads = [_sample(1), _sample(2), _sample(3, title="Hunt: Something else")]
    files = _open(export.build_package(leads))
    folders = sorted({name.split("/")[0] for name in files})
    assert folders == ["hunt-amos-stealer", "hunt-amos-stealer-2", "hunt-something-else"]
    assert export.archive_name(leads, date(2026, 12, 8)) == "hunt-leads-2026-12-08.7z"
    assert export.archive_name(leads[:1], date(2026, 12, 8)) == "hunt-amos-stealer-2026-12-08.7z"


def test_pasted_text_goes_into_sources_without_breaking_out() -> None:
    pasted = "Report text.\n```\nnot the end of the block\n```\nMore."
    lead = _sample(text_source="pasted", source_text=pasted)
    sources = export.lead_files(lead)["sources.md"]
    assert "Written from text you pasted (below)." in sources
    assert "````text\n" + pasted + "\n````" in sources


def test_summary_only_leads_say_so() -> None:
    lead = _sample(text_source="summary", text_note="The site blocked the request.")
    sources = export.lead_files(lead)["sources.md"]
    assert "short summary only, because the page couldn't be read (the site blocked" in sources


def test_failed_sigma_checks_are_listed() -> None:
    lead = _sample(sigma=[{"ok": False, "problems": ["No logsource."], "fixed": True}])
    readme = export.lead_files(lead)["README.md"]
    assert "(pySigma found problems: No logsource.)" in readme


def test_empty_lead_still_exports() -> None:
    lead = export.LeadExport(
        id=9,
        title="",
        status="new",
        source_url="",
        source_title="Notes",
        created=date(2026, 12, 8),
        model_name="Claude Opus 5.5",
    )
    files = export.lead_files(lead)
    assert "No indicators were found" in files["iocs.md"]
    assert "- None." in files["README.md"]
    assert "Text you pasted: “Notes”" in files["sources.md"]
    assert export.folder_names([lead]) == ["lead-9"]


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("Hunt: Café crème loader", "hunt-cafe-creme-loader"),
        ("../../etc/passwd", "etc-passwd"),
        ("只有中文", "lead-1"),
        ("x" * 100, "x" * 60),
        (
            "TCC db tampering via sqlite3, staging copies, or tccd restart on macOS",
            "tcc-db-tampering-via-sqlite3-staging-copies-or-tccd-restart",
        ),
        (
            "Browser Safe Storage keychain entry added or deleted via security",
            "browser-safe-storage-keychain-entry-added-or-deleted-via",
        ),
    ],
)
def test_slugify(title: str, slug: str) -> None:
    assert export.slugify(title, "lead-1") == slug


# ---- Routes ----------------------------------------------------------------------------------


def test_export_page_and_download(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    _add_detections(client, lead_id)
    lead_page = client.get(f"/leads/{lead_id}").text
    assert f'href="/leads/{lead_id}/export"' in lead_page

    page = html.unescape(client.get(f"/leads/{lead_id}/export").text)
    assert "A hunt package is one .7z file" in page
    assert "Leave it blank for no password." in page
    assert "Articles appear as titles and links, never their text" in page

    response = client.post(
        "/leads/export", data={"ids": [str(lead_id)], "back": f"/leads/{lead_id}"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-7z-compressed"
    assert response.headers["cache-control"] == "no-store"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="hunt-new-macos-stealer-abuses-osascript')
    assert disposition.endswith('.7z"')
    files = _open(response.content)
    readme = next(text for name, text in files.items() if name.endswith("/README.md"))
    assert readme.startswith("# Hunt: New macOS stealer abuses osascript")
    assert "- From the feed “Example Threat Research”." in next(
        text for name, text in files.items() if name.endswith("/sources.md")
    )
    assert any(name.endswith(".xql") for name in files)


def test_export_with_a_password(client: TestClient) -> None:
    lead_id = _lead_from_news(client)
    response = client.post(
        "/leads/export",
        data={"ids": [str(lead_id)], "password": "long enough", "confirm": "long enough"},
    )
    assert response.status_code == 200
    with pytest.raises(py7zr.exceptions.PasswordRequired):
        py7zr.SevenZipFile(io.BytesIO(response.content), "r").getnames()
    assert _open(response.content, password="long enough")


@pytest.mark.parametrize(
    ("password", "confirm", "message"),
    [
        ("long enough", "long enoug", "The two passwords don't match."),
        ("short", "short", "at least 8 characters"),
        ("x" * 129, "x" * 129, "at most 128 characters"),
    ],
)
def test_password_problems(client: TestClient, password: str, confirm: str, message: str) -> None:
    lead_id = _lead_from_news(client)
    response = client.post(
        "/leads/export", data={"ids": [str(lead_id)], "password": password, "confirm": confirm}
    )
    assert response.status_code == 400
    assert message in html.unescape(response.text)
    assert "Download package" in response.text


def test_unfinished_leads_are_left_out(client: TestClient) -> None:
    ready = _lead_from_news(client)
    conn = client.app.state.services.conn
    conn.execute(
        "INSERT INTO leads (source_url, source_title, title, state, created_at, updated_at) "
        "VALUES ('', 'x', 'Broken one', 'failed', '2026-12-08T10:00:00Z', '2026-12-08T10:00:00Z')"
    )
    failed = conn.execute("SELECT id FROM leads WHERE title = 'Broken one'").fetchone()[0]

    page = html.unescape(client.get(f"/leads/{failed}/export").text)
    assert "Nothing to export yet" in page
    assert "Download package" not in page
    assert f'href="/leads/{failed}/export"' not in client.get(f"/leads/{failed}").text
    refused = client.post("/leads/export", data={"ids": [str(failed)]})
    assert refused.status_code == 400

    bulk = html.unescape(
        client.post("/leads/bulk", data={"ids": [str(ready), str(failed)], "action": "export"}).text
    )
    assert "1 of the selected leads isn\u2019t finished, so it\u2019s left out." in bulk
    response = client.post("/leads/export", data={"ids": [str(ready), str(failed)]})
    folders = {name.split("/")[0] for name in _open(response.content)}
    assert len(folders) == 1


def test_bulk_export_of_several_leads(client: TestClient) -> None:
    first = _lead_from_news(client)
    second = _lead_from_text(client)
    page = html.unescape(
        client.post("/leads/bulk", data={"ids": [str(first), str(second)], "action": "export"}).text
    )
    assert "Export 2 leads" in page
    assert "One folder per lead" in page
    response = client.post("/leads/export", data={"ids": [str(first), str(second)]})
    assert response.headers["content-disposition"].startswith('attachment; filename="hunt-leads-')
    files = _open(response.content)
    assert len({name.split("/")[0] for name in files}) == 2
    pasted = next(
        text for name, text in files.items() if name.endswith("sources.md") and "pasted" in text
    )
    assert PASTED in pasted


def test_missing_lead_and_empty_selection(client: TestClient) -> None:
    assert client.get("/leads/999/export").status_code == 404
    assert client.post("/leads/export", data={}).status_code == 400


def _lead_from_text(client: TestClient) -> int:
    response = client.post(
        "/leads/new", data={"text": PASTED, "title": "Vendor report"}, follow_redirects=False
    )
    lead_id = int(response.headers["location"].split("?")[0].rsplit("/", 1)[1])
    _wait_for_lead(client, lead_id)
    return lead_id


def test_package_carries_links_but_not_article_text(client: TestClient) -> None:
    """What the Export page promises: a lead from a feed article ships its link, not its text.

    Hunt Desk doesn't keep a page's text today, so this guards against a later change that does.
    """
    lead_id = _lead_from_news(client)
    _add_detections(client, lead_id)
    response = client.post("/leads/export", data={"ids": [str(lead_id)]})
    files = _open(response.content)
    everything = "\n".join(files.values())
    assert "https://feeds.example.com/posts/macos-stealer" in everything
    for sentence in (
        "We found a new infostealer targeting macOS",
        "prompts the user for their password with a",
        "Stolen data is zipped and sent to the command-and-control server",
    ):
        assert sentence not in everything


def test_export_log_line_has_no_titles_or_passwords(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    lead_id = _lead_from_news(client)
    caplog.clear()
    client.post(
        "/leads/export",
        data={"ids": [str(lead_id)], "password": "hunter2hunter2", "confirm": "hunter2hunter2"},
    )
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "Exported 1 lead(s)" in logged
    assert "hunter2" not in logged
    assert "macOS" not in logged
