"""Unit tests for daily heart rate, HR zones, and VO2 max persistence."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from garmin_data import db


def _conn(tmp_path: Path) -> sqlite3.Connection:
    """Open an initialized in-memory-style temp SQLite database."""
    path = tmp_path / "test.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    db.init_db(conn)
    return conn


def test_normalize_vo2_max_items_flattens_nested_generic() -> None:
    """maxmet daily rows nest RUNNING data under generic."""
    payload = [
        {
            "generic": {
                "calendarDate": "2026-03-01",
                "vo2MaxPreciseValue": 58.2,
                "vo2MaxValue": 58.0,
                "sport": "RUNNING",
                "subSport": "GENERIC",
            },
            "cycling": None,
        }
    ]
    items = db.normalize_vo2_max_items(payload)
    assert len(items) == 1
    assert items[0]["calendarDate"] == "2026-03-01"
    assert items[0]["sport"] == "RUNNING"
    assert items[0]["vo2MaxValue"] == 58.0


def test_upsert_daily_vo2_max_stores_running(tmp_path: Path) -> None:
    """Nested VO2 payloads persist calendar_date / sport / vo2_max."""
    conn = _conn(tmp_path)
    db.upsert_daily_vo2_max(
        conn,
        {
            "generic": {
                "calendarDate": "2026-03-01",
                "vo2MaxPreciseValue": 58.2,
                "vo2MaxValue": 58.0,
                "sport": "RUNNING",
            },
            "cycling": None,
        },
    )
    row = conn.execute("SELECT * FROM daily_vo2_max").fetchone()
    assert row is not None
    assert row["calendar_date"] == "2026-03-01"
    assert row["sport"] == "RUNNING"
    assert row["vo2_max"] == 58.2
    conn.close()


def test_upsert_daily_heart_rate(tmp_path: Path) -> None:
    """dailyHeartRate min/max/resting land in daily_heart_rate."""
    conn = _conn(tmp_path)
    db.upsert_daily_heart_rate(
        conn,
        {
            "calendarDate": "2026-03-07",
            "minHeartRate": 38,
            "maxHeartRate": 172,
            "restingHeartRate": 41,
            "lastSevenDaysAvgRestingHeartRate": 42,
        },
    )
    row = conn.execute("SELECT * FROM daily_heart_rate").fetchone()
    assert row is not None
    assert row["calendar_date"] == "2026-03-07"
    assert row["min_hr"] == 38
    assert row["max_hr"] == 172
    assert row["resting_hr"] == 41
    assert row["last_seven_days_avg_resting_hr"] == 42
    conn.close()


def test_upsert_heart_rate_zones_keeps_running_only(tmp_path: Path) -> None:
    """Only RUNNING zone profiles are written by default."""
    conn = _conn(tmp_path)
    default_written = db.upsert_heart_rate_zones(
        conn,
        {
            "sport": "DEFAULT",
            "trainingMethod": "LACTATE_THRESHOLD",
            "zone1Floor": 112,
            "zone5Floor": 170,
            "maxHeartRateUsed": 187,
            "restingHeartRateUsed": 43,
            "lactateThresholdHeartRateUsed": 173,
            "restingHrAutoUpdateUsed": True,
        },
    )
    running_written = db.upsert_heart_rate_zones(
        conn,
        {
            "sport": "RUNNING",
            "trainingMethod": "LACTATE_THRESHOLD",
            "zone1Floor": 114,
            "zone2Floor": 138,
            "zone3Floor": 155,
            "zone4Floor": 165,
            "zone5Floor": 174,
            "maxHeartRateUsed": 187,
            "restingHeartRateUsed": 43,
            "lactateThresholdHeartRateUsed": 174,
            "restingHrAutoUpdateUsed": False,
        },
    )
    assert default_written is False
    assert running_written is True
    rows = conn.execute("SELECT sport, zone1_floor, zone5_floor FROM heart_rate_zones").fetchall()
    assert len(rows) == 1
    assert rows[0]["sport"] == "RUNNING"
    assert rows[0]["zone1_floor"] == 114
    assert rows[0]["zone5_floor"] == 174
    conn.close()
