"""Tests for proxy fallback on timed-out requests."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from requests.exceptions import Timeout

from garmin_data.http import RATE_LIMIT_WAIT_SECONDS, ProxyFallbackSession


def test_retries_via_proxy_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    session = ProxyFallbackSession(proxy_url="http://127.0.0.1:20171")
    calls: list[dict[str, Any]] = []

    def fake_request(self: requests.Session, method: str, url: str, **kwargs: Any) -> MagicMock:
        calls.append({"method": method, "url": url, "proxies": kwargs.get("proxies")})
        if len(calls) == 1:
            raise Timeout("direct path timed out")
        response = MagicMock()
        response.status_code = 200
        return response

    monkeypatch.setattr(requests.Session, "request", fake_request)

    response = session.request("GET", "https://example.test/data", timeout=1)
    assert response.status_code == 200
    assert len(calls) == 2
    assert calls[0]["proxies"] is None
    assert calls[1]["proxies"] == {
        "http": "http://127.0.0.1:20171",
        "https": "http://127.0.0.1:20171",
    }


def test_retries_via_proxy_on_gateway_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    session = ProxyFallbackSession(proxy_url="http://127.0.0.1:20171")
    calls: list[int] = []

    def fake_request(self: requests.Session, method: str, url: str, **kwargs: Any) -> MagicMock:
        response = MagicMock()
        if not calls:
            response.status_code = 504
        else:
            response.status_code = 200
        calls.append(response.status_code)
        return response

    monkeypatch.setattr(requests.Session, "request", fake_request)

    response = session.request("GET", "https://example.test/data", timeout=1)
    assert response.status_code == 200
    assert calls == [504, 200]


def test_retries_after_wait_on_http_429(monkeypatch: pytest.MonkeyPatch) -> None:
    session = ProxyFallbackSession(proxy_url="http://127.0.0.1:20171")
    calls: list[int] = []
    slept: list[float] = []

    def fake_request(self: requests.Session, method: str, url: str, **kwargs: Any) -> MagicMock:
        response = MagicMock()
        response.status_code = 429 if not calls else 200
        calls.append(response.status_code)
        return response

    monkeypatch.setattr(requests.Session, "request", fake_request)
    monkeypatch.setattr("garmin_data.http.time.sleep", slept.append)

    response = session.request("GET", "https://example.test/data", timeout=1)
    assert response.status_code == 200
    assert calls == [429, 200]
    assert slept == [RATE_LIMIT_WAIT_SECONDS]
