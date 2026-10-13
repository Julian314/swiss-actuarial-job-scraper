from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from actjobs.config import AppConfig, load_config

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"

TEST_SETTINGS = """
[general]
db_path = "data/jobs.db"
log_dir = "logs"
report_dir = "reports"

[http]
user_agent = "actjobs-test"
min_delay_seconds = 0
max_retries = 2

[lifecycle]
close_after_missed_runs = 2
verify_before_close = true

[output]
console = false
markdown = true

[jobcloud."jobs.ch"]
base_url = "https://www.jobs.ch"
detail_path = "/de/stellenangebote/detail/{id}/"
max_pages = 3

[[jobcloud."jobs.ch".searches]]
path = "/de/stellenangebote/banking-versicherungswesen/aktuariat-mathematik/"
kind = "category"
category_hint = "actuarial"

[[jobcloud."jobs.ch".searches]]
path = "/de/stellenangebote/"
term = "aktuar"
max_pages = 2
"""


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A throw-away project dir with the real keywords/companies and a small settings file."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    shutil.copy(ROOT / "config" / "keywords.yaml", cfg_dir / "keywords.yaml")
    shutil.copy(ROOT / "config" / "companies.yaml", cfg_dir / "companies.yaml")
    (cfg_dir / "settings.toml").write_text(TEST_SETTINGS, encoding="utf-8")
    return tmp_path


@pytest.fixture
def app_config(project: Path) -> AppConfig:
    cfg = load_config(project / "config" / "settings.toml")
    # Company career sites are tested separately; keep pipeline tests to jobs.ch.
    for c in cfg.companies:
        c.careers = None
    return cfg


@pytest.fixture
def keywords() -> dict:
    import yaml

    return yaml.safe_load((ROOT / "config" / "keywords.yaml").read_text(encoding="utf-8"))


class FakeJobsCh:
    """Routes httpx requests for www.jobs.ch to fixtures; tests mutate it between runs."""

    ROBOTS = "User-agent: *\nDisallow: /api/\nDisallow: /de/stellenangebote/detail/*/*/*\n"

    def __init__(self) -> None:
        import json

        from actjobs.sources.base import extract_assigned_json

        self._json = json
        self.pages = {
            "category": extract_assigned_json(
                fixture_text("jobsch_category_aktuariat.html"), "__INIT__"
            ),
            "p1": extract_assigned_json(fixture_text("jobsch_search_aktuar_p1.html"), "__INIT__"),
            "p2": extract_assigned_json(fixture_text("jobsch_search_aktuar_p2.html"), "__INIT__"),
        }
        self.removed_ids: set[str] = set()
        self.gone_ids: set[str] = set()
        self.fail_category = False
        self.robots = self.ROBOTS
        self.requests: list[str] = []

    def _listing(self, key: str):
        import copy

        import httpx

        state = copy.deepcopy(self.pages[key])
        main = state["vacancy"]["results"]["main"]
        main["results"] = [r for r in main["results"] if r["id"] not in self.removed_ids]
        body = f"<html><script>window.__INIT__ = {self._json.dumps(state)};</script></html>"
        return httpx.Response(200, text=body)

    def ids(self, key: str) -> list[str]:
        return [r["id"] for r in self.pages[key]["vacancy"]["results"]["main"]["results"]]

    def titles(self) -> dict[str, str]:
        out = {}
        for key in self.pages:
            for r in self.pages[key]["vacancy"]["results"]["main"]["results"]:
                out[r["id"]] = r["title"]
        return out

    def __call__(self, request):
        import httpx

        url = request.url
        self.requests.append(str(url))
        path, params = url.path, dict(url.params)
        if path == "/robots.txt":
            return httpx.Response(200, text=self.robots)
        if path == "/de/stellenangebote/banking-versicherungswesen/aktuariat-mathematik/":
            if self.fail_category:
                return httpx.Response(500)
            return self._listing("category")
        if path == "/de/stellenangebote/" and params.get("term") == "aktuar":
            return self._listing("p2" if params.get("page") == "2" else "p1")
        if path.startswith("/de/stellenangebote/detail/"):
            job_id = path.rstrip("/").rsplit("/", 1)[-1]
            if job_id in self.gone_ids:
                return httpx.Response(404, text=fixture_text("jobsch_detail_notfound.html"))
            if job_id == "6a75a11c-5777-4e25-84a7-0041c3cce221":
                return httpx.Response(200, text=fixture_text("jobsch_detail_valucor.html"))
            title = self.titles().get(job_id, "Job")
            ld = self._json.dumps(
                {
                    "@context": "https://schema.org",
                    "@type": "JobPosting",
                    "title": title,
                    "description": f"<p>Beschreibung für {title}.</p>",
                }
            )
            server = self._json.dumps({"server": {"notFound": False, "gone": False}})
            body = (
                f'<html><head><script type="application/ld+json">{ld}</script></head>'
                f"<body><script>window.__INIT__ = {server};</script></body></html>"
            )
            return httpx.Response(200, text=body)
        return httpx.Response(404, text="not found")


@pytest.fixture
def jobsch():
    import respx

    site = FakeJobsCh()
    with respx.mock(assert_all_called=False) as mock:
        mock.route(host="www.jobs.ch").mock(side_effect=site)
        yield site
