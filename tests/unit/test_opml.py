from __future__ import annotations

import pytest

from huntdesk.feeds.opml import NO_FOLDER, OpmlError, PendingImports, import_opml, parse_opml

ANY_READER = b"""<?xml version="1.0"?>
<opml version="2.0"><head><title>Someone else's reader</title></head><body>
  <outline text="Top level feed" xmlUrl="https://top.example/feed.xml"/>
  <outline text="Security">
    <outline text="Vendor research" xmlUrl="https://vendor.example/rss"/>
    <outline text="Nested">
      <outline text="Deep feed" xmlUrl="https://deep.example/atom.xml"/>
    </outline>
  </outline>
  <outline text="News">
    <outline text="Vendor research again" xmlUrl="https://VENDOR.example:443/rss"/>
    <outline text="Daily news" xmlUrl="https://news.example/feed"/>
    <outline text="Broken" xmlUrl="javascript:alert(1)"/>
  </outline>
  <outline text="Empty"/>
</body></opml>"""


def test_every_folder_is_offered_with_its_feed_count() -> None:
    parsed = parse_opml(ANY_READER)
    assert [(f.name, f.feeds) for f in parsed.folders] == [
        (NO_FOLDER, 1),
        ("Security", 2),  # Nested folders count as part of their top folder.
        ("News", 2),
    ]
    assert parsed.total == 4  # The same feed in two folders counts once.
    assert parsed.unreadable == 1


def test_only_the_picked_folders_are_imported(conn) -> None:
    parsed = parse_opml(ANY_READER)
    result = import_opml(conn, parsed, {"News"}, switch_off_marked=False)
    titles = [r["title"] for r in conn.execute("SELECT title FROM feeds ORDER BY id")]
    assert titles == ["Vendor research again", "Daily news"]
    assert result.added == 2
    # The vendor feed is in News too, so only the deep feed and the top-level one are left out.
    assert result.left_out_by_folder == {NO_FOLDER: 1, "Security": 1}
    assert result.unreadable == 1


def test_feeds_outside_any_folder_can_be_imported(conn) -> None:
    result = import_opml(conn, parse_opml(ANY_READER), {NO_FOLDER}, switch_off_marked=False)
    assert result.added == 1
    row = conn.execute("SELECT title, folder FROM feeds").fetchone()
    assert (row["title"], row["folder"]) == ("Top level feed", NO_FOLDER)


def test_a_feed_in_two_picked_folders_is_added_once(conn) -> None:
    result = import_opml(conn, parse_opml(ANY_READER), {"Security", "News"}, False)
    assert result.added == 3
    assert result.already_there == 0
    assert conn.execute("SELECT COUNT(*) FROM feeds").fetchone()[0] == 3


def test_the_owners_layout_still_imports_just_the_blogs(conn, opml_bytes: bytes) -> None:
    parsed = parse_opml(opml_bytes)
    assert [(f.name, f.feeds) for f in parsed.folders] == [
        ("Blogs", 3),
        ("Rules", 1),
        ("Tools", 2),
    ]
    result = import_opml(conn, parsed, {"Blogs"}, switch_off_marked=True)
    assert result.added == 3
    assert result.left_out_by_folder == {"Rules": 1, "Tools": 2}
    titles = [r["title"] for r in conn.execute("SELECT title FROM feeds ORDER BY id")]
    assert titles == ["Example Threat Research", "Example Atom Blog", "[DO NOT USE] Old Blog"]


def test_same_feed_written_differently_is_only_listed_once(opml_bytes: bytes) -> None:
    urls = [f.xml_url for f in parse_opml(opml_bytes).chosen({"Blogs"})]
    assert urls.count("https://feeds.example.com/research.xml") == 1


def test_do_not_use_feeds_are_switched_off_only_when_asked(conn, opml_bytes: bytes) -> None:
    parsed = parse_opml(opml_bytes)
    assert parsed.marked == 1
    result = import_opml(conn, parsed, {"Blogs"}, switch_off_marked=True)
    assert result.added_disabled == 1
    row = conn.execute("SELECT enabled FROM feeds WHERE title LIKE '[DO NOT USE]%'").fetchone()
    assert row["enabled"] == 0


def test_do_not_use_is_just_a_name_by_default(conn, opml_bytes: bytes) -> None:
    result = import_opml(conn, parse_opml(opml_bytes), {"Blogs"}, switch_off_marked=False)
    assert result.added_disabled == 0
    row = conn.execute("SELECT enabled FROM feeds WHERE title LIKE '[DO NOT USE]%'").fetchone()
    assert row["enabled"] == 1


def test_reimport_adds_nothing_and_keeps_user_choices(conn, opml_bytes: bytes) -> None:
    parsed = parse_opml(opml_bytes)
    import_opml(conn, parsed, {"Blogs"}, switch_off_marked=True)
    conn.execute("UPDATE feeds SET enabled = 0 WHERE title = 'Example Atom Blog'")
    again = import_opml(conn, parsed, {"Blogs"}, switch_off_marked=False)
    assert again.added == 0
    assert again.already_there == 3
    assert conn.execute("SELECT COUNT(*) FROM feeds").fetchone()[0] == 3
    row = conn.execute("SELECT enabled FROM feeds WHERE title = 'Example Atom Blog'").fetchone()
    assert row["enabled"] == 0


@pytest.mark.parametrize(
    "data",
    [
        b"not xml at all",
        b"<html><body></body></html>",
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><opml><body/></opml>',
    ],
)
def test_bad_files_are_refused_with_a_clear_error(data: bytes) -> None:
    with pytest.raises(OpmlError):
        parse_opml(data)


def test_files_waiting_for_a_folder_choice_expire(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr("huntdesk.feeds.opml.time.monotonic", lambda: now[0])
    pending = PendingImports()
    token = pending.put(parse_opml(ANY_READER), "subs.opml")
    assert pending.get(token) is not None
    now[0] += PendingImports.LIFETIME + 1
    assert pending.get(token) is None


def test_only_a_few_files_wait_at_once() -> None:
    pending = PendingImports()
    tokens = [pending.put(parse_opml(ANY_READER), f"{n}.opml") for n in range(7)]
    assert [pending.get(t) is not None for t in tokens] == [False, False] + [True] * 5
