"""Unit tests for course-shape SVG thumbnail helpers."""

from __future__ import annotations

from pathlib import Path

import pytest

from garmin_data.fit import render_course_thumbnail_svg, write_course_thumbnail_svg


def test_render_course_thumbnail_includes_dual_theme_styles() -> None:
    """SVG stroke flips via prefers-color-scheme for light/dark hosts."""
    # Simple L-shaped track in decimal degrees.
    points = [
        (31.15, 121.47),
        (31.16, 121.47),
        (31.16, 121.48),
    ]
    svg = render_course_thumbnail_svg(points)
    assert 'role="img"' in svg
    assert "prefers-color-scheme: dark" in svg
    assert ".course" in svg
    assert 'class="course"' in svg
    assert 'class="start"' in svg
    assert 'class="end"' in svg
    # Transparent canvas — no opaque background rect that fights the host theme.
    assert "<rect" not in svg


def test_render_empty_course_thumbnail_placeholder() -> None:
    """No GPS points still yields a dual-theme placeholder SVG."""
    svg = render_course_thumbnail_svg([])
    assert "No GPS course shape" in svg
    assert "prefers-color-scheme: dark" in svg
    assert ".mark" in svg


def test_write_course_thumbnail_from_real_fit(tmp_path: Path) -> None:
    """End-to-end write from the local spike FIT when present."""
    fit_path = Path("data/fits_spike/25316213144.fit")
    if not fit_path.is_file():
        pytest.skip("spike FIT not present locally")
    destination = tmp_path / "25316213144.svg"
    written = write_course_thumbnail_svg(fit_path, destination)
    assert written == destination
    assert destination.is_file()
    text = destination.read_text(encoding="utf-8")
    assert text.startswith("<svg")
    assert 'class="course"' in text
    assert "M" in text
