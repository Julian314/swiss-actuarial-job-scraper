"""Polite HTTP client: per-host rate limiting, robots.txt (RFC 9309), retries with backoff.

Rate limiting works on *buckets*. Normally a bucket is one host, but hosts under a domain listed
in ``[http].domain_delays`` share one bucket: all Workday tenants (``*.myworkdayjobs.com``) are
served by the same infrastructure, which counts requests per client IP across tenants.
"""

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
_MAX_WAIT_SECONDS = 300.0
"""Upper bound for any single retry wait, including a server-sent ``Retry-After``."""
_RATE_LIMIT_FIRST_WAIT = 30.0
"""First wait after a 429 without ``Retry-After``; doubles per attempt (30, 60, 120 s...).

Rate-limit windows are typically a minute long, so the short exponential backoff used for 5xx
errors (2, 4, 8 s) would just retry into the same window and fail again.
"""
_MAX_PENALTY_DELAY = 60.0
"""A bucket slowed down after 429s is never spaced more than this (unless configured higher)."""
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

    Every request is checked against robots.txt (cached per origin) and spaced from the previous
    request to the same *bucket*: the host itself (``min_delay_seconds``), or a shared domain
    from ``domain_delays`` (its own delay). Requests are retried on 408/425/429/5xx and transport
    errors: ``Retry-After`` wins if present; a bare 429 waits 30, 60, 120 s...; anything else uses
    short exponential backoff. After a 429 the bucket's delay is doubled for the rest of the run
    (the client lives for one run), so later requests stay under the limit.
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
        self._last_request: dict[str, float] = {}  # bucket -> clock time of last request
        self._penalty: dict[str, float] = {}  # bucket -> delay multiplier after 429s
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
    def _bucket(self, host: str) -> tuple[str, float]:
        """The rate-limit bucket of ``host`` and that bucket's base delay in seconds.

        ``host`` is a netloc such as ``marsh.wd1.myworkdayjobs.com`` (a port is ignored for
        matching). A host equal to, or a subdomain of, a ``domain_delays`` entry belongs to
        that domain's shared bucket; any other host is its own bucket.
        """
        hostname = host.rsplit("@", 1)[-1].split(":", 1)[0].lower()
        for domain, delay in self.settings.domain_delays.items():
            domain = domain.lower()
            if hostname == domain or hostname.endswith("." + domain):
                return domain, delay
        return host, self.settings.min_delay_seconds

    def _delay_for(self, bucket: str, base: float) -> float:
        """The current delay of ``bucket``: its base delay, slowed down after 429s."""
        penalty = self._penalty.get(bucket, 1.0)
        if penalty == 1.0:
            return base
        return min(base * penalty, max(base, _MAX_PENALTY_DELAY))

    def _throttle(self, host: str) -> None:
        """Sleep until the bucket's delay has passed since the last request to that bucket."""
        bucket, base = self._bucket(host)
        last = self._last_request.get(bucket)
        if last is not None:
            wait = self._delay_for(bucket, base) - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_request[bucket] = self._clock()

    def _slow_down(self, host: str) -> None:
        """Double the delay of ``host``'s bucket for the rest of this client's life (one run)."""
        bucket, base = self._bucket(host)
        self._penalty[bucket] = self._penalty.get(bucket, 1.0) * 2
        log.warning(
            "rate limited by %s: spacing requests to %s by %.0f s from now on",
            host,
            bucket,
            self._delay_for(bucket, base),
        )

    # --------------------------------------------------------------- requests
    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Send a request with robots.txt check, throttling and retries.

        Args:
            method: HTTP method.
            url: Absolute URL.
            **kwargs: Passed to ``httpx.Client.request`` (``params``, ``json``, ``headers``...).

        Retries (see the class docstring) are logged at WARNING level with the status, the
        attempt number and the wait, so a failing source shows *how* it failed in the log.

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
            """How long to wait before the next attempt."""
            exc = state.outcome.exception() if state.outcome else None
            if isinstance(exc, _RetryableStatus):
                ra = _retry_after_seconds(exc.response)
                if ra is not None:
                    return min(ra, _MAX_WAIT_SECONDS)
                if exc.response.status_code == 429:
                    wait = _RATE_LIMIT_FIRST_WAIT * 2 ** (state.attempt_number - 1)
                    return min(wait, _MAX_WAIT_SECONDS)
            return wait_exponential_jitter(multiplier=2, max=60)(state)

        def _log_retry(state: RetryCallState) -> None:
            """Log each retry, e.g. ``HTTP 429 for <url>; attempt 1/4 failed, retrying in 30 s``."""
            exc = state.outcome.exception() if state.outcome else None
            wait = state.next_action.sleep if state.next_action else 0.0
            log.warning(
                "%s; attempt %d/%d failed, retrying in %.0f s",
                exc,
                state.attempt_number,
                max(1, self.settings.max_retries),
                wait,
            )

        def _do() -> httpx.Response:
            self._throttle(host)
            self.request_count += 1
            resp = self._client.request(method, url, **kwargs)
            if resp.status_code == 429:
                self._slow_down(host)
            if resp.status_code in _RETRY_STATUSES:
                raise _RetryableStatus(resp)
            return resp

        retrying = Retrying(
            stop=stop_after_attempt(max(1, self.settings.max_retries)),
            wait=_wait,
            sleep=self._sleep,
            before_sleep=_log_retry,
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
