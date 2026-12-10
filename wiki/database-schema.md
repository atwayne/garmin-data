# Database schema notes (for garmin-report)

This wiki tracks SQLite schema changes in `garmin-data` so `../garmin-report` can consume new fields safely.

Default DB path comes from `GARMIN_DB_PATH`. FIT files default to `~/OneDrive/marathon/garmin-data/fits/` (`GARMIN_FITS_DIR`). Course-shape thumbnails default to `~/OneDrive/marathon/garmin-data/fit_thumbnails/` (`GARMIN_FIT_THUMBNAILS_DIR`). Columns `fit_path` / `fit_thumbnail_path` store **filenames only**; join with those roots for the full path.

## 2026-12-10 — Drop deprecated `activity_splits`

### Why

`activity_splits` only held Personal API `splitSummaries` type aggregates. Executed splits live in `activity_fit_laps`; the prescribed plan lives in `activity_workout_steps`. Keeping the empty/legacy table around confused consumers.

### Migration

`init_db` no longer creates `activity_splits`. Existing databases drop it on open via `DROP TABLE IF EXISTS activity_splits`. No data rewrite is needed — prefer FIT laps for pace charts.

---

## 2026-12-09 — Daily heart rate, RUNNING HR zones, VO₂ max fix

### Why

Personal API endpoints for daily heart rate, heart-rate zones, and maxmet VO₂ max are now part of the sync flow. Older VO₂ upserts skipped rows because Garmin nests metrics under `{generic, cycling}` without a top-level `calendarDate`.

### New table: `daily_heart_rate`

From `GET /wellness-service/wellness/dailyHeartRate` (one request per day).

| Column | Type | Meaning |
| --- | --- | --- |
| `calendar_date` | TEXT PK | Local calendar day |
| `min_hr` / `max_hr` | REAL | Day min/max bpm (may be null) |
| `resting_hr` | REAL | Resting bpm |
| `last_seven_days_avg_resting_hr` | REAL | 7-day resting average |
| `raw_json` | TEXT | Full API payload |
| `synced_at` | TEXT | ISO UTC |

### New table: `heart_rate_zones`

From `GET /biometric-service/heartRateZones/v2`. Sync keeps **RUNNING** only (one row, overwritten each sync).

| Column | Type | Meaning |
| --- | --- | --- |
| `sport` | TEXT PK | `RUNNING` |
| `training_method` | TEXT | e.g. `LACTATE_THRESHOLD` |
| `resting_hr_used` / `max_hr_used` / `lactate_threshold_hr_used` | REAL | Inputs used to build zones |
| `zone1_floor` … `zone5_floor` | REAL | Zone floor bpm |
| `resting_hr_auto_update_used` | INTEGER | 0/1 |
| `raw_json` / `synced_at` | TEXT | Full zone object + sync time |

### `daily_vo2_max` — payload fix

Still keyed by `(calendar_date, sport)`. Sync requests `sport=RUNNING`, flattens nested maxmet blocks, and stores `sport='RUNNING'`. Prefer `vo2MaxPreciseValue` when present.

```sql
SELECT calendar_date, vo2_max, sport
FROM daily_vo2_max
WHERE sport = 'RUNNING'
ORDER BY calendar_date;

SELECT min_hr, max_hr, resting_hr
FROM daily_heart_rate
WHERE calendar_date = ?;

SELECT zone1_floor, zone2_floor, zone3_floor, zone4_floor, zone5_floor,
       lactate_threshold_hr_used, max_hr_used
FROM heart_rate_zones
WHERE sport = 'RUNNING';
```

Re-sync a date range (or `sync all`) to backfill `daily_heart_rate` / fix empty `daily_vo2_max`. HR zones refresh on every sync that pulls daily metrics.

---

## 2026-12-08 — Filename-only FIT / thumbnail paths

### Why

Absolute paths break when the data root moves. Store `{activity_id}.fit` / `{activity_id}.svg` in SQLite and resolve against `GARMIN_FITS_DIR` / `GARMIN_FIT_THUMBNAILS_DIR` at read time. Opening the DB runs a one-shot rewrite of any absolute values still in those columns.

### Consumer join

```text
full_fit = GARMIN_FITS_DIR / activities.fit_path
full_thumb = GARMIN_FIT_THUMBNAILS_DIR / activities.fit_thumbnail_path
```

## 2026-12-07 — FIT course-shape thumbnails

### Why

Activity list UIs need a compact course silhouette without map tiles. After a FIT is on disk, GPS `record` points are projected into a square SVG (shape only). The SVG uses a transparent background and `prefers-color-scheme` stroke colors so the same file works in light and dark themes when shown as `<img>`.

### `activities` — new column

| Column | Type | Meaning |
| --- | --- | --- |
| `fit_thumbnail_path` | TEXT | Filename only (`{activity_id}.svg`); join with `GARMIN_FIT_THUMBNAILS_DIR`; `NULL` = not generated yet |

### On-disk layout

| Artifact | Default path |
| --- | --- |
| FIT | `~/OneDrive/marathon/garmin-data/fits/{activity_id}.fit` |
| Thumbnail SVG | `~/OneDrive/marathon/garmin-data/fit_thumbnails/{activity_id}.svg` |

Indoor / no-GPS activities still get a small placeholder SVG so the path can be set and backfill can complete.

### Sync behavior

1. Download FIT (if missing) → store `fit_path`
2. Generate course SVG when `fit_thumbnail_path` is null → store `fit_thumbnail_path`
3. Parse laps when `fit_analyzed_at` is null → `activity_fit_laps`

`sync fits` pending rows are activities where `fit_analyzed_at IS NULL OR fit_thumbnail_path IS NULL`.

### Suggested garmin-report query

```sql
SELECT fit_path, fit_thumbnail_path, fit_analyzed_at
FROM activities
WHERE activity_id = ?;
```

UI tip: resolve `GARMIN_FIT_THUMBNAILS_DIR / fit_thumbnail_path` for `<img src>` (or inline the SVG). For forced app themes that ignore OS `prefers-color-scheme`, prefer inlining and overriding `.course { stroke: … }`.

### Migrating an existing DB

```bash
uv run sync fits
# or in batches:
uv run sync fits --limit 50
```

Re-run until `still_pending=0`. Already-analyzed activities missing only the SVG are included.

---

## 2026-12-07 — FIT laps + workout plan

### Why

Personal API `get_activity` only exposes `splitSummaries`: aggregates by split type (`INTERVAL_ACTIVE`, `INTERVAL_RECOVERY`, …), not individual executed laps. Real laps come from the downloaded FIT file. Workout prescription comes from `get_activity_workouts`.

### `activities` — new columns

| Column | Type | Meaning |
| --- | --- | --- |
| `fit_path` | TEXT | Filename only (`{activity_id}.fit`); join with `GARMIN_FITS_DIR` for the full path |
| `fit_analyzed_at` | TEXT | ISO UTC timestamp when FIT laps were parsed into SQLite; `NULL` = not analyzed yet |

Existing columns unchanged (`summary_json`, `detail_json`, …). `detail_json` may still contain `splitSummaries`; do **not** use those for pace charts.

### New table: `activity_fit_laps`

Executed laps from FIT analysis (one row per FIT `lap` message).

| Column | Type | Meaning |
| --- | --- | --- |
| `activity_id` | INTEGER | FK → `activities` |
| `lap_index` | INTEGER | 0-based order in the FIT |
| `distance_m` | REAL | meters |
| `duration_s` | REAL | timer seconds |
| `average_speed_mps` | REAL | m/s (derived from distance/time when FIT omits speed) |
| `average_pace_s_per_km` | REAL | seconds per km |
| `average_hr` / `max_hr` | REAL | bpm |
| `average_cadence` | REAL | steps/min (normalized) |
| `elevation_gain_m` / `elevation_loss_m` | REAL | meters |
| `intensity` | TEXT | `warmup` / `interval` / `recovery` / `cooldown` / `active` / `rest` / … |
| `lap_trigger` | TEXT | e.g. `distance`, `time`, `session_end` |
| `wkt_step_index` | INTEGER | index into the structured workout step, when present |
| `start_time` | TEXT | lap start |
| `raw_json` | TEXT | full FIT lap field map |

Primary key: `(activity_id, lap_index)`.

**Note:** Auto-lap at 1 km often chops workout steps, so multiple FIT laps can share one `wkt_step_index`. For plan-vs-execution UI, group consecutive laps with the same `(intensity, wkt_step_index)`.

### New table: `activity_workouts`

Workout plan header(s) attached to an activity (`[]` when the activity was not started from a workout).

| Column | Type | Meaning |
| --- | --- | --- |
| `activity_id` | INTEGER | FK → `activities` |
| `workout_index` | INTEGER | usually `0` |
| `workout_name` | TEXT | e.g. `Tempo` |
| `sport` | TEXT | e.g. `RUNNING` |
| `manufacturer` | TEXT | e.g. `GARMIN` |
| `workout_phrase` | TEXT | e.g. `TEMPO` |
| `time_created` | TEXT | plan created time |
| `raw_json` | TEXT | full workout object |

Primary key: `(activity_id, workout_index)`.

### New table: `activity_workout_steps`

Prescribed steps for plan-vs-execution comparison.

| Column | Type | Meaning |
| --- | --- | --- |
| `activity_id` | INTEGER | |
| `workout_index` | INTEGER | |
| `step_index` | INTEGER | |
| `name` | TEXT | optional step name |
| `intensity` | TEXT | `WARMUP`, `INTERVAL`, `RECOVERY`, `ACTIVE`, `COOLDOWN`, … |
| `duration_type` | TEXT | e.g. `TIME`, `REPEAT_UNTIL_STEPS_CMPLT` |
| `duration_value` | REAL | seconds, or repeat metadata depending on `duration_type` |
| `target_type` | TEXT | e.g. `SPEED`, `OPEN` |
| `target_value` | REAL | |
| `target_value_low` / `target_value_high` | REAL | target band (e.g. m/s for SPEED) |
| `notes` | TEXT | |
| `raw_json` | TEXT | full step object |

Primary key: `(activity_id, workout_index, step_index)`.

Repeat steps: a step with `duration_type = REPEAT_UNTIL_STEPS_CMPLT` and `target_value = N` means the preceding interval/recovery pair repeats `N` times (Garmin’s nested-repeat encoding in this API is flattened; inspect `raw_json` / sibling step indices).

### Removed: `activity_splits`

Older syncs wrote Personal API `splitSummaries` (type aggregates with `noOfSplits`) into `activity_splits`. That table is **removed**:

- Prefer `activity_fit_laps` for executed splits / pace charts.
- Prefer `activity_workout_steps` for the prescribed plan.
- Opening an existing DB runs `DROP TABLE IF EXISTS activity_splits` during schema migration.

### Suggested garmin-report queries

```sql
-- Executed FIT laps
SELECT lap_index, distance_m, duration_s, average_pace_s_per_km, intensity, wkt_step_index
FROM activity_fit_laps
WHERE activity_id = ?
ORDER BY lap_index;

-- Workout plan steps
SELECT step_index, intensity, duration_type, duration_value,
       target_type, target_value_low, target_value_high
FROM activity_workout_steps
WHERE activity_id = ?
ORDER BY workout_index, step_index;

-- FIT / thumbnail filenames (join with GARMIN_FITS_DIR / GARMIN_FIT_THUMBNAILS_DIR)
SELECT fit_path, fit_thumbnail_path, fit_analyzed_at FROM activities WHERE activity_id = ?;
```

### Sync behavior

When details are enabled (`sync` without `--no-details`):

1. Upsert activity summary + `detail_json`
2. Replace `activity_workouts` / `activity_workout_steps`
3. Download FIT to `fits/{activity_id}.fit` if missing; store `fit_path`
4. Generate course-shape SVG under `fit_thumbnails/` when `fit_thumbnail_path` is null
5. Parse FIT into `activity_fit_laps` only when `fit_analyzed_at` is null

### Migrating an existing DB (summaries already imported)

If activities were synced before FIT / thumbnail support:

```bash
uv run sync fits
# or in batches:
uv run sync fits --limit 50
```

This walks local `activities` where `fit_analyzed_at IS NULL` **or** `fit_thumbnail_path IS NULL`, downloads each FIT as needed, writes course SVGs, parses laps, and stores workout plans. It does **not** re-page the Garmin activity list or re-sync daily metrics. Re-run until `still_pending=0`.
