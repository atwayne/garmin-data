"""Download helpers, FIT lap parsing, and course-shape thumbnails."""

from __future__ import annotations

import io
import logging
import zipfile
from datetime import datetime
from math import cos, radians
from pathlib import Path
from typing import Any

from fitparse import FitFile, StandardUnitsDataProcessor

LOGGER = logging.getLogger(__name__)

# Default thumbnail canvas; keep square so list UIs can crop consistently.
_THUMBNAIL_SIZE = 256
# Cap path vertices so SVG stays small while preserving overall shape.
_THUMBNAIL_MAX_POINTS = 400
_THUMBNAIL_PAD = 14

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


def extract_fit_gps_points(fit_path: Path) -> list[tuple[float, float]]:
    """Return (lat, lon) decimal-degree points from FIT record messages.

    Uses StandardUnitsDataProcessor so position fields are degrees (raw FIT
    stores semicircles). Records without both coordinates are skipped.
    """
    fit = FitFile(str(fit_path), data_processor=StandardUnitsDataProcessor())
    points: list[tuple[float, float]] = []
    for message in fit.get_messages("record"):
        lat = message.get_value("position_lat")
        lon = message.get_value("position_long")
        if lat is None or lon is None:
            continue
        points.append((float(lat), float(lon)))
    return points


def render_course_thumbnail_svg(
    points: list[tuple[float, float]],
    *,
    size: int = _THUMBNAIL_SIZE,
    max_points: int = _THUMBNAIL_MAX_POINTS,
) -> str:
    """Build a map-free course-shape SVG string that works in light and dark UI.

    Transparent background; stroke color follows prefers-color-scheme so the
    same file reads well as an <img> under either OS theme. Start/end markers
    use fixed greens/reds that remain visible on both.
    """
    if not points:
        return _empty_course_thumbnail_svg(size=size)

    # Downsample evenly for thumbnail fidelity vs file size.
    step = max(1, len(points) // max_points)
    sampled = points[::step]
    if sampled[-1] != points[-1]:
        sampled.append(points[-1])

    lat_min = min(lat for lat, _ in sampled)
    lat_max = max(lat for lat, _ in sampled)
    lon_min = min(lon for _, lon in sampled)
    lon_max = max(lon for _, lon in sampled)

    # Equirectangular projection with longitude scaled by cos(mid_lat).
    mid_lat = (lat_min + lat_max) / 2.0
    x_factor = cos(radians(mid_lat))
    xs = [(lon - lon_min) * x_factor for _, lon in sampled]
    ys_raw = [lat - lat_min for lat, _ in sampled]
    # Flip Y so north is up in SVG coordinates.
    y_span = max(ys_raw) - min(ys_raw)
    ys = [max(ys_raw) - y for y in ys_raw]

    w_span = max(xs) - min(xs)
    h_span = y_span
    if w_span <= 0 and h_span <= 0:
        return _empty_course_thumbnail_svg(size=size)
    # Degenerate lines (out-and-back on one axis) still get a usable scale.
    w_span = w_span if w_span > 0 else 1e-9
    h_span = h_span if h_span > 0 else 1e-9

    pad = _THUMBNAIL_PAD
    inner = size - 2 * pad
    scale = inner / max(w_span, h_span)
    # Center the route inside the square canvas.
    offset_x = pad + (inner - w_span * scale) / 2.0
    offset_y = pad + (inner - h_span * scale) / 2.0

    def to_px(index: int) -> tuple[float, float]:
        """Map sampled point index to SVG pixel coordinates."""
        return offset_x + xs[index] * scale, offset_y + ys[index] * scale

    path_parts: list[str] = []
    for index in range(len(sampled)):
        x, y = to_px(index)
        cmd = "M" if index == 0 else "L"
        path_parts.append(f"{cmd}{x:.1f},{y:.1f}")
    path_d = "".join(path_parts)

    start_x, start_y = to_px(0)
    end_x, end_y = to_px(len(sampled) - 1)
    return _course_thumbnail_svg_document(
        size=size,
        path_d=path_d,
        start=(start_x, start_y),
        end=(end_x, end_y),
    )


def write_course_thumbnail_svg(
    fit_path: Path,
    destination: Path,
    *,
    size: int = _THUMBNAIL_SIZE,
) -> Path:
    """Parse GPS from a FIT file and write a course-shape SVG thumbnail.

    Always writes a file (placeholder when the FIT has no GPS) so callers can
    persist a stable on-disk path. Overwrites an existing destination.
    """
    points = extract_fit_gps_points(fit_path)
    svg = render_course_thumbnail_svg(points, size=size)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(svg, encoding="utf-8")
    LOGGER.info(
        "Saved course thumbnail %s (%s GPS points, %s bytes)",
        destination,
        len(points),
        destination.stat().st_size,
    )
    return destination


def _course_thumbnail_svg_document(
    *,
    size: int,
    path_d: str,
    start: tuple[float, float],
    end: tuple[float, float],
) -> str:
    """Assemble the dual-theme SVG markup for a course path."""
    # Light stroke for light theme; dark-mode media query flips to near-white.
    # Transparent background so the host UI theme shows through.
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 {size} {size}" role="img" aria-label="Activity course shape">\n'
        "  <style>\n"
        "    .course {\n"
        "      fill: none;\n"
        "      stroke: #18181b;\n"
        "      stroke-width: 2.5;\n"
        "      stroke-linecap: round;\n"
        "      stroke-linejoin: round;\n"
        "    }\n"
        "    .start { fill: #22c55e; }\n"
        "    .end { fill: #ef4444; }\n"
        "    @media (prefers-color-scheme: dark) {\n"
        "      .course { stroke: #f4f4f5; }\n"
        "    }\n"
        "  </style>\n"
        f'  <path class="course" d="{path_d}"/>\n'
        f'  <circle class="start" cx="{start[0]:.1f}" cy="{start[1]:.1f}" r="4"/>\n'
        f'  <circle class="end" cx="{end[0]:.1f}" cy="{end[1]:.1f}" r="4"/>\n'
        "</svg>\n"
    )


def _empty_course_thumbnail_svg(*, size: int) -> str:
    """Placeholder SVG used when a FIT has no GPS track (e.g. treadmill)."""
    # Subtle dual-theme mark so list UIs still have a stable asset to show.
    cx = cy = size / 2
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 {size} {size}" role="img" aria-label="No GPS course shape">\n'
        "  <style>\n"
        "    .mark {\n"
        "      fill: none;\n"
        "      stroke: #a1a1aa;\n"
        "      stroke-width: 2;\n"
        "      stroke-linecap: round;\n"
        "    }\n"
        "    @media (prefers-color-scheme: dark) {\n"
        "      .mark { stroke: #71717a; }\n"
        "    }\n"
        "  </style>\n"
        f'  <circle class="mark" cx="{cx:.1f}" cy="{cy:.1f}" r="28"/>\n'
        f'  <path class="mark" d="M{cx - 16:.1f},{cy:.1f} L{cx + 16:.1f},{cy:.1f}"/>\n'
        "</svg>\n"
    )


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
