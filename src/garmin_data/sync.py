"""Orchestrate Garmin -> SQLite sync for a date range."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from garmin_personal_api import GarminPersonalApiClient

from garmin_data import db
from garmin_data.client import fetch_daily_summaries, iter_activities, open_garmin_client
from garmin_data.config import Settings
from garmin_data.dates import fetch_windows, iso

LOGGER = logging.getLogger(__name__)

# Fallback lower bound used by `sync all` when no activities exist yet.
DEFAULT_HISTORY_START = date(2015, 1, 1)

# Garmin list endpoints are happier with modest windows.
DAILY_SUMMARY_CHUNK_DAYS = 30
SLEEP_CHUNK_DAYS = 28
HRV_CHUNK_DAYS = 28
VO2_CHUNK_DAYS = 28
STEPS_STRESS_CHUNK_DAYS = 28
BODY_BATTERY_CHUNK_DAYS = 28


def sync_range(
    settings: Settings,
    *,
    start: date | None,
    end: date | None,
    mode: str,
    fetch_details: bool = True,
) -> dict[str, int]:
    """Sync activities + daily running-related metrics into SQLite.

    When start/end are None, activities are paginated without a date filter
    (`sync all`). Daily metrics then use the earliest discovered activity date.
    `sync all` / bare `sync` (continue) skip activities/daily rows that are
    already imported. Explicit date syncs refresh/overwrite.
    """
    # Full-history and continue syncs skip already-imported rows; date syncs refresh.
    skip_existing = mode in ("all", "continue")

    # Always surface which SQLite file this run will read/update.
    LOGGER.info("Using SQLite database at %s", settings.db_path)

    with db.connect(settings.db_path) as conn:
        db.init_db(conn)
        run_id = db.start_sync_run(
            conn,
            mode=mode,
            start_date=iso(start) if start else None,
            end_date=iso(end) if end else None,
        )

        activities_upserted = 0
        daily_rows_upserted = 0
        try:
            with open_garmin_client(settings) as client:
                activities_upserted = _sync_activities(
                    conn,
                    client,
                    start=start,
                    end=end,
                    fetch_details=fetch_details,
                    skip_existing=skip_existing,
                )

                metric_start, metric_end = _resolve_metric_window(
                    conn,
                    requested_start=start,
                    requested_end=end,
                )
                daily_rows_upserted = _sync_daily_metrics(
                    conn,
                    client,
                    start=metric_start,
                    end=metric_end,
                    skip_existing=skip_existing,
                )

                db.set_meta(conn, "last_sync_mode", mode)
                db.set_meta(
                    conn,
                    "last_sync_at",
                    datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                )
                if metric_end:
                    db.set_meta(conn, "last_synced_end_date", iso(metric_end))

            db.finish_sync_run(
                conn,
                run_id,
                activities_upserted=activities_upserted,
                daily_rows_upserted=daily_rows_upserted,
                status="ok",
            )
        except Exception as exc:
            db.finish_sync_run(
                conn,
                run_id,
                activities_upserted=activities_upserted,
                daily_rows_upserted=daily_rows_upserted,
                status="error",
                error=str(exc),
            )
            raise

    return {
        "activities_upserted": activities_upserted,
        "daily_rows_upserted": daily_rows_upserted,
    }


def _sync_activities(
    conn: Any,
    client: GarminPersonalApiClient,
    *,
    start: date | None,
    end: date | None,
    fetch_details: bool,
    skip_existing: bool,
) -> int:
    """Download activity summaries (and optional detail/splits) for the window."""
    count = 0
    skipped = 0
    for activity in iter_activities(client, start_date=start, end_date=end):
        raw_id = activity.get("activityId") or activity.get("activity_id")
        if raw_id is None:
            continue
        activity_id = int(raw_id)

        # `sync all` / continue should not re-download rows already stored.
        if skip_existing and db.activity_is_imported(
            conn,
            activity_id,
            require_detail=fetch_details,
        ):
            skipped += 1
            continue

        db.upsert_activity_summary(conn, activity)
        count += 1

        # Detail payloads include splits useful for pace charts on a future web UI.
        if fetch_details:
            try:
                detail = client.get_activity(activity_id)
                if isinstance(detail, dict):
                    db.upsert_activity_detail(conn, detail)
            except Exception as exc:  # keep summary even if detail fails
                LOGGER.warning("Failed to fetch activity %s detail: %s", activity_id, exc)

        if count % 25 == 0:
            conn.commit()
            LOGGER.info("Upserted %s activities so far (skipped %s)", count, skipped)

    conn.commit()
    LOGGER.info("Activities upserted: %s (skipped existing: %s)", count, skipped)
    return count


def _resolve_metric_window(
    conn: Any,
    *,
    requested_start: date | None,
    requested_end: date | None,
) -> tuple[date, date]:
    """Choose an inclusive daily-metric window after activities are synced."""
    today = date.today()
    end = requested_end or today

    if requested_start is not None:
        return requested_start, end

    earliest = db.earliest_activity_date(conn)
    if earliest:
        return date.fromisoformat(earliest), end
    return DEFAULT_HISTORY_START, end


def _sync_daily_metrics(
    conn: Any,
    client: GarminPersonalApiClient,
    *,
    start: date,
    end: date,
    skip_existing: bool,
) -> int:
    """Sync daily tables that matter for running metrics dashboards."""
    total = 0
    total += _sync_daily_summaries(conn, client, start, end, skip_existing)
    total += _sync_sleep(conn, client, start, end, skip_existing)
    total += _sync_hrv(conn, client, start, end, skip_existing)
    total += _sync_vo2(conn, client, start, end, skip_existing)
    total += _sync_steps(conn, client, start, end, skip_existing)
    total += _sync_stress(conn, client, start, end, skip_existing)
    total += _sync_body_battery(conn, client, start, end, skip_existing)
    conn.commit()
    LOGGER.info("Daily metric rows upserted: %s", total)
    return total


def _metric_windows(
    conn: Any,
    table: str,
    start: date,
    end: date,
    *,
    max_days: int,
    skip_existing: bool,
) -> list[tuple[date, date]]:
    """Build fetch windows for a daily table, skipping imported dates when asked."""
    existing = db.existing_dates(conn, table) if skip_existing else None
    windows = fetch_windows(
        start,
        end,
        max_days=max_days,
        existing_iso_dates=existing,
    )
    if skip_existing and not windows:
        LOGGER.info("%s already imported for %s .. %s; skipping", table, start, end)
    return windows


def _sync_daily_summaries(
    conn: Any,
    client: GarminPersonalApiClient,
    start: date,
    end: date,
    skip_existing: bool,
) -> int:
    """Sync usersummary daily summaries in month-sized chunks."""
    count = 0
    for chunk_start, chunk_end in _metric_windows(
        conn,
        "daily_summaries",
        start,
        end,
        max_days=DAILY_SUMMARY_CHUNK_DAYS,
        skip_existing=skip_existing,
    ):
        LOGGER.info("Daily summaries %s .. %s", chunk_start, chunk_end)
        for item in fetch_daily_summaries(client, chunk_start, chunk_end):
            db.upsert_daily_summary(conn, item)
            count += 1
        conn.commit()
    return count


def _sync_sleep(
    conn: Any,
    client: GarminPersonalApiClient,
    start: date,
    end: date,
    skip_existing: bool,
) -> int:
    """Sync sleep summaries; fall back to per-day sleep if needed."""
    count = 0
    existing = db.existing_dates(conn, "daily_sleep") if skip_existing else set()
    for chunk_start, chunk_end in _metric_windows(
        conn,
        "daily_sleep",
        start,
        end,
        max_days=SLEEP_CHUNK_DAYS,
        skip_existing=skip_existing,
    ):
        LOGGER.info("Sleep summaries %s .. %s", chunk_start, chunk_end)
        try:
            payload = client.get_daily_sleep_summaries(iso(chunk_start), iso(chunk_end))
            items = _as_list(payload)
            if items:
                for item in items:
                    if isinstance(item, dict):
                        db.upsert_daily_sleep(conn, item)
                        count += 1
                conn.commit()
                continue
        except Exception as exc:
            LOGGER.warning(
                "Sleep summary range failed (%s); falling back to daily calls",
                exc,
            )

        day = chunk_start
        while day <= chunk_end:
            if skip_existing and day.isoformat() in existing:
                day += timedelta(days=1)
                continue
            try:
                payload = client.get_daily_sleep(iso(day))
                if isinstance(payload, dict):
                    db.upsert_daily_sleep(conn, payload)
                    count += 1
            except Exception as exc:
                LOGGER.debug("No sleep for %s: %s", day, exc)
            day += timedelta(days=1)
        conn.commit()
    return count


def _sync_hrv(
    conn: Any,
    client: GarminPersonalApiClient,
    start: date,
    end: date,
    skip_existing: bool,
) -> int:
    """Sync HRV daily summaries in chunks."""
    count = 0
    for chunk_start, chunk_end in _metric_windows(
        conn,
        "daily_hrv",
        start,
        end,
        max_days=HRV_CHUNK_DAYS,
        skip_existing=skip_existing,
    ):
        LOGGER.info("HRV summaries %s .. %s", chunk_start, chunk_end)
        try:
            payload = client.get_daily_hrv_summaries(iso(chunk_start), iso(chunk_end))
            for item in _as_list(payload):
                if isinstance(item, dict):
                    db.upsert_daily_hrv(conn, item)
                    count += 1
        except Exception as exc:
            LOGGER.warning("HRV range %s..%s failed: %s", chunk_start, chunk_end, exc)
        conn.commit()
    return count


def _sync_vo2(
    conn: Any,
    client: GarminPersonalApiClient,
    start: date,
    end: date,
    skip_existing: bool,
) -> int:
    """Sync VO2 max metrics (running-focused) in chunks."""
    count = 0
    for chunk_start, chunk_end in _metric_windows(
        conn,
        "daily_vo2_max",
        start,
        end,
        max_days=VO2_CHUNK_DAYS,
        skip_existing=skip_existing,
    ):
        LOGGER.info("VO2 max %s .. %s", chunk_start, chunk_end)
        try:
            payload = client.get_daily_vo2_max(
                iso(chunk_start),
                iso(chunk_end),
                sport=["running"],
            )
            for item in _as_list(payload):
                if isinstance(item, dict):
                    db.upsert_daily_vo2_max(conn, item)
                    count += 1
        except Exception as exc:
            LOGGER.warning("VO2 max range %s..%s failed: %s", chunk_start, chunk_end, exc)
        conn.commit()
    return count


def _sync_steps(
    conn: Any,
    client: GarminPersonalApiClient,
    start: date,
    end: date,
    skip_existing: bool,
) -> int:
    """Sync daily step totals."""
    count = 0
    for chunk_start, chunk_end in _metric_windows(
        conn,
        "daily_steps",
        start,
        end,
        max_days=STEPS_STRESS_CHUNK_DAYS,
        skip_existing=skip_existing,
    ):
        LOGGER.info("Steps %s .. %s", chunk_start, chunk_end)
        try:
            payload = client.get_daily_steps(iso(chunk_start), iso(chunk_end))
            for item in _as_list(payload):
                if isinstance(item, dict):
                    db.upsert_daily_steps(conn, item)
                    count += 1
        except Exception as exc:
            LOGGER.warning("Steps range %s..%s failed: %s", chunk_start, chunk_end, exc)
        conn.commit()
    return count


def _sync_stress(
    conn: Any,
    client: GarminPersonalApiClient,
    start: date,
    end: date,
    skip_existing: bool,
) -> int:
    """Sync daily stress stats."""
    count = 0
    for chunk_start, chunk_end in _metric_windows(
        conn,
        "daily_stress",
        start,
        end,
        max_days=STEPS_STRESS_CHUNK_DAYS,
        skip_existing=skip_existing,
    ):
        LOGGER.info("Stress %s .. %s", chunk_start, chunk_end)
        try:
            payload = client.get_daily_stress(iso(chunk_start), iso(chunk_end))
            for item in _as_list(payload):
                if isinstance(item, dict):
                    db.upsert_daily_stress(conn, item)
                    count += 1
        except Exception as exc:
            LOGGER.warning("Stress range %s..%s failed: %s", chunk_start, chunk_end, exc)
        conn.commit()
    return count


def _sync_body_battery(
    conn: Any,
    client: GarminPersonalApiClient,
    start: date,
    end: date,
    skip_existing: bool,
) -> int:
    """Sync Body Battery daily reports."""
    count = 0
    for chunk_start, chunk_end in _metric_windows(
        conn,
        "daily_body_battery",
        start,
        end,
        max_days=BODY_BATTERY_CHUNK_DAYS,
        skip_existing=skip_existing,
    ):
        LOGGER.info("Body Battery %s .. %s", chunk_start, chunk_end)
        try:
            payload = client.get_daily_body_battery(iso(chunk_start), iso(chunk_end))
            for item in _as_list(payload):
                if isinstance(item, dict):
                    db.upsert_daily_body_battery(conn, item)
                    count += 1
        except Exception as exc:
            LOGGER.warning(
                "Body Battery range %s..%s failed: %s",
                chunk_start,
                chunk_end,
                exc,
            )
        conn.commit()
    return count


def _as_list(payload: Any) -> list[Any]:
    """Normalize Garmin list-or-object payloads into a list."""
    if payload is None:
        return []
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in (
            "data",
            "dailySleepDTO",
            "hrvSummaries",
            "entries",
            "maxMetData",
            "bodyBatteryList",
        ):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        # Single-object payloads (for example one sleep night) still count as one row.
        return [payload]
    return []
