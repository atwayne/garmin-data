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
uv run sync 20250607
uv run sync 20250607 20250608
```

Dates also accept `YYYY-MM-DD`. Use `--no-details` to skip per-activity split fetches, or `-v` for debug logs.

Bare `sync` continues from the day after `last_synced_end_date` through today (inclusive). If a previous run synced through last Friday, the next bare sync covers Saturday..today. Requires a prior sync that recorded that end date.

`sync all` (and bare `sync`) skip activities and daily metric days that are already in SQLite (activities without detail are still fetched when details are enabled). Date-targeted syncs refresh/overwrite.

Data is written to `data/garmin.db` by default (`GARMIN_DB_PATH` to override).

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
| `activities` | Run/ride summaries with pace, HR, cadence, TE, VO2, power |
| `activity_splits` | Lap/split rows for pace charts |
| `daily_summaries` | Steps, calories, intensity, resting HR |
| `daily_sleep` / `daily_hrv` / `daily_body_battery` | Recovery context |
| `daily_vo2_max` / `daily_steps` / `daily_stress` | Fitness & load trends |
| `sync_runs` / `sync_meta` | Sync audit trail |

Raw Garmin JSON is kept alongside denormalized columns so a web layer can query either.
