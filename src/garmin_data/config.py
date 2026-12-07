"""Load runtime configuration from the environment / .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from garmin_data.http import DEFAULT_FALLBACK_PROXY

# Project root (repo root when installed editable from this workspace).
PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    """Application settings used by sync and storage."""

    api_key: str
    db_path: Path
    fits_dir: Path
    fit_thumbnails_dir: Path
    http_timeout: float
    proxy_url: str


def load_settings() -> Settings:
    """Read settings from .env / environment variables."""
    # Prefer a repo-local .env so `uv run sync` works from any cwd.
    load_dotenv(PROJECT_ROOT / ".env")
    load_dotenv()

    api_key = (
        os.getenv("GARMIN_PAT")
        or os.getenv("GARMIN_PERSONAL_API_KEY")
        or ""
    ).strip()
    if not api_key:
        raise SystemExit(
            "Missing Garmin API key. Set GARMIN_PAT (or GARMIN_PERSONAL_API_KEY) in .env"
        )

    # Resolve relative paths against the repo root; expand ~ for home-relative paths.
    db_path = Path(
        os.getenv("GARMIN_DB_PATH", str(PROJECT_ROOT / "data" / "garmin.db"))
    ).expanduser()
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path
    db_path = db_path.resolve()

    # FIT files default to <db_dir>/fits; override with GARMIN_FITS_DIR.
    fits_raw = os.getenv("GARMIN_FITS_DIR", "").strip()
    if fits_raw:
        fits_dir = Path(fits_raw).expanduser()
        if not fits_dir.is_absolute():
            fits_dir = PROJECT_ROOT / fits_dir
        fits_dir = fits_dir.resolve()
    else:
        fits_dir = (db_path.parent / "fits").resolve()

    # Course thumbnails live next to the FIT folder by default.
    thumbs_raw = os.getenv("GARMIN_FIT_THUMBNAILS_DIR", "").strip()
    if thumbs_raw:
        fit_thumbnails_dir = Path(thumbs_raw).expanduser()
        if not fit_thumbnails_dir.is_absolute():
            fit_thumbnails_dir = PROJECT_ROOT / fit_thumbnails_dir
        fit_thumbnails_dir = fit_thumbnails_dir.resolve()
    else:
        fit_thumbnails_dir = (fits_dir.parent / "fit_thumbnails").resolve()

    timeout_raw = os.getenv("GARMIN_HTTP_TIMEOUT", "30").strip()
    try:
        http_timeout = float(timeout_raw)
    except ValueError as exc:
        raise SystemExit(f"Invalid GARMIN_HTTP_TIMEOUT={timeout_raw!r}") from exc
    if http_timeout <= 0:
        raise SystemExit("GARMIN_HTTP_TIMEOUT must be > 0")

    proxy_url = os.getenv("GARMIN_PROXY", DEFAULT_FALLBACK_PROXY).strip() or DEFAULT_FALLBACK_PROXY

    return Settings(
        api_key=api_key,
        db_path=db_path,
        fits_dir=fits_dir,
        fit_thumbnails_dir=fit_thumbnails_dir,
        http_timeout=http_timeout,
        proxy_url=proxy_url,
    )
