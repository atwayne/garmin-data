# Database schema notes (for garmin-report)

This wiki tracks SQLite schema changes in `garmin-data` so `../garmin-report` can consume new fields safely.

Default DB path comes from `GARMIN_DB_PATH`. FIT files default to `<db_dir>/fits/` (`GARMIN_FITS_DIR` override).

## 2026-12-07 — FIT laps + workout plan

### Why

Personal API `get_activity` only exposes `splitSummaries`: aggregates by split type (`INTERVAL_ACTIVE`, `INTERVAL_RECOVERY`, …), not individual executed laps. Real laps come from the downloaded FIT file. Workout prescription comes from `get_activity_workouts`.

### `activities` — new columns

| Column | Type | Meaning |
| --- | --- | --- |
| `fit_path` | TEXT | Absolute path to the extracted `.fit` file on disk |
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

### Deprecated: `activity_splits`

Older syncs wrote Personal API `splitSummaries` (type aggregates with `noOfSplits`) into `activity_splits`. New syncs **no longer write** this table.

- Prefer `activity_fit_laps` for executed splits / pace charts.
- Prefer `activity_workout_steps` for the prescribed plan.
- `activity_splits` may still exist with stale aggregate rows until a DB refresh.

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

-- FIT file location
SELECT fit_path, fit_analyzed_at FROM activities WHERE activity_id = ?;
```

### Sync behavior

When details are enabled (`sync` without `--no-details`):

1. Upsert activity summary + `detail_json`
2. Replace `activity_workouts` / `activity_workout_steps`
3. Download FIT to `fits/{activity_id}.fit` if missing; store `fit_path`
4. Parse FIT into `activity_fit_laps` only when `fit_analyzed_at` is null

### Migrating an existing DB (summaries already imported)

If activities were synced before FIT support:

```bash
uv run sync fits
# or in batches:
uv run sync fits --limit 50
```

This walks local `activities` where `fit_analyzed_at IS NULL`, downloads each FIT, parses laps, and stores workout plans. It does **not** re-page the Garmin activity list or re-sync daily metrics. Re-run until `still_pending=0`.
