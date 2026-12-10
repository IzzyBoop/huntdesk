"""A From and To time range typed into the date-and-time pickers on the News and Leads pages.

The pickers send local times like "2026-12-08T14:30" with no time zone. Hunt Desk runs on the same
computer as the browser, so those are read in this computer's time zone (daylight saving
included) and turned into UTC stamps for comparing with what's stored ("2026-12-08T14:30:00Z")."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo

QUICK_RANGES = (
    ("Last 24 hours", timedelta(hours=24)),
    ("Last 3 days", timedelta(days=3)),
    ("Last 7 days", timedelta(days=7)),
    ("Last 30 days", timedelta(days=30)),
)
_FORMATS = (
    ("%Y-%m-%dT%H:%M:%S", timedelta(seconds=1)),
    ("%Y-%m-%dT%H:%M", timedelta(minutes=1)),
    ("%Y-%m-%d", timedelta(days=1)),
)


@dataclass(frozen=True)
class Range:
    start: datetime | None = None  # UTC, included
    end: datetime | None = None  # UTC, not included: the moment after the "to" time
    start_text: str = ""  # what goes back into the pickers
    end_text: str = ""

    @property
    def active(self) -> bool:
        return self.start is not None or self.end is not None

    def stamps(self) -> tuple[str | None, str | None]:
        """The range as stored-format UTC stamps, for comparing in SQL."""
        return (
            _stamp(self.start) if self.start else None,
            _stamp(self.end) if self.end else None,
        )


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _local(naive: datetime, tz: tzinfo | None) -> datetime:
    # A naive datetime's astimezone() reads it as this computer's local time, with the right
    # daylight-saving offset for that date.
    return naive.replace(tzinfo=tz) if tz else naive.astimezone()


def _read(text: str, tz: tzinfo | None) -> tuple[datetime, timedelta, str] | None:
    text = text.strip()[:19]
    for fmt, step in _FORMATS:
        try:
            naive = datetime.strptime(text, fmt)  # read as local time below
        except ValueError:
            continue
        if not 1900 < naive.year < 2200:
            return None
        shown = naive.strftime("%Y-%m-%dT%H:%M:%S" if step.seconds == 1 else "%Y-%m-%dT%H:%M")
        return _local(naive, tz), step, shown
    return None


def parse(raw_from: str, raw_to: str, tz: tzinfo | None = None) -> Range:
    """Read the two pickers. Junk is ignored, and a range typed backwards is turned around."""
    first = _read(raw_from, tz)
    last = _read(raw_to, tz)
    if first and last and first[0] > last[0]:
        first, last = last, first
    start = first[0] if first else None
    start_text = first[2] if first else ""  # a bare date starts at midnight: "...T00:00"
    end = last[0] + last[1] if last else None
    end_text = last[2] if last else ""
    if last and last[1] == timedelta(days=1):
        end_text = end_text[:10] + "T23:59"  # and a bare end date takes in the whole day
    return Range(
        start=start.astimezone(UTC) if start else None,
        end=end.astimezone(UTC) if end else None,
        start_text=start_text,
        end_text=end_text,
    )


def _words(moment: datetime, tz: tzinfo | None) -> str:
    local = moment.astimezone(tz) if tz else moment.astimezone()
    return f"{local.day} {local:%b %Y, %H:%M}"


def describe(r: Range, tz: tzinfo | None = None) -> str:
    """The range in words, for the removable tag: "8 Dec 2026, 14:00 to 9 Dec 2026, 09:30"."""
    # The end is the moment after the last one included, so step back for the words.
    step = timedelta(minutes=1) if r.end_text.count(":") == 1 else timedelta(seconds=1)
    last = r.end - step if r.end else None
    if r.start and last:
        return f"{_words(r.start, tz)} to {_words(last, tz)}"
    if r.start:
        return f"since {_words(r.start, tz)}"
    if last:
        return f"until {_words(last, tz)}"
    return ""


def quick_ranges(now: datetime, tz: tzinfo | None = None) -> list[tuple[str, str]]:
    """(label, "from" value) for the quick links under the pickers."""
    local = now.astimezone(tz) if tz else now.astimezone()
    return [(label, (local - span).strftime("%Y-%m-%dT%H:%M")) for label, span in QUICK_RANGES]
