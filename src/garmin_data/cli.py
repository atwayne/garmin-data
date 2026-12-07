"""CLI entry point: `sync` / `sync today` / `sync all` / `sync fits` / dates."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, timedelta

from garmin_data import db
from garmin_data.config import load_settings
from garmin_data.dates import parse_cli_date
from garmin_data.sync import sync_fit_backfill, sync_range


def build_parser() -> argparse.ArgumentParser:
    """Create the top-level argument parser for the sync command."""
    parser = argparse.ArgumentParser(
        prog="sync",
        description=(
            "Download Garmin Connect Personal API data into a local SQLite database. "
            "Examples: sync | sync today | sync all | sync fits | sync 20250607 | "
            "sync 20250607 20250608"
        ),
    )
    parser.add_argument(
        "target",
        nargs="*",
        help=(
            "Optional: today | all | fits | YYYYMMDD [YYYYMMDD]. "
            "With no target, continue from the day after last_synced_end_date through today."
        ),
    )
    parser.add_argument(
        "--no-details",
        action="store_true",
        help="Skip per-activity detail / workout / FIT fetches (faster, summary only).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="For `sync fits` only: process at most N activities (newest first).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def resolve_window(tokens: list[str]) -> tuple[str, date | None, date | None]:
    """Map CLI tokens to (mode, start, end).

    An empty token list means continue-mode; start/end are resolved later from
    sync_meta.last_synced_end_date.
    """
    if not tokens:
        return "continue", None, None

    head = tokens[0].lower()
    if head == "today":
        if len(tokens) != 1:
            raise ValueError("'sync today' does not take extra dates")
        today = date.today()
        return "today", today, today

    if head == "all":
        if len(tokens) != 1:
            raise ValueError("'sync all' does not take extra dates")
        return "all", None, None

    if head == "fits":
        if len(tokens) != 1:
            raise ValueError("'sync fits' does not take extra dates")
        return "fits", None, None

    if len(tokens) == 1:
        day = parse_cli_date(tokens[0])
        return "day", day, day

    if len(tokens) == 2:
        start = parse_cli_date(tokens[0])
        end = parse_cli_date(tokens[1])
        if end < start:
            raise ValueError(f"end date {tokens[1]} is before start date {tokens[0]}")
        return "range", start, end

    raise ValueError(
        "Expected: sync | sync today | sync all | sync fits | sync YYYYMMDD | "
        "sync YYYYMMDD YYYYMMDD"
    )


def resolve_continue_window(
    last_synced_end: date | None,
    *,
    today: date | None = None,
) -> tuple[date, date] | None:
    """Build the exclusive-start continue window after a prior sync.

    Returns (day_after_last_synced, today), or None when already synced through
    today. Raises ValueError when no prior sync end date exists.
    """
    if last_synced_end is None:
        raise ValueError(
            "No previous sync found (missing last_synced_end_date). "
            "Run 'sync all' or 'sync YYYYMMDD YYYYMMDD' first."
        )

    end = today or date.today()
    # Prior end date is already in sync, so resume from the next calendar day.
    start = last_synced_end + timedelta(days=1)
    if start > end:
        return None
    return start, end


def main(argv: list[str] | None = None) -> int:
    """Parse args, run sync, and print a short summary."""
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        mode, start, end = resolve_window(args.target)
    except ValueError as exc:
        parser.error(str(exc))

    if args.limit is not None and mode != "fits":
        parser.error("--limit is only valid with `sync fits`")
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit must be > 0")

    settings = load_settings()
    print(f"Database: {settings.db_path}")

    # Local-DB FIT/workout backfill for activities imported before FIT support.
    if mode == "fits":
        print(f"FIT directory: {settings.fits_dir}")
        print(f"FIT thumbnail directory: {settings.fit_thumbnails_dir}")
        print(
            "Backfilling FIT + thumbnails + workout plans for activities "
            "missing fit_analyzed_at or fit_thumbnail_path"
        )
        stats = sync_fit_backfill(settings, limit=args.limit)
        print(
            "Done. "
            f"processed={stats['activities_processed']} "
            f"still_pending={stats['activities_pending']}"
        )
        return 0

    # Bare `sync` continues from the day after the last successful synced end.
    if mode == "continue":
        with db.connect(settings.db_path) as conn:
            db.init_db(conn)
            raw_end = db.get_meta(conn, "last_synced_end_date")
        last_end = date.fromisoformat(raw_end) if raw_end else None
        try:
            window = resolve_continue_window(last_end)
        except ValueError as exc:
            parser.error(str(exc))
        if window is None:
            print(f"Already synced through {last_end.isoformat()}; nothing to do.")
            return 0
        start, end = window

    if start and end:
        print(f"Syncing {mode}: {start.isoformat()} .. {end.isoformat()}")
    else:
        print(f"Syncing {mode}: full activity history + daily metrics")

    stats = sync_range(
        settings,
        start=start,
        end=end,
        mode=mode,
        fetch_details=not args.no_details,
    )
    print(
        "Done. "
        f"activities={stats['activities_upserted']} "
        f"daily_rows={stats['daily_rows_upserted']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
