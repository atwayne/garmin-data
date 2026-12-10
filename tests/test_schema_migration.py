"""Tests for SQLite schema init and legacy migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from garmin_data import db


def _table_names(conn: sqlite3.Connection) -> set[str]:
    """Return user table names present in the connection."""
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {str(row[0] if not isinstance(row, sqlite3.Row) else row["name"]) for row in rows}


def test_init_db_does_not_create_activity_splits(tmp_path: Path) -> None:
    """Fresh databases must not include the removed activity_splits table."""
    path = tmp_path / "fresh.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    db.init_db(conn)

    names = _table_names(conn)
    assert "activity_splits" not in names
    assert "activity_fit_laps" in names
    conn.close()


def test_init_db_drops_legacy_activity_splits(tmp_path: Path) -> None:
    """Opening an older DB drops leftover activity_splits rows/table."""
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    # Simulate a pre-removal schema that still has the deprecated table.
    # Include columns referenced by SCHEMA_SQL indexes so CREATE INDEX IF NOT EXISTS succeeds.
    conn.executescript(
        """
        CREATE TABLE activities (
            activity_id INTEGER PRIMARY KEY,
            calendar_date TEXT,
            activity_type_key TEXT,
            start_time_local TEXT,
            summary_json TEXT NOT NULL DEFAULT '{}',
            synced_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE activity_splits (
            activity_id INTEGER NOT NULL,
            split_index INTEGER NOT NULL,
            raw_json TEXT NOT NULL,
            PRIMARY KEY (activity_id, split_index),
            FOREIGN KEY (activity_id) REFERENCES activities(activity_id) ON DELETE CASCADE
        );
        INSERT INTO activities (activity_id) VALUES (1);
        INSERT INTO activity_splits (activity_id, split_index, raw_json)
        VALUES (1, 0, '{}');
        """
    )
    conn.commit()
    assert "activity_splits" in _table_names(conn)

    db.init_db(conn)

    names = _table_names(conn)
    assert "activity_splits" not in names
    assert "activity_fit_laps" in names
    conn.close()
