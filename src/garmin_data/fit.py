"""Download helpers and FIT lap parsing for executed activity splits."""

from __future__ import annotations

import io
import logging
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from fitparse import FitFile

LOGGER = logging.getLogger(__name__)

# FIT intensity enums vary by device/firmware; map common int + string forms.
_INTENSITY_MAP: dict[Any, str] = {
    "active": "active",
    "rest": "rest",
    "warmup": "warmup",
    "cooldown": "cooldown",
    "recovery": "recovery",
    "interval": "interval",
    0: "active",
    1: "rest",
    2: "warmup",
    3: "cooldown",
    4: "recovery",
    5: "interval",
}


def save_activity_fit(zip_bytes: bytes, destination: Path) -> Path:
    """Extract the first `.fit` member from a Garmin activity ZIP and write it.

    Returns the path written. Overwrites an existing file at destination.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        fit_name = next(
            (name for name in archive.namelist() if name.lower().endswith(".fit")),
            None,
        )
        if fit_name is None:
            raise ValueError("Activity ZIP did not contain a .fit file")
        fit_bytes = archive.read(fit_name)

    destination.write_bytes(fit_bytes)
    LOGGER.info("Saved FIT %s (%s bytes)", destination, len(fit_bytes))
    return destination


def parse_fit_laps(fit_path: Path) -> list[dict[str, Any]]:
    """Parse FIT lap messages into denormalized lap dicts for SQLite.

    Garmin often omits avg_speed in lap messages; pace/speed then come from
    distance / timer. Running cadence is normalized toward steps/min.
    """
    fit = FitFile(str(fit_path))
    laps: list[dict[str, Any]] = []
    for index, message in enumerate(fit.get_messages("lap")):
        raw = _message_to_dict(message)
        distance_m = _as_float(raw.get("total_distance"))
        duration_s = _as_float(raw.get("total_timer_time") or raw.get("total_elapsed_time"))
        speed = _as_float(
            raw.get("enhanced_avg_speed")
            or raw.get("avg_speed")
        )
        # Some devices leave speed empty; derive from distance/time for pace charts.
        if (speed is None or speed <= 0) and distance_m and duration_s and duration_s > 0:
            speed = distance_m / duration_s

        cadence = _running_cadence_spm(raw)
        intensity = _normalize_intensity(raw.get("intensity"))

        laps.append(
            {
                "lap_index": index,
                "distance_m": distance_m,
                "duration_s": duration_s,
                "average_speed_mps": speed,
                "average_pace_s_per_km": _pace_s_per_km(distance_m, duration_s),
                "average_hr": _as_float(raw.get("avg_heart_rate")),
                "max_hr": _as_float(raw.get("max_heart_rate")),
                "average_cadence": cadence,
                "elevation_gain_m": _as_float(raw.get("total_ascent")),
                "elevation_loss_m": _as_float(raw.get("total_descent")),
                "intensity": intensity,
                "lap_trigger": _as_str(raw.get("lap_trigger")),
                "wkt_step_index": _as_int(raw.get("wkt_step_index")),
                "start_time": _as_str(raw.get("start_time")),
                "raw": raw,
            }
        )
    return laps


def _message_to_dict(message: Any) -> dict[str, Any]:
    """Convert one fitparse message into a JSON-friendly dict."""
    out: dict[str, Any] = {}
    for field in message:
        value = field.value
        if isinstance(value, datetime):
            value = value.isoformat()
        elif isinstance(value, (bytes, bytearray)):
            value = value.hex()
        out[field.name] = value
    return out


def _running_cadence_spm(raw: dict[str, Any]) -> float | None:
    """Return approximate steps/min cadence from FIT lap fields."""
    cadence = _as_float(raw.get("avg_running_cadence"))
    if cadence is None:
        cadence = _as_float(raw.get("avg_cadence"))
    if cadence is None:
        return None
    fractional = _as_float(raw.get("avg_fractional_cadence")) or 0.0
    cadence = cadence + fractional
    # Foot pods often store one-leg cadence; values under ~120 are doubled.
    if cadence < 120:
        cadence *= 2
    return cadence


def _normalize_intensity(value: Any) -> str | None:
    """Map FIT intensity enum/int/string to a stable lowercase label."""
    if value is None:
        return None
    if isinstance(value, str):
        key: Any = value.strip().lower()
    else:
        key = value
    mapped = _INTENSITY_MAP.get(key)
    if mapped is not None:
        return mapped
    return str(value)


def _pace_s_per_km(distance_m: float | None, duration_s: float | None) -> float | None:
    """Seconds per kilometer from distance and duration."""
    if not distance_m or distance_m <= 0 or not duration_s or duration_s <= 0:
        return None
    return duration_s / (distance_m / 1000.0)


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


def _as_str(value: Any) -> str | None:
    """Stringify non-None values."""
    if value is None:
        return None
    return str(value)
