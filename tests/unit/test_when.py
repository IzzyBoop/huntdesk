from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from huntdesk import when

LONDON = ZoneInfo("Europe/London")
NEW_YORK = ZoneInfo("America/New_York")


def test_local_times_become_utc_stamps_with_the_to_time_included() -> None:
    r = when.parse("2026-12-08T14:30", "2026-12-09T09:15", NEW_YORK)
    assert r.active
    # 14:30 in New York in December is 19:30 UTC; 09:15 is included, so the end is 09:16.
    assert r.stamps() == ("2026-12-08T19:30:00Z", "2026-12-09T14:16:00Z")
    assert (r.start_text, r.end_text) == ("2026-12-08T14:30", "2026-12-09T09:15")


def test_daylight_saving_is_worked_out_for_each_date() -> None:
    summer = when.parse("2026-07-01T12:00", "", LONDON)
    winter = when.parse("2026-12-01T12:00", "", LONDON)
    assert summer.stamps()[0] == "2026-07-01T11:00:00Z"
    assert winter.stamps()[0] == "2026-12-01T12:00:00Z"


def test_seconds_and_bare_dates_are_understood() -> None:
    r = when.parse("2026-12-08T14:30:05", "2026-12-08", UTC)
    # Typed backwards (the end is earlier), so it's turned around: all of 8 December up to
    # and including 14:30:05.
    assert r.stamps() == ("2026-12-08T00:00:00Z", "2026-12-08T14:30:06Z")
    assert r.start_text == "2026-12-08T00:00"
    assert r.end_text == "2026-12-08T14:30:05"

    day = when.parse("2026-12-08", "2026-12-08", UTC)
    assert day.stamps() == ("2026-12-08T00:00:00Z", "2026-12-09T00:00:00Z")
    assert day.end_text == "2026-12-08T23:59"


def test_one_end_or_neither() -> None:
    assert when.parse("2026-12-08T10:00", "", UTC).stamps() == ("2026-12-08T10:00:00Z", None)
    assert when.parse("", "2026-12-08T10:00", UTC).stamps() == (None, "2026-12-08T10:01:00Z")
    assert not when.parse("", "", UTC).active


def test_junk_is_ignored() -> None:
    for junk in ("yesterday", "2026-13-40T99:00", "0001-01-01T00:00", "<script>", "9" * 500):
        r = when.parse(junk, junk, UTC)
        assert not r.active, junk
        assert r.start_text == r.end_text == ""


def test_the_range_in_words() -> None:
    both = when.parse("2026-12-08T14:30", "2026-12-09T09:15", UTC)
    assert when.describe(both, UTC) == "8 Dec 2026, 14:30 to 9 Dec 2026, 09:15"
    assert when.describe(when.parse("2026-12-08T14:30", "", UTC), UTC) == "since 8 Dec 2026, 14:30"
    assert when.describe(when.parse("", "2026-12-08", UTC), UTC) == "until 8 Dec 2026, 23:59"
    assert when.describe(when.Range(), UTC) == ""


def test_quick_ranges_count_back_from_now() -> None:
    now = datetime(2026, 12, 9, 15, 45, 30, tzinfo=UTC)
    assert when.quick_ranges(now, NEW_YORK) == [
        ("Last 24 hours", "2026-12-08T10:45"),
        ("Last 3 days", "2026-12-06T10:45"),
        ("Last 7 days", "2026-12-02T10:45"),
        ("Last 30 days", "2026-11-09T10:45"),
    ]
