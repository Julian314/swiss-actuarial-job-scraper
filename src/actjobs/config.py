"""Configuration loading.

Layout (all paths relative to the *project root*, i.e. the parent of the config directory):

    config/settings.toml   general settings, sources, output filters, LLM
    config/companies.yaml  company registry (sector, aliases, career-site adapters)
    config/keywords.yaml   classification rules

The settings file is found via ``--config``, the ``ACTJOBS_CONFIG`` env var, or
``./config/settings.toml``.
"""

from __future__ import annotations

import hashlib
import os
import tomllib
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from actjobs.models import Category, Sector, Seniority


class _Model(BaseModel):
    """Base for settings sections: unknown keys are errors, so typos fail loudly."""

    model_config = ConfigDict(extra="forbid")


class GeneralSettings(_Model):
    """``[general]``: paths (relative to the project root), timezone, Liechtenstein."""

    db_path: Path = Path("data/jobs.db")
    log_dir: Path = Path("logs")
    report_dir: Path = Path("reports")
    timezone: str = "Europe/Zurich"
    include_liechtenstein: bool = False


class ScheduleSettings(_Model):
    """``[schedule]``: daily run time for ``actjobs schedule``."""

    time: str = "07:00"  # local time in general.timezone
    run_on_start_if_missed: bool = True

    @field_validator("time")
    @classmethod
    def _check_time(cls, v: str) -> str:
        hh, mm = v.split(":")
        if not (0 <= int(hh) < 24 and 0 <= int(mm) < 60):
            raise ValueError(f"invalid time {v!r}")
        return v


class HttpSettings(_Model):
    """``[http]``: politeness and retry behaviour of ``HttpClient``."""

    user_agent: str = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0 Safari/537.36 actjobs/0.1"
    )
    min_delay_seconds: float = 2.5  # per host
    # Domains whose subdomains share one rate limit, mapped to the delay for that shared bucket.
    # All Workday tenants (acme.wd3.myworkdayjobs.com, ...) sit behind the same edge, which
    # limits per client IP, so they must be spaced as one site.
    domain_delays: dict[str, float] = Field(default_factory=lambda: {"myworkdayjobs.com": 5.0})
    timeout_seconds: float = 30.0
    max_retries: int = 4
    respect_robots: bool = True


class LifecycleSettings(_Model):
    """``[lifecycle]``: when jobs close and when a source counts as unhealthy."""

    close_after_missed_runs: int = 3
    verify_before_close: bool = True  # re-check relevant postings' detail pages before closing
    health_window_runs: int = 7
    health_min_ratio: float = 0.3  # fetched < ratio * rolling mean -> unhealthy


class OutputSettings(_Model):
    """``[output]``: what the digest and default queries show (storage is unaffected)."""

    seniorities: list[Seniority] = Field(
        default_factory=lambda: [
            Seniority.INTERN,
            Seniority.WORKING_STUDENT,
            Seniority.TRAINEE,
            Seniority.GRADUATE,
            Seniority.JUNIOR,
            Seniority.UNSPECIFIED,
        ]
    )
    categories: list[Category] = Field(default_factory=list)  # empty = all
    cantons: list[str] = Field(default_factory=list)  # empty = all
    languages: list[str] = Field(default_factory=list)  # hide jobs requiring other languages
    min_workload: int = 0  # hide jobs whose max workload is below this
    include_borderline: bool = False
    console: bool = True
    markdown: bool = True


class DiscordSettings(_Model):
    """``[discord]``: optional webhook digest."""

    webhook_url: str = ""  # or env ACTJOBS_DISCORD_WEBHOOK
    channel_key: str = "discord-webhook"


class LLMSettings(_Model):
    """``[llm]``: optional local model that settles borderline classifications."""

    enabled: bool = False
    backend: Literal["ollama", "openai_compatible"] = "ollama"
    base_url: str = "http://localhost:11434"
    model: str = "qwen2.5:7b-instruct"
    api_key: str = ""  # some OpenAI-compatible local servers want a dummy key
    timeout_seconds: float = 90.0
    max_jobs_per_run: int = 50


class JobCloudSearch(_Model):
    """One listing to crawl on jobs.ch / jobup.ch."""

    path: str  # e.g. "/de/stellenangebote/banking-versicherungswesen/aktuariat-mathematik/"
    term: str | None = None
    kind: Literal["category", "keyword"] = "keyword"
    category_hint: Category | None = None
    max_pages: int | None = None


class JobCloudSiteSettings(_Model):
    """``[jobcloud."<name>"]``: one JobCloud board (jobs.ch, jobup.ch)."""

    enabled: bool = True
    base_url: str
    detail_path: str  # e.g. "/de/stellenangebote/detail/{id}/"
    max_pages: int = 10
    searches: list[JobCloudSearch]


class Settings(_Model):
    """The whole ``settings.toml``."""

    general: GeneralSettings = Field(default_factory=GeneralSettings)
    schedule: ScheduleSettings = Field(default_factory=ScheduleSettings)
    http: HttpSettings = Field(default_factory=HttpSettings)
    lifecycle: LifecycleSettings = Field(default_factory=LifecycleSettings)
    output: OutputSettings = Field(default_factory=OutputSettings)
    discord: DiscordSettings = Field(default_factory=DiscordSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    jobcloud: dict[str, JobCloudSiteSettings] = Field(default_factory=dict)


class CareerSite(_Model):
    """How to read one employer's own career site.

    ``type`` selects the adapter (``sources._COMPANY_ADAPTERS``); every other key is passed to
    the adapter's constructor as a dict.
    """

    model_config = ConfigDict(extra="allow")  # adapter-specific parameters
    type: Literal["successfactors", "workday", "smartrecruiters", "greenhouse", "lever", "html"]
    enabled: bool = True


class Company(_Model):
    """One entry of ``companies.yaml``. Aliases ending in ``*`` are prefix matches."""

    key: str
    name: str
    sector: Sector = Sector.OTHER
    aliases: list[str] = Field(default_factory=list)
    website: str | None = None
    careers: CareerSite | None = None


class AppConfig(BaseModel):
    """Everything loaded from the config directory."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    root: Path
    settings_path: Path
    settings: Settings
    companies: list[Company]
    keywords: dict[str, Any]
    keywords_hash: str

    def path(self, p: Path) -> Path:
        """Resolve a configured path against the project root unless it is absolute."""
        return p if p.is_absolute() else (self.root / p)

    @property
    def db_path(self) -> Path:
        """Absolute path of the SQLite database."""
        return self.path(self.settings.general.db_path)


def default_settings_path() -> Path:
    """``$ACTJOBS_CONFIG`` if set, else ``./config/settings.toml``."""
    env = os.environ.get("ACTJOBS_CONFIG")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.cwd() / "config" / "settings.toml").resolve()


def load_config(settings_path: Path | str | None = None) -> AppConfig:
    """Load and validate the settings, company registry and keyword rules.

    Args:
        settings_path: Path to ``settings.toml``. Defaults to ``default_settings_path()``.
            ``companies.yaml`` and ``keywords.yaml`` are read from the same directory.

    Returns:
        The validated configuration. ``keywords_hash`` is the first 8 hex chars of the SHA-1
        of ``keywords.yaml`` and becomes part of ``Classifier.version``.

    Raises:
        FileNotFoundError: The settings file does not exist.
        pydantic.ValidationError: A setting has the wrong type or an unknown key.
        ValueError: ``companies.yaml`` contains duplicate keys.
    """
    sp = Path(settings_path).expanduser().resolve() if settings_path else default_settings_path()
    if not sp.is_file():
        raise FileNotFoundError(
            f"settings file not found: {sp} (pass --config or set ACTJOBS_CONFIG)"
        )
    config_dir = sp.parent
    root = config_dir.parent
    with sp.open("rb") as f:
        settings = Settings.model_validate(tomllib.load(f))

    companies_path = config_dir / "companies.yaml"
    companies: list[Company] = []
    if companies_path.is_file():
        data = yaml.safe_load(companies_path.read_text(encoding="utf-8")) or {}
        companies = [Company.model_validate(c) for c in data.get("companies", [])]
        keys = [c.key for c in companies]
        dupes = {k for k in keys if keys.count(k) > 1}
        if dupes:
            raise ValueError(f"duplicate company keys in companies.yaml: {sorted(dupes)}")

    keywords_path = config_dir / "keywords.yaml"
    kw_text = keywords_path.read_text(encoding="utf-8")
    keywords = yaml.safe_load(kw_text)

    return AppConfig(
        root=root,
        settings_path=sp,
        settings=settings,
        companies=companies,
        keywords=keywords,
        keywords_hash=hashlib.sha1(kw_text.encode()).hexdigest()[:8],
    )
