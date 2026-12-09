"""Orchestrate Garmin -> SQLite sync for a date range."""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from garmin_personal_api import GarminPersonalApiClient

from garmin_data import db
from garmin_data.client import fetch_daily_summaries, iter_activities, open_garmin_client
from garmin_data.config import Settings
from garmin_data.dates import fetch_windows, iso
from garmin_data.fit import parse_fit_laps, save_activity_fit, write_course_thumbnail_svg

LOGGER = logging.getLogger(__name__)

# Fallback lower bound used by `sync all` when no activities exist yet.
DEFAULT_HISTORY_START = date(2015, 1, 1)

# Garmin list endpoints are happier with modest windows.
DAILY_SUMMARY_CHUNK_DAYS = 30
SLEEP_CHUNK_DAYS = 28
HRV_CHUNK_DAYS = 28
VO2_CHUNK_DAYS = 28
HEART_RATE_CHUNK_DAYS = 28
STEPS_STRESS_CHUNK_DAYS = 28
BODY_BATTERY_CHUNK_DAYS = 28

# Personal API maxmet / heartRateZones sport keys are upper-case.
RUNNING_SPORT = "RUNNING"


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
                    settings=settings,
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


def sync_fit_backfill(
    settings: Settings,
    *,
    limit: int | None = None,
) -> dict[str, int]:
    """Backfill FIT files, lap analysis, thumbnails, and workout plans.

    Reads activity IDs from the local DB (no activity-list pagination). Use this
    after upgrading a DB that already has summaries/details but no FIT data, or
    to generate course-shape SVGs when `fit_thumbnail_path` is still null.
    """
    LOGGER.info("Using SQLite database at %s", settings.db_path)
    LOGGER.info("FIT directory: %s", settings.fits_dir)
    LOGGER.info("FIT thumbnail directory: %s", settings.fit_thumbnails_dir)

    with db.connect(settings.db_path) as conn:
        db.init_db(conn)
        pending = db.list_activities_needing_fit(conn, limit=limit)
        run_id = db.start_sync_run(
            conn,
            mode="fits",
            start_date=None,
            end_date=None,
        )
        processed = 0
        try:
            if not pending:
                LOGGER.info("No activities need FIT backfill")
                db.finish_sync_run(
                    conn,
                    run_id,
                    activities_upserted=0,
                    daily_rows_upserted=0,
                    status="ok",
                )
                return {"activities_processed": 0, "activities_pending": 0}

            LOGGER.info("FIT backfill pending: %s activities", len(pending))
            with open_garmin_client(settings) as client:
                for index, activity_id in enumerate(pending, start=1):
                    # Skip re-fetching detail_json when already present; still
                    # pull workout plan + FIT for plan-vs-execution data.
                    # OneDrive-hosted DBs can raise transient disk I/O errors;
                    # retry a few times then continue so one failure cannot abort
                    # the whole backfill.
                    try:
                        _backfill_activity_fit_and_workout(
                            conn,
                            client,
                            settings,
                            activity_id,
                        )
                        processed += 1
                    except sqlite3.OperationalError as exc:
                        LOGGER.warning(
                            "SQLite disk error on activity %s after retries: %s",
                            activity_id,
                            exc,
                        )
                    if index % 10 == 0 or index == len(pending):
                        _commit_with_retry(conn)
                        LOGGER.info(
                            "FIT backfill progress %s/%s (ok=%s)",
                            index,
                            len(pending),
                            processed,
                        )
            _commit_with_retry(conn)
            db.finish_sync_run(
                conn,
                run_id,
                activities_upserted=processed,
                daily_rows_upserted=0,
                status="ok",
            )
        except Exception as exc:
            db.finish_sync_run(
                conn,
                run_id,
                activities_upserted=processed,
                daily_rows_upserted=0,
                status="error",
                error=str(exc),
            )
            raise

    remaining = 0
    with db.connect(settings.db_path) as conn:
        remaining = len(db.list_activities_needing_fit(conn))
    return {
        "activities_processed": processed,
        "activities_pending": remaining,
    }


def _commit_with_retry(conn: Any, *, attempts: int = 5) -> None:
    """Commit with short retries for transient OneDrive/SQLite disk I/O errors."""
    delay = 0.5
    for attempt in range(1, attempts + 1):
        try:
            conn.commit()
            return
        except sqlite3.OperationalError as exc:
            if attempt >= attempts:
                raise
            LOGGER.warning(
                "Commit disk I/O error (attempt %s/%s): %s; retrying",
                attempt,
                attempts,
                exc,
            )
            time.sleep(delay)
            delay = min(delay * 2, 5.0)


def _backfill_activity_fit_and_workout(
    conn: Any,
    client: GarminPersonalApiClient,
    settings: Settings,
    activity_id: int,
) -> None:
    """Fetch workout plan + FIT for one already-stored activity."""
    delay = 0.5
    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            try:
                workouts = client.get_activity_workouts(activity_id)
                workout_list = workouts if isinstance(workouts, list) else []
                db.replace_activity_workouts(conn, activity_id, workout_list)
            except sqlite3.OperationalError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "Failed to fetch activity %s workouts: %s",
                    activity_id,
                    exc,
                )

            _sync_activity_fit(conn, client, settings, activity_id)
            return
        except sqlite3.OperationalError as exc:
            last_error = exc
            LOGGER.warning(
                "Transient SQLite error for activity %s (attempt %s/3): %s",
                activity_id,
                attempt,
                exc,
            )
            time.sleep(delay)
            delay = min(delay * 2, 5.0)
    assert last_error is not None
    raise last_error


def _sync_activities(
    conn: Any,
    client: GarminPersonalApiClient,
    *,
    settings: Settings,
    start: date | None,
    end: date | None,
    fetch_details: bool,
    skip_existing: bool,
) -> int:
    """Download activity summaries (and optional detail/FIT/workout plan)."""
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

        # Detail + workout plan + FIT download/parse for executed laps.
        if fetch_details:
            _sync_activity_details(conn, client, settings, activity_id)

        if count % 25 == 0:
            conn.commit()
            LOGGER.info("Upserted %s activities so far (skipped %s)", count, skipped)

    conn.commit()
    LOGGER.info("Activities upserted: %s (skipped existing: %s)", count, skipped)
    return count


def _sync_activity_details(
    conn: Any,
    client: GarminPersonalApiClient,
    settings: Settings,
    activity_id: int,
) -> None:
    """Fetch detail JSON, workout plan, and FIT file/laps for one activity."""
    try:
        detail = client.get_activity(activity_id)
        if isinstance(detail, dict):
            db.upsert_activity_detail(conn, detail)
    except Exception as exc:  # keep summary even if detail fails
        LOGGER.warning("Failed to fetch activity %s detail: %s", activity_id, exc)

    try:
        workouts = client.get_activity_workouts(activity_id)
        workout_list = workouts if isinstance(workouts, list) else []
        db.replace_activity_workouts(conn, activity_id, workout_list)
    except Exception as exc:
        LOGGER.warning("Failed to fetch activity %s workouts: %s", activity_id, exc)

    _sync_activity_fit(conn, client, settings, activity_id)


def _sync_activity_fit(
    conn: Any,
    client: GarminPersonalApiClient,
    settings: Settings,
    activity_id: int,
) -> None:
    """Ensure FIT is on disk, course thumbnail exists, and laps are parsed."""
    # DB stores filename only; full path = configured fits root + filename.
    fit_filename = f"{activity_id}.fit"
    fit_path = settings.fits_dir / fit_filename
    stored = db.get_activity_fit_path(conn, activity_id)
    on_disk = fit_path.is_file()

    # Download only when we do not already have the extracted FIT file.
    if not on_disk:
        try:
            zip_bytes = client.download_activity(activity_id)
            save_activity_fit(zip_bytes, fit_path)
            db.set_activity_fit_path(conn, activity_id, fit_filename)
        except sqlite3.OperationalError:
            raise
        except Exception as exc:
            LOGGER.warning("Failed to download FIT for activity %s: %s", activity_id, exc)
            return
    elif not stored:
        # File exists on disk but DB row was never stamped — record the filename.
        db.set_activity_fit_path(conn, activity_id, fit_filename)

    # Course-shape SVG sits next to the FIT folder; generate once per activity.
    _sync_activity_fit_thumbnail(conn, settings, activity_id, fit_path)

    # Parse once; skip if fit_analyzed_at is already set.
    if not db.activity_needs_fit_analysis(conn, activity_id):
        return
    try:
        laps = parse_fit_laps(fit_path)
        db.replace_activity_fit_laps(conn, activity_id, laps)
        LOGGER.info("Parsed %s FIT laps for activity %s", len(laps), activity_id)
    except sqlite3.OperationalError:
        raise
    except Exception as exc:
        LOGGER.warning("Failed to analyze FIT for activity %s: %s", activity_id, exc)


def _sync_activity_fit_thumbnail(
    conn: Any,
    settings: Settings,
    activity_id: int,
    fit_path: Path,
) -> None:
    """Write a course-shape SVG from the FIT GPS track and store its filename."""
    if not db.activity_needs_fit_thumbnail(conn, activity_id):
        return
    # DB stores basename; consumers join with GARMIN_FIT_THUMBNAILS_DIR.
    thumbnail_filename = f"{activity_id}.svg"
    thumbnail_path = settings.fit_thumbnails_dir / thumbnail_filename
    try:
        write_course_thumbnail_svg(fit_path, thumbnail_path)
        db.set_activity_fit_thumbnail_path(conn, activity_id, thumbnail_filename)
    except sqlite3.OperationalError:
        raise
    except Exception as exc:
        LOGGER.warning(
            "Failed to generate FIT thumbnail for activity %s: %s",
            activity_id,
            exc,
        )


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
    total += _sync_heart_rate(conn, client, start, end, skip_existing)
    total += _sync_heart_rate_zones(conn, client)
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
    """Sync VO2 max metrics (RUNNING only) from maxmet/daily."""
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
                sport=[RUNNING_SPORT],
            )
            # Flatten nested {generic,cycling} wrappers into sport/day rows.
            for item in db.normalize_vo2_max_items(payload):
                sport = str(item.get("sport") or "").upper()
                # Defense in depth: keep only RUNNING even if the filter is ignored.
                if sport and sport != RUNNING_SPORT:
                    continue
                db.upsert_daily_vo2_max(conn, item)
                count += 1
        except Exception as exc:
            LOGGER.warning("VO2 max range %s..%s failed: %s", chunk_start, chunk_end, exc)
        conn.commit()
    return count


def _sync_heart_rate(
    conn: Any,
    client: GarminPersonalApiClient,
    start: date,
    end: date,
    skip_existing: bool,
) -> int:
    """Sync dailyHeartRate min/max/resting values day-by-day."""
    count = 0
    existing = db.existing_dates(conn, "daily_heart_rate") if skip_existing else set()
    for chunk_start, chunk_end in _metric_windows(
        conn,
        "daily_heart_rate",
        start,
        end,
        max_days=HEART_RATE_CHUNK_DAYS,
        skip_existing=skip_existing,
    ):
        LOGGER.info("Daily heart rate %s .. %s", chunk_start, chunk_end)
        day = chunk_start
        while day <= chunk_end:
            if skip_existing and day.isoformat() in existing:
                day += timedelta(days=1)
                continue
            try:
                payload = client.get_daily_heart_rate(iso(day))
                if isinstance(payload, dict):
                    db.upsert_daily_heart_rate(conn, payload)
                    count += 1
            except Exception as exc:
                LOGGER.debug("No daily heart rate for %s: %s", day, exc)
            day += timedelta(days=1)
        conn.commit()
    return count


def _sync_heart_rate_zones(conn: Any, client: GarminPersonalApiClient) -> int:
    """Fetch current HR zones and persist the RUNNING profile."""
    LOGGER.info("Heart rate zones (RUNNING)")
    count = 0
    try:
        payload = client.get_heart_rate_zones()
        items = payload if isinstance(payload, list) else _as_list(payload)
        for item in items:
            if isinstance(item, dict) and db.upsert_heart_rate_zones(conn, item):
                count += 1
    except Exception as exc:
        LOGGER.warning("Heart rate zones fetch failed: %s", exc)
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
            "results",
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
