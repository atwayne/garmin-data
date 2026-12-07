"""Unit tests for CLI date helpers."""

from datetime import date

import pytest

from garmin_data.cli import resolve_continue_window, resolve_window
from garmin_data.dates import chunk_ranges, fetch_windows, missing_ranges, parse_cli_date


def test_parse_cli_date_compact_and_iso() -> None:
    assert parse_cli_date("20250607") == date(2025, 6, 7)
    assert parse_cli_date("2025-06-07") == date(2025, 6, 7)


def test_resolve_window_range() -> None:
    mode, start, end = resolve_window(["20250607", "20250608"])
    assert mode == "range"
    assert start == date(2025, 6, 7)
    assert end == date(2025, 6, 8)


def test_resolve_window_today() -> None:
    mode, start, end = resolve_window(["today"])
    assert mode == "today"
    assert start == end == date.today()


def test_resolve_window_bare_continue() -> None:
    # No CLI target means continue from last_synced_end_date later.
    mode, start, end = resolve_window([])
    assert mode == "continue"
    assert start is None and end is None


def test_resolve_window_fits() -> None:
    # Local FIT/workout backfill mode has no date window.
    mode, start, end = resolve_window(["fits"])
    assert mode == "fits"
    assert start is None and end is None


def test_resolve_continue_window_excludes_last_synced_day() -> None:
    # Prior sync through Friday -> resume Saturday..today.
    window = resolve_continue_window(
        date(2025, 11, 28),
        today=date(2025, 12, 4),
    )
    assert window == (date(2025, 11, 29), date(2025, 12, 4))


def test_resolve_continue_window_already_caught_up() -> None:
    assert (
        resolve_continue_window(date(2025, 12, 4), today=date(2025, 12, 4)) is None
    )


def test_resolve_continue_window_requires_prior_sync() -> None:
    with pytest.raises(ValueError, match="last_synced_end_date"):
        resolve_continue_window(None, today=date(2025, 12, 4))


def test_chunk_ranges() -> None:
    ranges = chunk_ranges(date(2025, 1, 1), date(2025, 1, 10), max_days=4)
    assert ranges == [
        (date(2025, 1, 1), date(2025, 1, 4)),
        (date(2025, 1, 5), date(2025, 1, 8)),
        (date(2025, 1, 9), date(2025, 1, 10)),
    ]


def test_invalid_date() -> None:
    with pytest.raises(ValueError):
        parse_cli_date("2025/06/07")


def test_missing_ranges_skips_imported_dates() -> None:
    existing = {"2025-01-02", "2025-01-03", "2025-01-05"}
    assert missing_ranges(date(2025, 1, 1), date(2025, 1, 6), existing) == [
        (date(2025, 1, 1), date(2025, 1, 1)),
        (date(2025, 1, 4), date(2025, 1, 4)),
        (date(2025, 1, 6), date(2025, 1, 6)),
    ]


def test_fetch_windows_with_existing_dates() -> None:
    existing = {"2025-01-02", "2025-01-03"}
    windows = fetch_windows(
        date(2025, 1, 1),
        date(2025, 1, 4),
        max_days=10,
        existing_iso_dates=existing,
    )
    assert windows == [
        (date(2025, 1, 1), date(2025, 1, 1)),
        (date(2025, 1, 4), date(2025, 1, 4)),
    ]
