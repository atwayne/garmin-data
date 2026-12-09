# garmin-data

Sync your Garmin Connect data via the [Personal API](https://developer.garmin.com/gc-developer-program/personal/swagger-docs/) into a local SQLite database, organized for a future running-metrics web UI.

## Setup

1. Create a Personal API key in Garmin Connect:  
   https://connect.garmin.com/app/settings/personalApiToken
2. Copy `.env.example` to `.env` and set `GARMIN_PAT`.
3. Install / sync deps with [uv](https://docs.astral.sh/uv/):

```bash
uv sync
```

## Sync commands

```bash
uv run sync
uv run sync today
uv run sync all
uv run sync fits
uv run sync fits --limit 20
uv run sync 20250607
uv run sync 20250607 20250608
```

Dates also accept `YYYY-MM-DD`. Use `--no-details` to skip per-activity detail / workout / FIT fetches, or `-v` for debug logs.

`sync fits` backfills FIT downloads, course-shape thumbnails, lap analysis, and workout plans for activities already in SQLite that are missing `fit_analyzed_at` or `fit_thumbnail_path` (no full activity-list re-pull). Safe to re-run; completed activities are skipped. Use `--limit N` to process newest-first in batches.

Bare `sync` continues from the day after `last_synced_end_date` through today (inclusive). If a previous run synced through last Friday, the next bare sync covers Saturday..today. Requires a prior sync that recorded that end date.

`sync all` (and bare `sync`) skip activities and daily metric days that are already in SQLite (activities without detail are still fetched when details are enabled). Date-targeted syncs refresh/overwrite.

Data is written to `data/garmin.db` by default. Set `GARMIN_DB_PATH` in `.env` to use another SQLite file (supports `~` and absolute paths).

Downloaded FIT files go to `~/OneDrive/marathon/garmin-data/fits/{activity_id}.fit` by default (`GARMIN_FITS_DIR`). After each FIT is on disk, a map-free course-shape SVG is written to `~/OneDrive/marathon/garmin-data/fit_thumbnails/{activity_id}.svg` (`GARMIN_FIT_THUMBNAILS_DIR`). The DB stores **filenames only** in `fit_path` / `fit_thumbnail_path`; join with the configured root dirs for full paths. Schema notes for consumers (e.g. `garmin-report`) live in [`wiki/database-schema.md`](wiki/database-schema.md).

## Proxy on timeout / rate limits

Requests go direct first. If a call times out (or returns a gateway timeout), it is retried once through:

```text
http://127.0.0.1:20171
```

Override with `GARMIN_PROXY` if needed.

HTTP `429` responses wait **3 seconds** and retry (up to 20 times) before failing.

## What gets stored

| Table | Purpose |
| --- | --- |
| `activities` | Run/ride summaries with pace, HR, cadence, TE, VO2, power; `fit_path` / `fit_thumbnail_path` / `fit_analyzed_at` |
| `activity_fit_laps` | Executed laps parsed from FIT (use for pace charts) |
| `activity_workouts` / `activity_workout_steps` | Structured workout plan for plan-vs-execution |
| `activity_splits` | Deprecated: old `splitSummaries` aggregates |
| `daily_summaries` | Steps, calories, intensity, resting HR |
| `daily_sleep` / `daily_hrv` / `daily_body_battery` | Recovery context |
| `daily_heart_rate` | Min / max / resting HR from `dailyHeartRate` |
| `heart_rate_zones` | Current `RUNNING` zone floors |
| `daily_vo2_max` / `daily_steps` / `daily_stress` | Fitness & load trends (`RUNNING` VO₂) |
| `sync_runs` / `sync_meta` | Sync audit trail |

Raw Garmin JSON is kept alongside denormalized columns so a web layer can query either.
