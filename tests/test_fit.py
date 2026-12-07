"""Unit tests for FIT lap normalization helpers."""

from __future__ import annotations

from garmin_data.fit import _normalize_intensity, _pace_s_per_km, _running_cadence_spm


def test_normalize_intensity_maps_common_enums() -> None:
    """String and integer FIT intensity values become stable labels."""
    assert _normalize_intensity("warmup") == "warmup"
    assert _normalize_intensity(2) == "warmup"
    assert _normalize_intensity(5) == "interval"
    assert _normalize_intensity(4) == "recovery"


def test_pace_from_distance_and_duration() -> None:
    """Pace is seconds per km when inputs are valid."""
    # 1000 m in 300 s => 5:00 /km
    assert _pace_s_per_km(1000.0, 300.0) == 300.0
    assert _pace_s_per_km(0, 300.0) is None


def test_running_cadence_doubles_one_leg_values() -> None:
    """Low one-leg cadence values are doubled toward steps/min."""
    assert _running_cadence_spm({"avg_running_cadence": 90, "avg_fractional_cadence": 0.5}) == 181.0
    assert _running_cadence_spm({"avg_running_cadence": 180}) == 180.0
