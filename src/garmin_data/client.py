"""Thin wrapper around Garmin's official Personal API client."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import date
from typing import Any, Iterator

from garmin_personal_api import GarminPersonalApiClient, PersonalApiAuthenticator

from garmin_data.config import Settings
from garmin_data.dates import iso
from garmin_data.http import ProxyFallbackSession

LOGGER = logging.getLogger(__name__)

# Activity search page size — Garmin accepts up to a few hundred; keep modest.
ACTIVITY_PAGE_SIZE = 50


@contextmanager
def open_garmin_client(settings: Settings) -> Iterator[GarminPersonalApiClient]:
    """Authenticate and yield a Personal API client with proxy-on-timeout HTTP.

    Authenticator/client context managers both close their session on exit, so we
    manage one shared ProxyFallbackSession explicitly and close it ourselves.
    """
    session = ProxyFallbackSession(proxy_url=settings.proxy_url)
    try:
        authenticator = PersonalApiAuthenticator(
            timeout=settings.http_timeout,
            session=session,
        )
        token = authenticator.obtain_token(settings.api_key)
        LOGGER.info("Authenticated with Garmin Personal API")

        client = GarminPersonalApiClient(
            token.access_token,
            timeout=settings.http_timeout,
            session=session,
        )
        yield client
    finally:
        session.close()


def iter_activities(
    client: GarminPersonalApiClient,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    activity_type: str | None = None,
) -> Iterator[dict[str, Any]]:
    """Paginate activity search results newest-first until a page is empty."""
    offset = 0
    while True:
        LOGGER.info(
            "Fetching activities start=%s limit=%s range=%s..%s type=%s",
            offset,
            ACTIVITY_PAGE_SIZE,
            start_date,
            end_date,
            activity_type,
        )
        payload = client.search_activities(
            start=offset,
            limit=ACTIVITY_PAGE_SIZE,
            start_date=iso(start_date) if start_date else None,
            end_date=iso(end_date) if end_date else None,
            activity_type=activity_type,
        )
        page = _as_activity_list(payload)
        if not page:
            break
        for item in page:
            if isinstance(item, dict):
                yield item
        if len(page) < ACTIVITY_PAGE_SIZE:
            break
        offset += ACTIVITY_PAGE_SIZE


def _as_activity_list(payload: Any) -> list[Any]:
    """Normalize search_activities responses into a list of activity dicts."""
    if payload is None:
        return []
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("activities", "activityList", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return []


def fetch_daily_summaries(
    client: GarminPersonalApiClient,
    start: date,
    end: date,
) -> list[dict[str, Any]]:
    """Fetch daily wellness summaries and return the per-day list."""
    payload = client.get_daily_summaries(iso(start), iso(end))
    if payload is None:
        return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        data = payload.get("data") or payload.get("dailySummaries") or []
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        return [payload]
    return []
