"""CLI entry point: `sync today` / `sync all` / `sync YYYYMMDD [YYYYMMDD]`."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date

from garmin_data.config import load_settings
from garmin_data.dates import parse_cli_date
from garmin_data.sync import sync_range


def build_parser() -> argparse.ArgumentParser:
    """Create the top-level argument parser for the sync command."""
    parser = argparse.ArgumentParser(
        prog="sync",
        description=(
            "Download Garmin Connect Personal API data into a local SQLite database. "
            "Examples: sync today | sync all | sync 20250607 | sync 20250607 20250608"
        ),
    )
    parser.add_argument(
        "target",
        nargs="+",
        help="today | all | YYYYMMDD [YYYYMMDD]",
    )
    parser.add_argument(
        "--no-details",
        action="store_true",
        help="Skip per-activity detail/split fetches (faster, summary only).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def resolve_window(tokens: list[str]) -> tuple[str, date | None, date | None]:
    """Map CLI tokens to (mode, start, end)."""
    if not tokens:
        raise ValueError("Missing sync target")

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
        "Expected: sync today | sync all | sync YYYYMMDD | sync YYYYMMDD YYYYMMDD"
    )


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

    settings = load_settings()
    print(f"Database: {settings.db_path}")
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
