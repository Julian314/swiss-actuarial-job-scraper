"""Polite HTTP client: per-host rate limiting, robots.txt (RFC 9309), retries with backoff."""

from __future__ import annotations

import logging
import time
import urllib.robotparser
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from actjobs.config import HttpSettings

log = logging.getLogger(__name__)


class FetchError(Exception):
    """A request failed permanently."""


class BlockedError(FetchError):
    """Access refused: robots.txt disallow, 401/403, or a bot-challenge page."""


class _RetryableStatus(Exception):
    """Internal: a response status worth retrying (see ``_RETRY_STATUSES``)."""

    def __init__(self, response: httpx.Response) -> None:
        super().__init__(f"HTTP {response.status_code} for {response.request.url}")
        self.response = response


_RETRY_STATUSES = {408, 425, 429, 500, 502, 503, 504}
_CHALLENGE_MARKERS = ("captcha-sdk.awswaf", "cf-chl-", "challenge-platform", "px-captcha")


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """Parse ``Retry-After`` as seconds or an HTTP date; None if absent or invalid."""
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
            return max(0.0, dt.timestamp() - time.time())
        except (TypeError, ValueError):
            return None


class HttpClient:
    """Polite, synchronous HTTP client shared by all sources during a run.

    Every request is checked against robots.txt (cached per origin), spaced at least
    ``min_delay_seconds`` from the previous request to the same host, and retried with
    exponential backoff (or ``Retry-After``) on 408/425/429/5xx and transport errors.
    401/403 and bot-challenge pages raise ``BlockedError`` instead of being retried.

    Args:
        settings: The ``[http]`` settings.
        transport: Optional httpx transport, used by tests to mock the network.
        sleep: Sleep function used for throttling and backoff (tests pass a no-op).
        clock: Monotonic clock used for throttling (tests pass a fake).

    Attributes:
        request_count: Number of HTTP attempts made so far, including robots.txt and retries.
    """

    def __init__(
        self,
        settings: HttpSettings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._sleep = sleep
        self._clock = clock
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._client = httpx.Client(
            headers={
                "User-Agent": settings.user_agent,
                "Accept-Language": "de-CH,de;q=0.9,fr-CH;q=0.8,en;q=0.7",
            },
            timeout=settings.timeout_seconds,
            follow_redirects=True,
            transport=transport,
        )
        self.request_count = 0

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------------------------------------------------------------- robots
    def _robots_for(self, url: str) -> urllib.robotparser.RobotFileParser | None:
        """Fetch and cache robots.txt for the URL's origin; None means "no restrictions"."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._robots:
            return self._robots[origin]
        rp: urllib.robotparser.RobotFileParser | None = urllib.robotparser.RobotFileParser()
        robots_url = f"{origin}/robots.txt"
        try:
            self._throttle(parts.netloc)
            resp = self._client.get(robots_url)
            self.request_count += 1
            if resp.status_code >= 500:
                # RFC 9309 §2.3.1.4: unreachable robots.txt → assume complete disallow.
                rp.parse(["User-agent: *", "Disallow: /"])
            elif resp.status_code >= 400:
                rp = None  # unavailable → no restrictions
            else:
                rp.parse(resp.text.splitlines())
        except httpx.HTTPError as e:
            log.warning("robots.txt fetch failed for %s: %s; treating as disallow", origin, e)
            rp.parse(["User-agent: *", "Disallow: /"])
        self._robots[origin] = rp
        return rp

    def allowed(self, url: str) -> bool:
        """Whether robots.txt permits fetching ``url`` with the configured user agent.

        Follows RFC 9309: a 4xx robots.txt allows everything; a 5xx or network error
        disallows everything.
        """
        if not self.settings.respect_robots:
            return True
        rp = self._robots_for(url)
        if rp is None:
            return True
        return rp.can_fetch(self.settings.user_agent, url)

    # ------------------------------------------------------------- throttling
    def _throttle(self, host: str) -> None:
        """Sleep until ``min_delay_seconds`` have passed since the last request to ``host``."""
        last = self._last_request.get(host)
        if last is not None:
            wait = self.settings.min_delay_seconds - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_request[host] = self._clock()

    # --------------------------------------------------------------- requests
    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Send a request with robots.txt check, throttling and retries.

        Args:
            method: HTTP method.
            url: Absolute URL.
            **kwargs: Passed to ``httpx.Client.request`` (``params``, ``json``, ``headers``...).

        Returns:
            The final response. Statuses other than 401/403 and retryable ones are returned
            as-is, including 404, so callers can inspect them.

        Raises:
            BlockedError: robots.txt disallows the URL, the server answered 401/403, or it
                served a bot challenge.
            FetchError: Retries were exhausted or a non-retryable transport error occurred.
        """
        if not self.allowed(url):
            raise BlockedError(f"robots.txt disallows {url}")
        host = urlsplit(url).netloc

        def _wait(state: RetryCallState) -> float:
            exc = state.outcome.exception() if state.outcome else None
            if isinstance(exc, _RetryableStatus):
                ra = _retry_after_seconds(exc.response)
                if ra is not None:
                    return min(ra, 300.0)
            return wait_exponential_jitter(multiplier=2, max=60)(state)

        def _do() -> httpx.Response:
            self._throttle(host)
            self.request_count += 1
            resp = self._client.request(method, url, **kwargs)
            if resp.status_code in _RETRY_STATUSES:
                raise _RetryableStatus(resp)
            return resp

        retrying = Retrying(
            stop=stop_after_attempt(max(1, self.settings.max_retries)),
            wait=_wait,
            sleep=self._sleep,
            retry=retry_if_exception(
                lambda e: isinstance(e, (_RetryableStatus, httpx.TransportError))
            ),
            reraise=True,
        )
        try:
            resp = retrying(_do)
        except _RetryableStatus as e:
            raise FetchError(str(e)) from e
        except httpx.HTTPError as e:
            raise FetchError(f"{type(e).__name__} for {url}: {e}") from e

        if resp.status_code in (401, 403):
            raise BlockedError(f"HTTP {resp.status_code} for {url}")
        if resp.status_code == 202 and any(m in resp.text[:5000] for m in _CHALLENGE_MARKERS):
            raise BlockedError(f"bot challenge served for {url}")
        return resp

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        """GET that returns any response status (see ``request``)."""
        return self.request("GET", url, **kwargs)

    def get_ok(self, url: str, **kwargs: Any) -> httpx.Response:
        """GET that raises ``FetchError`` for status >= 400."""
        resp = self.get(url, **kwargs)
        if resp.status_code >= 400:
            raise FetchError(f"HTTP {resp.status_code} for {url}")
        return resp

    def post_json(self, url: str, payload: Any, **kwargs: Any) -> httpx.Response:
        """POST ``payload`` as JSON; raises ``FetchError`` for status >= 400."""
        resp = self.request("POST", url, json=payload, **kwargs)
        if resp.status_code >= 400:
            raise FetchError(f"HTTP {resp.status_code} for {url}: {resp.text[:200]}")
        return resp
