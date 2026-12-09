"""SQLite schema and upsert helpers organized for a future running-metrics UI."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from garmin_data.dates import calendar_date_from_local

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

-- Sync bookkeeping for incremental / audit use.
CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    mode TEXT NOT NULL,
    start_date TEXT,
    end_date TEXT,
    activities_upserted INTEGER NOT NULL DEFAULT 0,
    daily_rows_upserted INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    error TEXT
);

CREATE TABLE IF NOT EXISTS sync_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Activity summaries (runs, rides, etc.) with running-focused columns denormalized.
CREATE TABLE IF NOT EXISTS activities (
    activity_id INTEGER PRIMARY KEY,
    activity_name TEXT,
    activity_type TEXT,
    activity_type_key TEXT,
    activity_type_id INTEGER,
    event_type TEXT,
    start_time_local TEXT,
    start_time_gmt TEXT,
    calendar_date TEXT,
    distance_m REAL,
    duration_s REAL,
    elapsed_duration_s REAL,
    moving_duration_s REAL,
    average_speed_mps REAL,
    max_speed_mps REAL,
    average_pace_s_per_km REAL,
    average_hr REAL,
    max_hr REAL,
    calories REAL,
    elevation_gain_m REAL,
    elevation_loss_m REAL,
    average_running_cadence REAL,
    max_running_cadence REAL,
    aerobic_training_effect REAL,
    anaerobic_training_effect REAL,
    training_effect_label TEXT,
    vo2_max_value REAL,
    average_power REAL,
    max_power REAL,
    normalized_power REAL,
    steps INTEGER,
    average_stride_length_m REAL,
    location_name TEXT,
    device_id INTEGER,
    is_favorite INTEGER,
    summary_json TEXT NOT NULL,
    detail_json TEXT,
    fit_path TEXT,
    fit_thumbnail_path TEXT,
    fit_analyzed_at TEXT,
    synced_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_activities_calendar_date ON activities(calendar_date);
CREATE INDEX IF NOT EXISTS idx_activities_type_key ON activities(activity_type_key);
CREATE INDEX IF NOT EXISTS idx_activities_start_local ON activities(start_time_local);

-- DEPRECATED: older syncs stored Personal API splitSummaries (type aggregates) here.
-- Prefer activity_fit_laps for executed splits. Kept for backward compatibility.
CREATE TABLE IF NOT EXISTS activity_splits (
    activity_id INTEGER NOT NULL,
    split_index INTEGER NOT NULL,
    distance_m REAL,
    duration_s REAL,
    elevation_gain_m REAL,
    average_speed_mps REAL,
    average_hr REAL,
    max_hr REAL,
    average_cadence REAL,
    raw_json TEXT NOT NULL,
    PRIMARY KEY (activity_id, split_index),
    FOREIGN KEY (activity_id) REFERENCES activities(activity_id) ON DELETE CASCADE
);

-- Executed laps parsed from the downloaded FIT file (real splits for pace charts).
CREATE TABLE IF NOT EXISTS activity_fit_laps (
    activity_id INTEGER NOT NULL,
    lap_index INTEGER NOT NULL,
    distance_m REAL,
    duration_s REAL,
    average_speed_mps REAL,
    average_pace_s_per_km REAL,
    average_hr REAL,
    max_hr REAL,
    average_cadence REAL,
    elevation_gain_m REAL,
    elevation_loss_m REAL,
    intensity TEXT,
    lap_trigger TEXT,
    wkt_step_index INTEGER,
    start_time TEXT,
    raw_json TEXT NOT NULL,
    PRIMARY KEY (activity_id, lap_index),
    FOREIGN KEY (activity_id) REFERENCES activities(activity_id) ON DELETE CASCADE
);

-- Structured workout plan attached to an activity (prescription, not execution).
CREATE TABLE IF NOT EXISTS activity_workouts (
    activity_id INTEGER NOT NULL,
    workout_index INTEGER NOT NULL,
    workout_name TEXT,
    sport TEXT,
    manufacturer TEXT,
    workout_phrase TEXT,
    time_created TEXT,
    raw_json TEXT NOT NULL,
    PRIMARY KEY (activity_id, workout_index),
    FOREIGN KEY (activity_id) REFERENCES activities(activity_id) ON DELETE CASCADE
);

-- Individual steps inside activity_workouts for plan-vs-execution comparison.
CREATE TABLE IF NOT EXISTS activity_workout_steps (
    activity_id INTEGER NOT NULL,
    workout_index INTEGER NOT NULL,
    step_index INTEGER NOT NULL,
    name TEXT,
    intensity TEXT,
    duration_type TEXT,
    duration_value REAL,
    target_type TEXT,
    target_value REAL,
    target_value_low REAL,
    target_value_high REAL,
    notes TEXT,
    raw_json TEXT NOT NULL,
    PRIMARY KEY (activity_id, workout_index, step_index),
    FOREIGN KEY (activity_id, workout_index)
        REFERENCES activity_workouts(activity_id, workout_index) ON DELETE CASCADE
);

-- Daily wellness rollups that contextualize training load / recovery.
CREATE TABLE IF NOT EXISTS daily_summaries (
    calendar_date TEXT PRIMARY KEY,
    total_steps INTEGER,
    total_distance_m REAL,
    highly_active_seconds INTEGER,
    active_seconds INTEGER,
    sedentary_seconds INTEGER,
    sleeping_seconds INTEGER,
    calories_total REAL,
    calories_active REAL,
    calories_bmr REAL,
    resting_hr REAL,
    min_hr REAL,
    max_hr REAL,
    average_stress REAL,
    body_battery_highest INTEGER,
    body_battery_lowest INTEGER,
    intensity_minutes_moderate INTEGER,
    intensity_minutes_vigorous INTEGER,
    floors_climbed INTEGER,
    raw_json TEXT NOT NULL,
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_sleep (
    calendar_date TEXT PRIMARY KEY,
    sleep_score INTEGER,
    total_sleep_s INTEGER,
    deep_sleep_s INTEGER,
    light_sleep_s INTEGER,
    rem_sleep_s INTEGER,
    awake_s INTEGER,
    avg_sleep_stress REAL,
    avg_respiration REAL,
    avg_spo2 REAL,
    raw_json TEXT NOT NULL,
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_hrv (
    calendar_date TEXT PRIMARY KEY,
    weekly_avg REAL,
    last_night_avg REAL,
    last_night_5min_high REAL,
    status TEXT,
    balanced_low REAL,
    balanced_upper REAL,
    raw_json TEXT NOT NULL,
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_vo2_max (
    calendar_date TEXT NOT NULL,
    sport TEXT NOT NULL DEFAULT 'RUNNING',
    vo2_max REAL,
    fitness_age REAL,
    raw_json TEXT NOT NULL,
    synced_at TEXT NOT NULL,
    PRIMARY KEY (calendar_date, sport)
);

-- Daily heart-rate rollup from wellness/dailyHeartRate (min/max/resting).
CREATE TABLE IF NOT EXISTS daily_heart_rate (
    calendar_date TEXT PRIMARY KEY,
    min_hr REAL,
    max_hr REAL,
    resting_hr REAL,
    last_seven_days_avg_resting_hr REAL,
    raw_json TEXT NOT NULL,
    synced_at TEXT NOT NULL
);

-- Current heart-rate zone floors (Personal API biometric heartRateZones/v2).
-- Only RUNNING (and optionally DEFAULT) rows are written by sync.
CREATE TABLE IF NOT EXISTS heart_rate_zones (
    sport TEXT PRIMARY KEY,
    training_method TEXT,
    resting_hr_used REAL,
    max_hr_used REAL,
    lactate_threshold_hr_used REAL,
    zone1_floor REAL,
    zone2_floor REAL,
    zone3_floor REAL,
    zone4_floor REAL,
    zone5_floor REAL,
    resting_hr_auto_update_used INTEGER,
    raw_json TEXT NOT NULL,
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_steps (
    calendar_date TEXT PRIMARY KEY,
    total_steps INTEGER,
    step_goal INTEGER,
    total_distance_m REAL,
    raw_json TEXT NOT NULL,
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_stress (
    calendar_date TEXT PRIMARY KEY,
    overall_stress_level INTEGER,
    rest_stress_duration_s INTEGER,
    low_stress_duration_s INTEGER,
    medium_stress_duration_s INTEGER,
    high_stress_duration_s INTEGER,
    raw_json TEXT NOT NULL,
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_body_battery (
    calendar_date TEXT PRIMARY KEY,
    charged INTEGER,
    drained INTEGER,
    highest INTEGER,
    lowest INTEGER,
    raw_json TEXT NOT NULL,
    synced_at TEXT NOT NULL
);
"""


def _utcnow() -> str:
    """Return an ISO-8601 UTC timestamp for synced_at columns."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open SQLite with row factory and foreign keys enabled."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(conn: sqlite3.Connection) -> None:
    """Create tables/indexes if they do not already exist, then migrate columns."""
    conn.executescript(SCHEMA_SQL)
    _migrate_schema(conn)


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """Add columns introduced after the first schema, when missing."""
    activity_cols = {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(activities)").fetchall()
    }
    # Older DBs created before FIT / thumbnail support need these nullable columns.
    if "fit_path" not in activity_cols:
        conn.execute("ALTER TABLE activities ADD COLUMN fit_path TEXT")
    if "fit_thumbnail_path" not in activity_cols:
        conn.execute("ALTER TABLE activities ADD COLUMN fit_thumbnail_path TEXT")
    if "fit_analyzed_at" not in activity_cols:
        conn.execute("ALTER TABLE activities ADD COLUMN fit_analyzed_at TEXT")
    # Absolute paths → filename only (full path = config root + filename).
    _migrate_fit_paths_to_filenames(conn)


def _stored_filename(path_or_name: str) -> str:
    """Normalize a path or name down to the basename stored in SQLite."""
    return Path(path_or_name).name


def _migrate_fit_paths_to_filenames(conn: sqlite3.Connection) -> None:
    """Rewrite absolute fit_path / fit_thumbnail_path values to filenames only."""
    rows = conn.execute(
        """
        SELECT activity_id, fit_path, fit_thumbnail_path
        FROM activities
        WHERE fit_path IS NOT NULL OR fit_thumbnail_path IS NOT NULL
        """
    ).fetchall()
    for row in rows:
        activity_id = int(row["activity_id"])
        fit_path = row["fit_path"]
        thumb_path = row["fit_thumbnail_path"]
        # Only touch columns that still contain directory separators.
        if fit_path is not None:
            new_fit = _stored_filename(str(fit_path))
            if new_fit != fit_path:
                conn.execute(
                    "UPDATE activities SET fit_path = ? WHERE activity_id = ?",
                    (new_fit, activity_id),
                )
        if thumb_path is not None:
            new_thumb = _stored_filename(str(thumb_path))
            if new_thumb != thumb_path:
                conn.execute(
                    "UPDATE activities SET fit_thumbnail_path = ? WHERE activity_id = ?",
                    (new_thumb, activity_id),
                )


def start_sync_run(
    conn: sqlite3.Connection,
    *,
    mode: str,
    start_date: str | None,
    end_date: str | None,
) -> int:
    """Insert a running sync_runs row and return its id."""
    cursor = conn.execute(
        """
        INSERT INTO sync_runs (started_at, mode, start_date, end_date, status)
        VALUES (?, ?, ?, ?, 'running')
        """,
        (_utcnow(), mode, start_date, end_date),
    )
    conn.commit()
    return int(cursor.lastrowid)


def finish_sync_run(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    activities_upserted: int,
    daily_rows_upserted: int,
    status: str = "ok",
    error: str | None = None,
) -> None:
    """Mark a sync run finished with counts / optional error."""
    conn.execute(
        """
        UPDATE sync_runs
        SET finished_at = ?,
            activities_upserted = ?,
            daily_rows_upserted = ?,
            status = ?,
            error = ?
        WHERE id = ?
        """,
        (_utcnow(), activities_upserted, daily_rows_upserted, status, error, run_id),
    )
    conn.commit()


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Upsert a sync_meta key/value pair."""
    conn.execute(
        """
        INSERT INTO sync_meta (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    """Return a sync_meta value or None."""
    row = conn.execute("SELECT value FROM sync_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row["value"])


def earliest_activity_date(conn: sqlite3.Connection) -> str | None:
    """Return the earliest stored activity calendar_date, if any."""
    row = conn.execute(
        """
        SELECT MIN(calendar_date) AS earliest
        FROM activities
        WHERE calendar_date IS NOT NULL
        """
    ).fetchone()
    if row is None or row["earliest"] is None:
        return None
    return str(row["earliest"])


def activity_is_imported(
    conn: sqlite3.Connection,
    activity_id: int,
    *,
    require_detail: bool = False,
) -> bool:
    """Return True when this activity is already stored (optionally with detail+FIT)."""
    row = conn.execute(
        """
        SELECT detail_json, fit_path, fit_analyzed_at
        FROM activities
        WHERE activity_id = ?
        """,
        (activity_id,),
    ).fetchone()
    if row is None:
        return False
    if not require_detail:
        return True
    # Detail sync also downloads/parses FIT; treat incomplete FIT as not imported.
    if row["detail_json"] is None:
        return False
    if row["fit_path"] is None or row["fit_analyzed_at"] is None:
        return False
    return True


def activity_needs_fit_analysis(conn: sqlite3.Connection, activity_id: int) -> bool:
    """Return True when FIT laps have not been parsed into SQLite yet."""
    row = conn.execute(
        "SELECT fit_analyzed_at FROM activities WHERE activity_id = ?",
        (activity_id,),
    ).fetchone()
    return row is None or row["fit_analyzed_at"] is None


def activity_needs_fit_thumbnail(conn: sqlite3.Connection, activity_id: int) -> bool:
    """Return True when a course-shape SVG path has not been stored yet."""
    row = conn.execute(
        "SELECT fit_thumbnail_path FROM activities WHERE activity_id = ?",
        (activity_id,),
    ).fetchone()
    return row is None or row["fit_thumbnail_path"] is None


def list_activities_needing_fit(
    conn: sqlite3.Connection,
    *,
    limit: int | None = None,
) -> list[int]:
    """Return activity IDs that still need FIT download/analysis/thumbnail.

    Newest first. Includes rows missing lap analysis or a stored thumbnail path
    so `sync fits` can backfill course SVGs on older DBs.
    """
    sql = """
        SELECT activity_id
        FROM activities
        WHERE fit_analyzed_at IS NULL
           OR fit_thumbnail_path IS NULL
        ORDER BY start_time_local DESC, activity_id DESC
    """
    params: tuple[Any, ...] = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (int(limit),)
    rows = conn.execute(sql, params).fetchall()
    return [int(row["activity_id"]) for row in rows]


def get_activity_fit_path(conn: sqlite3.Connection, activity_id: int) -> str | None:
    """Return the stored FIT filename for an activity, if any."""
    row = conn.execute(
        "SELECT fit_path FROM activities WHERE activity_id = ?",
        (activity_id,),
    ).fetchone()
    if row is None or row["fit_path"] is None:
        return None
    # Defense in depth: older rows may still hold an absolute path until migrate.
    return _stored_filename(str(row["fit_path"]))


def get_activity_fit_thumbnail_path(
    conn: sqlite3.Connection,
    activity_id: int,
) -> str | None:
    """Return the stored course-shape SVG filename for an activity, if any."""
    row = conn.execute(
        "SELECT fit_thumbnail_path FROM activities WHERE activity_id = ?",
        (activity_id,),
    ).fetchone()
    if row is None or row["fit_thumbnail_path"] is None:
        return None
    return _stored_filename(str(row["fit_thumbnail_path"]))


def set_activity_fit_path(conn: sqlite3.Connection, activity_id: int, fit_path: str) -> None:
    """Persist the FIT filename (basename only) for an activity."""
    # Callers may pass a full path; only the filename is stored.
    conn.execute(
        """
        UPDATE activities
        SET fit_path = ?, synced_at = ?
        WHERE activity_id = ?
        """,
        (_stored_filename(fit_path), _utcnow(), activity_id),
    )


def set_activity_fit_thumbnail_path(
    conn: sqlite3.Connection,
    activity_id: int,
    thumbnail_path: str,
) -> None:
    """Persist the course-shape SVG filename (basename only) for an activity."""
    conn.execute(
        """
        UPDATE activities
        SET fit_thumbnail_path = ?, synced_at = ?
        WHERE activity_id = ?
        """,
        (_stored_filename(thumbnail_path), _utcnow(), activity_id),
    )


def existing_dates(conn: sqlite3.Connection, table: str) -> set[str]:
    """Return calendar_date values already present in a daily metric table."""
    # Whitelist table names to avoid accidental SQL injection via identifiers.
    allowed = {
        "daily_summaries",
        "daily_sleep",
        "daily_hrv",
        "daily_vo2_max",
        "daily_heart_rate",
        "daily_steps",
        "daily_stress",
        "daily_body_battery",
    }
    if table not in allowed:
        raise ValueError(f"Unsupported daily table: {table}")
    rows = conn.execute(f"SELECT DISTINCT calendar_date FROM {table}").fetchall()
    return {str(row["calendar_date"]) for row in rows if row["calendar_date"]}


def _nested(data: dict[str, Any], *keys: str) -> Any:
    """Walk nested dict keys safely."""
    current: Any = data
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _pace_s_per_km(distance_m: float | None, duration_s: float | None) -> float | None:
    """Compute average pace (seconds per km) when distance and duration exist."""
    if not distance_m or distance_m <= 0 or not duration_s or duration_s <= 0:
        return None
    return duration_s / (distance_m / 1000.0)


def upsert_activity_summary(conn: sqlite3.Connection, activity: dict[str, Any]) -> int | None:
    """Upsert one activity search/summary payload; return activity_id."""
    activity_id = activity.get("activityId") or activity.get("activity_id")
    if activity_id is None:
        return None
    activity_id = int(activity_id)

    activity_type = activity.get("activityType") or {}
    if not isinstance(activity_type, dict):
        activity_type = {}
    event_type = activity.get("eventType") or {}
    if not isinstance(event_type, dict):
        event_type = {}

    start_local = activity.get("startTimeLocal")
    calendar_date = (
        activity.get("calendarDate")
        or calendar_date_from_local(start_local if isinstance(start_local, str) else None)
    )
    distance_m = _as_float(activity.get("distance"))
    duration_s = _as_float(activity.get("duration"))

    conn.execute(
        """
        INSERT INTO activities (
            activity_id, activity_name, activity_type, activity_type_key, activity_type_id,
            event_type, start_time_local, start_time_gmt, calendar_date,
            distance_m, duration_s, elapsed_duration_s, moving_duration_s,
            average_speed_mps, max_speed_mps, average_pace_s_per_km,
            average_hr, max_hr, calories, elevation_gain_m, elevation_loss_m,
            average_running_cadence, max_running_cadence,
            aerobic_training_effect, anaerobic_training_effect, training_effect_label,
            vo2_max_value, average_power, max_power, normalized_power,
            steps, average_stride_length_m, location_name, device_id, is_favorite,
            summary_json, synced_at
        ) VALUES (
            ?, ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?
        )
        ON CONFLICT(activity_id) DO UPDATE SET
            activity_name = excluded.activity_name,
            activity_type = excluded.activity_type,
            activity_type_key = excluded.activity_type_key,
            activity_type_id = excluded.activity_type_id,
            event_type = excluded.event_type,
            start_time_local = excluded.start_time_local,
            start_time_gmt = excluded.start_time_gmt,
            calendar_date = excluded.calendar_date,
            distance_m = excluded.distance_m,
            duration_s = excluded.duration_s,
            elapsed_duration_s = excluded.elapsed_duration_s,
            moving_duration_s = excluded.moving_duration_s,
            average_speed_mps = excluded.average_speed_mps,
            max_speed_mps = excluded.max_speed_mps,
            average_pace_s_per_km = excluded.average_pace_s_per_km,
            average_hr = excluded.average_hr,
            max_hr = excluded.max_hr,
            calories = excluded.calories,
            elevation_gain_m = excluded.elevation_gain_m,
            elevation_loss_m = excluded.elevation_loss_m,
            average_running_cadence = excluded.average_running_cadence,
            max_running_cadence = excluded.max_running_cadence,
            aerobic_training_effect = excluded.aerobic_training_effect,
            anaerobic_training_effect = excluded.anaerobic_training_effect,
            training_effect_label = excluded.training_effect_label,
            vo2_max_value = excluded.vo2_max_value,
            average_power = excluded.average_power,
            max_power = excluded.max_power,
            normalized_power = excluded.normalized_power,
            steps = excluded.steps,
            average_stride_length_m = excluded.average_stride_length_m,
            location_name = excluded.location_name,
            device_id = excluded.device_id,
            is_favorite = excluded.is_favorite,
            summary_json = excluded.summary_json,
            synced_at = excluded.synced_at
        """,
        (
            activity_id,
            activity.get("activityName"),
            activity_type.get("typeKey") or activity.get("activityType"),
            activity_type.get("typeKey"),
            _as_int(activity_type.get("typeId")),
            event_type.get("typeKey") if isinstance(event_type, dict) else activity.get("eventType"),
            start_local,
            activity.get("startTimeGMT"),
            calendar_date,
            distance_m,
            duration_s,
            _as_float(activity.get("elapsedDuration")),
            _as_float(activity.get("movingDuration")),
            _as_float(activity.get("averageSpeed")),
            _as_float(activity.get("maxSpeed")),
            _pace_s_per_km(distance_m, duration_s),
            _as_float(activity.get("averageHR")),
            _as_float(activity.get("maxHR")),
            _as_float(activity.get("calories")),
            _as_float(activity.get("elevationGain")),
            _as_float(activity.get("elevationLoss")),
            _as_float(activity.get("averageRunningCadenceInStepsPerMinute")),
            _as_float(activity.get("maxRunningCadenceInStepsPerMinute")),
            _as_float(activity.get("aerobicTrainingEffect")),
            _as_float(activity.get("anaerobicTrainingEffect")),
            activity.get("trainingEffectLabel"),
            _as_float(activity.get("vO2MaxValue") or activity.get("vo2MaxValue")),
            _as_float(activity.get("avgPower") or activity.get("averagePower")),
            _as_float(activity.get("maxPower")),
            _as_float(activity.get("normPower") or activity.get("normalizedPower")),
            _as_int(activity.get("steps")),
            _as_float(activity.get("avgStrideLength")),
            activity.get("locationName"),
            _as_int(activity.get("deviceId")),
            1 if activity.get("favorite") else 0,
            json.dumps(activity, ensure_ascii=False),
            _utcnow(),
        ),
    )
    return activity_id


def upsert_activity_detail(conn: sqlite3.Connection, detail: dict[str, Any]) -> None:
    """Store full activity detail JSON.

    Executed splits come from FIT (`activity_fit_laps`), not from
    `splitSummaries` on this payload (those are type aggregates only).
    """
    summary = detail.get("summaryDTO") if isinstance(detail.get("summaryDTO"), dict) else detail
    activity_id = (
        detail.get("activityId")
        or _nested(detail, "activityId")
        or (summary.get("activityId") if isinstance(summary, dict) else None)
    )
    if activity_id is None:
        return
    activity_id = int(activity_id)

    # Keep denormalized columns fresh when detail includes a richer summaryDTO.
    if isinstance(summary, dict) and summary.get("activityId"):
        upsert_activity_summary(conn, {**summary, "activityId": activity_id})

    conn.execute(
        """
        UPDATE activities
        SET detail_json = ?, synced_at = ?
        WHERE activity_id = ?
        """,
        (json.dumps(detail, ensure_ascii=False), _utcnow(), activity_id),
    )


def replace_activity_fit_laps(
    conn: sqlite3.Connection,
    activity_id: int,
    laps: list[dict[str, Any]],
) -> None:
    """Replace FIT-derived lap rows and mark the activity as analyzed."""
    conn.execute("DELETE FROM activity_fit_laps WHERE activity_id = ?", (activity_id,))
    for lap in laps:
        conn.execute(
            """
            INSERT INTO activity_fit_laps (
                activity_id, lap_index, distance_m, duration_s, average_speed_mps,
                average_pace_s_per_km, average_hr, max_hr, average_cadence,
                elevation_gain_m, elevation_loss_m, intensity, lap_trigger,
                wkt_step_index, start_time, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                activity_id,
                int(lap["lap_index"]),
                lap.get("distance_m"),
                lap.get("duration_s"),
                lap.get("average_speed_mps"),
                lap.get("average_pace_s_per_km"),
                lap.get("average_hr"),
                lap.get("max_hr"),
                lap.get("average_cadence"),
                lap.get("elevation_gain_m"),
                lap.get("elevation_loss_m"),
                lap.get("intensity"),
                lap.get("lap_trigger"),
                lap.get("wkt_step_index"),
                lap.get("start_time"),
                json.dumps(lap.get("raw") or lap, ensure_ascii=False, default=str),
            ),
        )
    conn.execute(
        """
        UPDATE activities
        SET fit_analyzed_at = ?, synced_at = ?
        WHERE activity_id = ?
        """,
        (_utcnow(), _utcnow(), activity_id),
    )


def replace_activity_workouts(
    conn: sqlite3.Connection,
    activity_id: int,
    workouts: list[dict[str, Any]],
) -> None:
    """Replace structured workout plan rows for an activity (may be empty)."""
    # Delete steps first so FK order stays valid on older SQLite builds.
    conn.execute(
        "DELETE FROM activity_workout_steps WHERE activity_id = ?",
        (activity_id,),
    )
    conn.execute(
        "DELETE FROM activity_workouts WHERE activity_id = ?",
        (activity_id,),
    )
    for workout_index, workout in enumerate(workouts):
        if not isinstance(workout, dict):
            continue
        index = _as_int(workout.get("index"))
        if index is None:
            index = workout_index
        conn.execute(
            """
            INSERT INTO activity_workouts (
                activity_id, workout_index, workout_name, sport, manufacturer,
                workout_phrase, time_created, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                activity_id,
                index,
                workout.get("workoutName"),
                workout.get("sport"),
                workout.get("manufacturer"),
                workout.get("workoutPhrase"),
                workout.get("timeCreated"),
                json.dumps(workout, ensure_ascii=False, default=str),
            ),
        )
        steps = workout.get("steps") or []
        if not isinstance(steps, list):
            continue
        for step_pos, step in enumerate(steps):
            if not isinstance(step, dict):
                continue
            step_index = _as_int(step.get("stepIndex"))
            if step_index is None:
                step_index = step_pos
            conn.execute(
                """
                INSERT INTO activity_workout_steps (
                    activity_id, workout_index, step_index, name, intensity,
                    duration_type, duration_value, target_type, target_value,
                    target_value_low, target_value_high, notes, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    activity_id,
                    index,
                    step_index,
                    step.get("name"),
                    step.get("intensity"),
                    step.get("durationType"),
                    _as_float(step.get("durationValue")),
                    step.get("targetType"),
                    _as_float(step.get("targetValue")),
                    _as_float(step.get("targetValueLow")),
                    _as_float(step.get("targetValueHigh")),
                    step.get("notes"),
                    json.dumps(step, ensure_ascii=False, default=str),
                ),
            )


def upsert_daily_summary(conn: sqlite3.Connection, item: dict[str, Any]) -> None:
    """Upsert one daily wellness summary row."""
    calendar_date = _extract_calendar_date(item)
    if not calendar_date:
        return

    # V2 summaries nest metrics under typed objects; fall back to flat keys.
    steps = _nested(item, "movement", "totalSteps") or item.get("totalSteps")
    distance = _nested(item, "movement", "totalDistance") or item.get("totalDistance")
    calories = item.get("calories") if isinstance(item.get("calories"), dict) else {}
    heart = item.get("heartRate") if isinstance(item.get("heartRate"), dict) else {}
    stress = item.get("stress") if isinstance(item.get("stress"), dict) else {}
    body_battery = item.get("bodyBattery") if isinstance(item.get("bodyBattery"), dict) else {}
    intensity = (
        item.get("intensityMinutes") if isinstance(item.get("intensityMinutes"), dict) else {}
    )
    movement = item.get("movement") if isinstance(item.get("movement"), dict) else {}

    conn.execute(
        """
        INSERT INTO daily_summaries (
            calendar_date, total_steps, total_distance_m,
            highly_active_seconds, active_seconds, sedentary_seconds, sleeping_seconds,
            calories_total, calories_active, calories_bmr,
            resting_hr, min_hr, max_hr, average_stress,
            body_battery_highest, body_battery_lowest,
            intensity_minutes_moderate, intensity_minutes_vigorous, floors_climbed,
            raw_json, synced_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(calendar_date) DO UPDATE SET
            total_steps = excluded.total_steps,
            total_distance_m = excluded.total_distance_m,
            highly_active_seconds = excluded.highly_active_seconds,
            active_seconds = excluded.active_seconds,
            sedentary_seconds = excluded.sedentary_seconds,
            sleeping_seconds = excluded.sleeping_seconds,
            calories_total = excluded.calories_total,
            calories_active = excluded.calories_active,
            calories_bmr = excluded.calories_bmr,
            resting_hr = excluded.resting_hr,
            min_hr = excluded.min_hr,
            max_hr = excluded.max_hr,
            average_stress = excluded.average_stress,
            body_battery_highest = excluded.body_battery_highest,
            body_battery_lowest = excluded.body_battery_lowest,
            intensity_minutes_moderate = excluded.intensity_minutes_moderate,
            intensity_minutes_vigorous = excluded.intensity_minutes_vigorous,
            floors_climbed = excluded.floors_climbed,
            raw_json = excluded.raw_json,
            synced_at = excluded.synced_at
        """,
        (
            calendar_date,
            _as_int(steps),
            _as_float(distance),
            _as_int(movement.get("highlyActiveSeconds") or item.get("highlyActiveSeconds")),
            _as_int(movement.get("activeSeconds") or item.get("activeSeconds")),
            _as_int(movement.get("sedentarySeconds") or item.get("sedentarySeconds")),
            _as_int(movement.get("sleepingSeconds") or item.get("sleepingSeconds")),
            _as_float(calories.get("totalKilocalories") or item.get("totalKilocalories")),
            _as_float(calories.get("activeKilocalories") or item.get("activeKilocalories")),
            _as_float(calories.get("bmrKilocalories") or item.get("bmrKilocalories")),
            _as_float(heart.get("restingHeartRate") or item.get("restingHeartRate")),
            _as_float(heart.get("minHeartRate") or item.get("minHeartRate")),
            _as_float(heart.get("maxHeartRate") or item.get("maxHeartRate")),
            _as_float(stress.get("averageStressLevel") or item.get("averageStressLevel")),
            _as_int(body_battery.get("highest") or item.get("bodyBatteryHighestValue")),
            _as_int(body_battery.get("lowest") or item.get("bodyBatteryLowestValue")),
            _as_int(intensity.get("moderate") or item.get("moderateIntensityMinutes")),
            _as_int(intensity.get("vigorous") or item.get("vigorousIntensityMinutes")),
            _as_int(movement.get("floorsAscended") or item.get("floorsAscended")),
            json.dumps(item, ensure_ascii=False),
            _utcnow(),
        ),
    )


def upsert_daily_sleep(conn: sqlite3.Connection, payload: dict[str, Any]) -> None:
    """Upsert sleep for one night (calendar date = wake morning)."""
    dto = payload.get("dailySleepDTO") if isinstance(payload.get("dailySleepDTO"), dict) else payload
    calendar_date = (
        dto.get("calendarDate")
        or payload.get("calendarDate")
        or _extract_calendar_date(payload)
    )
    if not calendar_date:
        return

    scores = dto.get("sleepScores") if isinstance(dto.get("sleepScores"), dict) else {}
    overall = scores.get("overall") if isinstance(scores.get("overall"), dict) else {}

    conn.execute(
        """
        INSERT INTO daily_sleep (
            calendar_date, sleep_score, total_sleep_s, deep_sleep_s, light_sleep_s,
            rem_sleep_s, awake_s, avg_sleep_stress, avg_respiration, avg_spo2,
            raw_json, synced_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(calendar_date) DO UPDATE SET
            sleep_score = excluded.sleep_score,
            total_sleep_s = excluded.total_sleep_s,
            deep_sleep_s = excluded.deep_sleep_s,
            light_sleep_s = excluded.light_sleep_s,
            rem_sleep_s = excluded.rem_sleep_s,
            awake_s = excluded.awake_s,
            avg_sleep_stress = excluded.avg_sleep_stress,
            avg_respiration = excluded.avg_respiration,
            avg_spo2 = excluded.avg_spo2,
            raw_json = excluded.raw_json,
            synced_at = excluded.synced_at
        """,
        (
            calendar_date,
            _as_int(overall.get("value") or dto.get("sleepScore")),
            _as_int(dto.get("sleepTimeSeconds")),
            _as_int(dto.get("deepSleepSeconds")),
            _as_int(dto.get("lightSleepSeconds")),
            _as_int(dto.get("remSleepSeconds")),
            _as_int(dto.get("awakeSleepSeconds")),
            _as_float(dto.get("avgSleepStress")),
            _as_float(dto.get("averageRespirationValue") or dto.get("avgWakingRespirationValue")),
            _as_float(dto.get("averageSpO2Value")),
            json.dumps(payload, ensure_ascii=False),
            _utcnow(),
        ),
    )


def upsert_daily_hrv(conn: sqlite3.Connection, payload: dict[str, Any]) -> None:
    """Upsert one HRV daily summary payload."""
    summary = (
        payload.get("hrvSummary")
        if isinstance(payload.get("hrvSummary"), dict)
        else payload
    )
    calendar_date = summary.get("calendarDate") or payload.get("calendarDate")
    if not calendar_date:
        return
    baseline = summary.get("baseline") if isinstance(summary.get("baseline"), dict) else {}

    conn.execute(
        """
        INSERT INTO daily_hrv (
            calendar_date, weekly_avg, last_night_avg, last_night_5min_high,
            status, balanced_low, balanced_upper, raw_json, synced_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(calendar_date) DO UPDATE SET
            weekly_avg = excluded.weekly_avg,
            last_night_avg = excluded.last_night_avg,
            last_night_5min_high = excluded.last_night_5min_high,
            status = excluded.status,
            balanced_low = excluded.balanced_low,
            balanced_upper = excluded.balanced_upper,
            raw_json = excluded.raw_json,
            synced_at = excluded.synced_at
        """,
        (
            calendar_date,
            _as_float(summary.get("weeklyAvg")),
            _as_float(summary.get("lastNightAvg")),
            _as_float(summary.get("lastNight5MinHigh")),
            summary.get("status"),
            _as_float(baseline.get("balancedLow") or baseline.get("lowUpper")),
            _as_float(baseline.get("balancedUpper") or baseline.get("upperLow")),
            json.dumps(payload, ensure_ascii=False),
            _utcnow(),
        ),
    )


def normalize_vo2_max_items(payload: Any) -> list[dict[str, Any]]:
    """Flatten maxmet daily payloads into one dict per sport/day.

    Garmin returns either flat day objects or nested `{generic, cycling}` wrappers
    where the metrics live under the non-null sport block.
    """
    if payload is None:
        return []
    raw_items: list[Any]
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        # MCP / some gateways wrap the list; Personal API usually returns a bare list.
        nested_list = payload.get("results") or payload.get("maxMetData") or payload.get("data")
        raw_items = nested_list if isinstance(nested_list, list) else [payload]
    else:
        return []

    flattened: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        # Nested maxmet shape: extract each non-null sport block.
        nested_blocks = [
            block
            for key in ("generic", "cycling", "running", "swimming")
            if isinstance((block := item.get(key)), dict)
        ]
        if nested_blocks:
            flattened.extend(nested_blocks)
            continue
        flattened.append(item)
    return flattened


def upsert_daily_vo2_max(conn: sqlite3.Connection, item: dict[str, Any]) -> None:
    """Upsert one VO2 max daily metric row (RUNNING-focused)."""
    # Accept either a flat sport block or a still-nested maxmet wrapper.
    candidates = normalize_vo2_max_items(item) if (
        "generic" in item or "cycling" in item
    ) else [item]
    for row in candidates:
        calendar_date = row.get("calendarDate") or _extract_calendar_date(row)
        if not calendar_date:
            continue
        # Prefer API sport casing (RUNNING); keep a stable default for older shapes.
        sport = str(row.get("sport") or row.get("activityType") or "RUNNING").upper()
        vo2 = (
            _nested(row, "vo2Max", "value")
            or row.get("vo2MaxPreciseValue")
            or row.get("vo2MaxValue")
            or row.get("vo2Max")
        )
        fitness_age = (
            _nested(row, "vo2Max", "fitnessAge")
            or row.get("fitnessAge")
        )
        conn.execute(
            """
            INSERT INTO daily_vo2_max (
                calendar_date, sport, vo2_max, fitness_age, raw_json, synced_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(calendar_date, sport) DO UPDATE SET
                vo2_max = excluded.vo2_max,
                fitness_age = excluded.fitness_age,
                raw_json = excluded.raw_json,
                synced_at = excluded.synced_at
            """,
            (
                calendar_date,
                sport,
                _as_float(vo2),
                _as_float(fitness_age),
                json.dumps(row, ensure_ascii=False),
                _utcnow(),
            ),
        )


def upsert_daily_heart_rate(conn: sqlite3.Connection, item: dict[str, Any]) -> None:
    """Upsert one dailyHeartRate payload (min / max / resting)."""
    calendar_date = item.get("calendarDate") or _extract_calendar_date(item)
    if not calendar_date:
        return
    conn.execute(
        """
        INSERT INTO daily_heart_rate (
            calendar_date, min_hr, max_hr, resting_hr,
            last_seven_days_avg_resting_hr, raw_json, synced_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(calendar_date) DO UPDATE SET
            min_hr = excluded.min_hr,
            max_hr = excluded.max_hr,
            resting_hr = excluded.resting_hr,
            last_seven_days_avg_resting_hr = excluded.last_seven_days_avg_resting_hr,
            raw_json = excluded.raw_json,
            synced_at = excluded.synced_at
        """,
        (
            calendar_date,
            _as_float(item.get("minHeartRate")),
            _as_float(item.get("maxHeartRate")),
            _as_float(item.get("restingHeartRate")),
            _as_float(item.get("lastSevenDaysAvgRestingHeartRate")),
            json.dumps(item, ensure_ascii=False),
            _utcnow(),
        ),
    )


def upsert_heart_rate_zones(
    conn: sqlite3.Connection,
    item: dict[str, Any],
    *,
    sports: set[str] | None = None,
) -> bool:
    """Upsert one heart-rate zone profile when its sport is allowed.

    Returns True when a row was written. Default filter keeps RUNNING only.
    """
    allowed = {s.upper() for s in sports} if sports is not None else {"RUNNING"}
    sport = str(item.get("sport") or "").upper()
    if not sport or sport not in allowed:
        return False
    conn.execute(
        """
        INSERT INTO heart_rate_zones (
            sport, training_method, resting_hr_used, max_hr_used,
            lactate_threshold_hr_used,
            zone1_floor, zone2_floor, zone3_floor, zone4_floor, zone5_floor,
            resting_hr_auto_update_used, raw_json, synced_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(sport) DO UPDATE SET
            training_method = excluded.training_method,
            resting_hr_used = excluded.resting_hr_used,
            max_hr_used = excluded.max_hr_used,
            lactate_threshold_hr_used = excluded.lactate_threshold_hr_used,
            zone1_floor = excluded.zone1_floor,
            zone2_floor = excluded.zone2_floor,
            zone3_floor = excluded.zone3_floor,
            zone4_floor = excluded.zone4_floor,
            zone5_floor = excluded.zone5_floor,
            resting_hr_auto_update_used = excluded.resting_hr_auto_update_used,
            raw_json = excluded.raw_json,
            synced_at = excluded.synced_at
        """,
        (
            sport,
            item.get("trainingMethod"),
            _as_float(item.get("restingHeartRateUsed")),
            _as_float(item.get("maxHeartRateUsed")),
            _as_float(item.get("lactateThresholdHeartRateUsed")),
            _as_float(item.get("zone1Floor")),
            _as_float(item.get("zone2Floor")),
            _as_float(item.get("zone3Floor")),
            _as_float(item.get("zone4Floor")),
            _as_float(item.get("zone5Floor")),
            1 if item.get("restingHrAutoUpdateUsed") else 0,
            json.dumps(item, ensure_ascii=False),
            _utcnow(),
        ),
    )
    return True


def upsert_daily_steps(conn: sqlite3.Connection, item: dict[str, Any]) -> None:
    """Upsert one daily steps stat row."""
    calendar_date = item.get("calendarDate") or _extract_calendar_date(item)
    if not calendar_date:
        return
    conn.execute(
        """
        INSERT INTO daily_steps (
            calendar_date, total_steps, step_goal, total_distance_m, raw_json, synced_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(calendar_date) DO UPDATE SET
            total_steps = excluded.total_steps,
            step_goal = excluded.step_goal,
            total_distance_m = excluded.total_distance_m,
            raw_json = excluded.raw_json,
            synced_at = excluded.synced_at
        """,
        (
            calendar_date,
            _as_int(item.get("totalSteps") or item.get("steps")),
            _as_int(item.get("stepGoal") or item.get("goal")),
            _as_float(item.get("totalDistance") or item.get("distance")),
            json.dumps(item, ensure_ascii=False),
            _utcnow(),
        ),
    )


def upsert_daily_stress(conn: sqlite3.Connection, item: dict[str, Any]) -> None:
    """Upsert one daily stress stat row."""
    calendar_date = item.get("calendarDate") or _extract_calendar_date(item)
    if not calendar_date:
        return
    values = item.get("values") if isinstance(item.get("values"), dict) else {}
    conn.execute(
        """
        INSERT INTO daily_stress (
            calendar_date, overall_stress_level,
            rest_stress_duration_s, low_stress_duration_s,
            medium_stress_duration_s, high_stress_duration_s,
            raw_json, synced_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(calendar_date) DO UPDATE SET
            overall_stress_level = excluded.overall_stress_level,
            rest_stress_duration_s = excluded.rest_stress_duration_s,
            low_stress_duration_s = excluded.low_stress_duration_s,
            medium_stress_duration_s = excluded.medium_stress_duration_s,
            high_stress_duration_s = excluded.high_stress_duration_s,
            raw_json = excluded.raw_json,
            synced_at = excluded.synced_at
        """,
        (
            calendar_date,
            _as_int(item.get("overallStressLevel") or values.get("overallStressLevel")),
            _as_int(item.get("restStressDuration") or values.get("restStressDuration")),
            _as_int(item.get("lowStressDuration") or values.get("lowStressDuration")),
            _as_int(item.get("mediumStressDuration") or values.get("mediumStressDuration")),
            _as_int(item.get("highStressDuration") or values.get("highStressDuration")),
            json.dumps(item, ensure_ascii=False),
            _utcnow(),
        ),
    )


def upsert_daily_body_battery(conn: sqlite3.Connection, item: dict[str, Any]) -> None:
    """Upsert one Body Battery daily report."""
    calendar_date = item.get("date") or item.get("calendarDate") or _extract_calendar_date(item)
    if not calendar_date:
        return
    conn.execute(
        """
        INSERT INTO daily_body_battery (
            calendar_date, charged, drained, highest, lowest, raw_json, synced_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(calendar_date) DO UPDATE SET
            charged = excluded.charged,
            drained = excluded.drained,
            highest = excluded.highest,
            lowest = excluded.lowest,
            raw_json = excluded.raw_json,
            synced_at = excluded.synced_at
        """,
        (
            calendar_date,
            _as_int(item.get("charged")),
            _as_int(item.get("drained")),
            _as_int(item.get("highestBodyBatteryValue") or item.get("highest")),
            _as_int(item.get("lowestBodyBatteryValue") or item.get("lowest")),
            json.dumps(item, ensure_ascii=False),
            _utcnow(),
        ),
    )


def _extract_calendar_date(item: dict[str, Any]) -> str | None:
    """Best-effort calendar date extraction across Garmin payload shapes."""
    for key in ("calendarDate", "date", "day", "summaryDate"):
        value = item.get(key)
        if isinstance(value, str) and len(value) >= 10:
            return value[:10]
    start_local = item.get("startTimeLocal") or item.get("startTimestampLocal")
    if isinstance(start_local, str):
        return calendar_date_from_local(start_local)
    return None


def _as_float(value: Any) -> float | None:
    """Convert numeric-ish values to float, else None."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int | None:
    """Convert numeric-ish values to int, else None."""
    number = _as_float(value)
    if number is None:
        return None
    return int(number)
