"""HTTP session that retries timed-out requests through a local proxy."""

from __future__ import annotations

import logging
import time
from typing import Any

import requests
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import Timeout

LOGGER = logging.getLogger(__name__)

# Local proxy used only after a direct request times out / fails to connect.
DEFAULT_FALLBACK_PROXY = "http://127.0.0.1:20171"

# Gateway-style HTTP statuses that should also trigger a proxy retry.
_RETRY_STATUS_CODES = {408, 502, 503, 504}

# Garmin Personal API rate-limit handling.
RATE_LIMIT_STATUS = 429
RATE_LIMIT_WAIT_SECONDS = 3
MAX_RATE_LIMIT_RETRIES = 20


class ProxyFallbackSession(requests.Session):
    """Try each request directly; on timeout, retry once via a proxy."""

    def __init__(self, proxy_url: str = DEFAULT_FALLBACK_PROXY) -> None:
        super().__init__()
        # Keep the fallback proxy URL for one-shot retries.
        self.proxy_url = proxy_url

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        """Send a request with proxy-on-timeout and 429 wait/retry handling."""
        response = self._request_with_proxy_fallback(method, url, **kwargs)

        # Rate limits are transient; wait a fixed interval then retry the same call.
        retries = 0
        while response.status_code == RATE_LIMIT_STATUS and retries < MAX_RATE_LIMIT_RETRIES:
            retries += 1
            LOGGER.warning(
                "%s %s returned HTTP 429; waiting %ss before retry (%s/%s)",
                method.upper(),
                url,
                RATE_LIMIT_WAIT_SECONDS,
                retries,
                MAX_RATE_LIMIT_RETRIES,
            )
            time.sleep(RATE_LIMIT_WAIT_SECONDS)
            response = self._request_with_proxy_fallback(method, url, **kwargs)

        return response

    def _request_with_proxy_fallback(
        self,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> requests.Response:
        """Try direct first; on timeout/gateway errors, retry once via proxy."""
        try:
            response = super().request(method, url, **kwargs)
        except (Timeout, RequestsConnectionError) as exc:
            LOGGER.warning(
                "%s %s failed (%s); retrying via proxy %s",
                method.upper(),
                url,
                exc.__class__.__name__,
                self.proxy_url,
            )
            return self._request_via_proxy(method, url, **kwargs)

        # Some upstream gateways return timeout statuses instead of closing the socket.
        if response.status_code in _RETRY_STATUS_CODES:
            LOGGER.warning(
                "%s %s returned HTTP %s; retrying via proxy %s",
                method.upper(),
                url,
                response.status_code,
                self.proxy_url,
            )
            return self._request_via_proxy(method, url, **kwargs)

        return response

    def _request_via_proxy(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        """Repeat the same request forced through the configured proxy."""
        proxies = {"http": self.proxy_url, "https": self.proxy_url}
        # Caller-supplied proxies are overridden for the fallback attempt only.
        kwargs = {**kwargs, "proxies": proxies}
        return super().request(method, url, **kwargs)
