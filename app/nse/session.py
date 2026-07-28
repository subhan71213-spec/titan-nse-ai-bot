"""
NSE session management.

nseindia.com aggressively fingerprints clients: it requires a warmed-up
cookie jar (obtained by first hitting a normal HTML page), realistic
browser-like headers, and it periodically rotates/expires cookies. Hitting
API endpoints directly without this warm-up almost always returns HTTP 401
or 403.

This module implements:
  - A persistent `requests.Session` seeded with browser-like headers.
  - A warm-up routine that visits the homepage + a referer page to collect
    valid cookies before any API call.
  - Automatic session refresh on a timer and on 401/403 responses.
  - Exponential-backoff retries for transient failures (timeouts, 5xx,
    429, connection resets).
"""

from __future__ import annotations

import random
import threading
import time
from datetime import datetime, timedelta

import requests

from app.config import settings
from app.logger import get_logger

logger = get_logger(__name__)

_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36 Edg/123.0.0.0",
]

_BASE_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

_API_HEADERS_EXTRA = {
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/option-chain",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "X-Requested-With": "XMLHttpRequest",
}


class NSESessionError(Exception):
    """Raised when the NSE session cannot be established or a request
    permanently fails after retries."""


class NSESession:
    """A thread-safe, self-refreshing HTTP session for NSE endpoints."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._session: requests.Session | None = None
        self._last_warmup: datetime | None = None

    # ------------------------------------------------------------------
    # Session lifecycle
    # ------------------------------------------------------------------
    def _new_session(self) -> requests.Session:
        session = requests.Session()
        ua = random.choice(_USER_AGENTS)
        session.headers.update({**_BASE_HEADERS, "User-Agent": ua})
        return session

    def _warmup(self, session: requests.Session) -> None:
        """Visit homepage + option-chain page to acquire valid cookies
        (nsit, ak_bmsc, bm_sv, etc.) before calling any JSON API."""
        pages = ["https://www.nseindia.com/", "https://www.nseindia.com/option-chain"]
        for url in pages:
            resp = session.get(url, timeout=settings.request_timeout_seconds)
            if resp.status_code != 200:
                raise NSESessionError(
                    f"Warm-up request to {url} failed with status {resp.status_code}"
                )
            time.sleep(random.uniform(0.4, 1.0))  # mimic human pacing

    def _needs_refresh(self) -> bool:
        if self._session is None or self._last_warmup is None:
            return True
        age = datetime.utcnow() - self._last_warmup
        return age > timedelta(minutes=settings.session_refresh_minutes)

    def ensure_session(self, force: bool = False) -> requests.Session:
        with self._lock:
            if force or self._needs_refresh():
                logger.info("Refreshing NSE session (force=%s)...", force)
                session = self._new_session()
                self._warmup(session)
                self._session = session
                self._last_warmup = datetime.utcnow()
                logger.info("NSE session warm-up complete; cookies acquired.")
            return self._session  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Request execution with retry + backoff
    # ------------------------------------------------------------------
    def request(
        self,
        method: str,
        url: str,
        *,
        is_api: bool = True,
        params: dict | None = None,
        stream: bool = False,
        expected_status: tuple[int, ...] = (200,),
    ) -> requests.Response:
        """Execute an HTTP request against NSE with retries and automatic
        session refresh on auth failures."""
        last_exc: Exception | None = None

        for attempt in range(1, settings.max_retries + 1):
            session = self.ensure_session(force=False)
            headers = dict(_API_HEADERS_EXTRA) if is_api else {}
            try:
                resp = session.request(
                    method,
                    url,
                    params=params,
                    headers=headers,
                    timeout=settings.request_timeout_seconds,
                    stream=stream,
                )

                if resp.status_code in (401, 403):
                    logger.warning(
                        "NSE returned %s on attempt %d for %s; forcing session refresh.",
                        resp.status_code,
                        attempt,
                        url,
                    )
                    self.ensure_session(force=True)
                    self._sleep_backoff(attempt)
                    continue

                if resp.status_code == 429:
                    logger.warning("Rate-limited (429) on attempt %d for %s.", attempt, url)
                    self._sleep_backoff(attempt, extra=2.0)
                    continue

                if resp.status_code in expected_status:
                    return resp

                logger.warning(
                    "Unexpected status %s on attempt %d for %s.",
                    resp.status_code,
                    attempt,
                    url,
                )
                self._sleep_backoff(attempt)

            except (requests.ConnectionError, requests.Timeout) as exc:
                last_exc = exc
                logger.warning(
                    "Network error on attempt %d for %s: %s", attempt, url, exc
                )
                self._sleep_backoff(attempt)
            except requests.RequestException as exc:
                last_exc = exc
                logger.error("Request error on attempt %d for %s: %s", attempt, url, exc)
                self._sleep_backoff(attempt)

        raise NSESessionError(
            f"Failed to fetch {url} after {settings.max_retries} attempts."
            + (f" Last error: {last_exc}" if last_exc else "")
        )

    @staticmethod
    def _sleep_backoff(attempt: int, extra: float = 0.0) -> None:
        delay = settings.retry_backoff_base_seconds ** attempt + extra
        delay += random.uniform(0, 0.5)  # jitter
        time.sleep(min(delay, 30.0))

    def get_json(self, url: str, params: dict | None = None) -> dict:
        resp = self.request("GET", url, is_api=True, params=params)
        return resp.json()

    def get_bytes(self, url: str) -> bytes:
        resp = self.request("GET", url, is_api=False, stream=True)
        return resp.content


# Module-level singleton reused across the whole application/process.
nse_session = NSESession()
