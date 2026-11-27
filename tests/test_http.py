import httpx
import pytest
import respx

from actjobs.config import HttpSettings
from actjobs.http import BlockedError, FetchError, HttpClient


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def client(clock: FakeClock | None = None, **kw) -> HttpClient:
    clock = clock or FakeClock()
    settings = HttpSettings(user_agent="actjobs-test", min_delay_seconds=2.0, max_retries=3, **kw)
    return HttpClient(settings, sleep=clock.sleep, clock=clock)


@respx.mock
def test_robots_disallow_blocks() -> None:
    respx.get("https://ex.ch/robots.txt").respond(200, text="User-agent: *\nDisallow: /api/\n")
    ok = respx.get("https://ex.ch/jobs").respond(200, text="ok")
    with client() as c:
        assert c.get("https://ex.ch/jobs").text == "ok"
        with pytest.raises(BlockedError):
            c.get("https://ex.ch/api/search")
    assert ok.called


@respx.mock
def test_robots_404_allows_everything() -> None:
    respx.get("https://ex.ch/robots.txt").respond(404)
    respx.get("https://ex.ch/api/x").respond(200, text="fine")
    with client() as c:
        assert c.get("https://ex.ch/api/x").text == "fine"


@respx.mock
def test_robots_5xx_disallows() -> None:
    respx.get("https://ex.ch/robots.txt").respond(503)
    with client() as c, pytest.raises(BlockedError):
        c.get("https://ex.ch/jobs")


@respx.mock
def test_robots_can_be_disabled() -> None:
    route = respx.get("https://ex.ch/api/x").respond(200)
    with client(respect_robots=False) as c:
        c.get("https://ex.ch/api/x")
    assert route.called


@respx.mock
def test_rate_limit_per_host() -> None:
    respx.get("https://a.ch/robots.txt").respond(404)
    respx.get("https://b.ch/robots.txt").respond(404)
    respx.get("https://a.ch/1").respond(200)
    respx.get("https://a.ch/2").respond(200)
    respx.get("https://b.ch/1").respond(200)
    clock = FakeClock()
    with client(clock) as c:
        c.get("https://a.ch/1")  # robots + page: one wait of 2s between them
        c.get("https://b.ch/1")  # other host: robots + page
        c.get("https://a.ch/2")  # a.ch again: already 2s+ elapsed via b.ch waits? no -> wait
    assert all(s <= 2.0 for s in clock.sleeps)
    assert sum(clock.sleeps) >= 4.0


@respx.mock
def test_retries_on_503_then_succeeds() -> None:
    respx.get("https://ex.ch/robots.txt").respond(404)
    route = respx.get("https://ex.ch/jobs").mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(429, headers={"Retry-After": "1"}),
            httpx.Response(200, text="ok"),
        ]
    )
    with client() as c:
        assert c.get("https://ex.ch/jobs").text == "ok"
    assert route.call_count == 3


@respx.mock
def test_retries_exhausted_raises_fetch_error() -> None:
    respx.get("https://ex.ch/robots.txt").respond(404)
    respx.get("https://ex.ch/jobs").respond(500)
    with client() as c, pytest.raises(FetchError):
        c.get("https://ex.ch/jobs")


@respx.mock
def test_403_is_blocked() -> None:
    respx.get("https://ex.ch/robots.txt").respond(404)
    respx.get("https://ex.ch/jobs").respond(403)
    with client() as c, pytest.raises(BlockedError):
        c.get("https://ex.ch/jobs")


@respx.mock
def test_transport_error_retried() -> None:
    respx.get("https://ex.ch/robots.txt").respond(404)
    route = respx.get("https://ex.ch/jobs").mock(
        side_effect=[httpx.ConnectError("boom"), httpx.Response(200, text="ok")]
    )
    with client() as c:
        assert c.get("https://ex.ch/jobs").text == "ok"
    assert route.call_count == 2


# ------------------------------------------------------------ shared buckets and 429 handling
WD_A = "https://aig.wd1.myworkdayjobs.com"
WD_B = "https://marsh.wd1.myworkdayjobs.com"


def _no_robots(*origins: str) -> None:
    for origin in origins:
        respx.get(f"{origin}/robots.txt").respond(404)


@respx.mock
def test_workday_tenants_share_one_bucket() -> None:
    _no_robots(WD_A, WD_B)
    respx.get(f"{WD_A}/jobs").respond(200)
    respx.get(f"{WD_B}/jobs").respond(200)
    clock = FakeClock()
    with client(clock, domain_delays={"myworkdayjobs.com": 5.0}) as c:
        c.get(f"{WD_A}/jobs")  # robots (no wait) + page (waits 5 s)
        clock.sleeps.clear()
        c.get(f"{WD_B}/jobs")  # other tenant, same bucket: robots must wait 5 s again
    assert clock.sleeps and clock.sleeps[0] == pytest.approx(5.0)


@respx.mock
def test_unrelated_hosts_keep_min_delay() -> None:
    _no_robots("https://ex.ch")
    respx.get("https://ex.ch/jobs").respond(200)
    clock = FakeClock()
    with client(clock, domain_delays={"myworkdayjobs.com": 5.0}) as c:
        c.get("https://ex.ch/jobs")
    assert clock.sleeps == [pytest.approx(2.0)]


@respx.mock
def test_bare_429_waits_long_then_succeeds() -> None:
    _no_robots("https://ex.ch")
    route = respx.get("https://ex.ch/jobs").mock(
        side_effect=[httpx.Response(429), httpx.Response(200, text="ok")]
    )
    clock = FakeClock()
    with client(clock) as c:
        assert c.get("https://ex.ch/jobs").text == "ok"
    assert route.call_count == 2
    assert 30.0 in clock.sleeps


@respx.mock
def test_429_with_retry_after_uses_it() -> None:
    _no_robots("https://ex.ch")
    respx.get("https://ex.ch/jobs").mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200)]
    )
    clock = FakeClock()
    with client(clock) as c:
        c.get("https://ex.ch/jobs")
    assert 7.0 in clock.sleeps
    assert 30.0 not in clock.sleeps


@respx.mock
def test_429_slows_down_the_bucket_for_the_rest_of_the_run() -> None:
    _no_robots("https://ex.ch")
    respx.get("https://ex.ch/1").mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "0"}), httpx.Response(200)]
    )
    respx.get("https://ex.ch/2").respond(200)
    clock = FakeClock()
    with client(clock) as c:
        c.get("https://ex.ch/1")
        clock.sleeps.clear()
        c.get("https://ex.ch/2")
    assert clock.sleeps == [pytest.approx(4.0)]  # 2 s base delay, doubled after the 429


@respx.mock
def test_slow_down_is_capped() -> None:
    _no_robots("https://ex.ch")
    respx.get("https://ex.ch/jobs").respond(429, headers={"Retry-After": "0"})
    clock = FakeClock()
    with client(clock) as c:
        for _ in range(4):  # 4 calls x 3 attempts = 12 doublings of the 2 s delay
            with pytest.raises(FetchError):
                c.get("https://ex.ch/jobs")
    assert max(clock.sleeps) <= 60.0
