"""Allow `python -m garmin_data` / `uv run python -m garmin_data`."""

from garmin_data.cli import main

raise SystemExit(main())
