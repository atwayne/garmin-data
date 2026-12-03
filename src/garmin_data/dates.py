"""Date parsing helpers for the sync CLI."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

# Accept YYYYMMDD or YYYY-MM-DD.
_DATE_RE = re.compile(r"^(\d{4})-?(\d{2})-?(\d{2})$")


def parse_cli_date(value: str) -> date:
    """Parse a CLI date token such as 20250607 or 2025-06-07."""
    match = _DATE_RE.fullmatch(value.strip())
    if not match:
        raise ValueError(f"Invalid date {value!r}; expected YYYYMMDD or YYYY-MM-DD")
    year, month, day = (int(part) for part in match.groups())
    return date(year, month, day)


def iso(value: date) -> str:
    """Format a date as YYYY-MM-DD for API calls and SQLite keys."""
    return value.isoformat()


def daterange(start: date, end: date) -> list[date]:
    """Return inclusive calendar dates from start through end."""
    if end < start:
        raise ValueError(f"end date {end} is before start date {start}")
    days = (end - start).days
    return [start + timedelta(days=offset) for offset in range(days + 1)]


def chunk_ranges(start: date, end: date, *, max_days: int) -> list[tuple[date, date]]:
    """Split an inclusive date range into chunks of at most max_days days."""
    if max_days < 1:
        raise ValueError("max_days must be >= 1")
    ranges: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=max_days - 1), end)
        ranges.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return ranges


def missing_ranges(
    start: date,
    end: date,
    existing_iso_dates: set[str],
) -> list[tuple[date, date]]:
    """Return contiguous inclusive ranges inside start..end that are not yet imported."""
    if end < start:
        raise ValueError(f"end date {end} is before start date {start}")

    ranges: list[tuple[date, date]] = []
    range_start: date | None = None
    day = start
    while day <= end:
        if day.isoformat() not in existing_iso_dates:
            if range_start is None:
                range_start = day
        elif range_start is not None:
            ranges.append((range_start, day - timedelta(days=1)))
            range_start = None
        day += timedelta(days=1)

    if range_start is not None:
        ranges.append((range_start, end))
    return ranges


def fetch_windows(
    start: date,
    end: date,
    *,
    max_days: int,
    existing_iso_dates: set[str] | None = None,
) -> list[tuple[date, date]]:
    """Build API fetch windows, optionally skipping dates already present in SQLite."""
    if existing_iso_dates is None:
        return chunk_ranges(start, end, max_days=max_days)

    windows: list[tuple[date, date]] = []
    for miss_start, miss_end in missing_ranges(start, end, existing_iso_dates):
        windows.extend(chunk_ranges(miss_start, miss_end, max_days=max_days))
    return windows


def calendar_date_from_local(start_time_local: str | None) -> str | None:
    """Extract YYYY-MM-DD from a Garmin local start timestamp."""
    if not start_time_local:
        return None
    # Garmin usually returns "YYYY-MM-DD HH:MM:SS" or ISO-ish strings.
    text = start_time_local.strip().replace("T", " ")
    try:
        return datetime.fromisoformat(text[:19]).date().isoformat()
    except ValueError:
        if len(text) >= 10 and text[4] == "-" and text[7] == "-":
            return text[:10]
        return None
