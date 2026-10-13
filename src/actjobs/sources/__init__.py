"""Source registry: builds adapter instances from settings.toml and companies.yaml."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from actjobs.config import AppConfig, Company
from actjobs.sources.base import Source, SourceContext
from actjobs.sources.generic_html import GenericHtmlSource
from actjobs.sources.jobcloud import JobCloudSource
from actjobs.sources.public_apis import GreenhouseSource, LeverSource, SmartRecruitersSource
from actjobs.sources.successfactors import SuccessFactorsSource
from actjobs.sources.workday import WorkdaySource

__all__ = ["Source", "SourceContext", "build_sources"]

_COMPANY_ADAPTERS: dict[str, Callable[[Company, dict[str, Any]], Source]] = {
    "successfactors": SuccessFactorsSource,
    "workday": WorkdaySource,
    "smartrecruiters": SmartRecruitersSource,
    "greenhouse": GreenhouseSource,
    "lever": LeverSource,
    "html": GenericHtmlSource,
}


def build_sources(cfg: AppConfig, only: list[str] | None = None) -> list[Source]:
    """Instantiate all enabled sources: job boards first, then employer career sites.

    Args:
        cfg: Loaded configuration.
        only: Optional source names to restrict to (e.g. ``["jobs.ch", "company:swiss-re"]``).

    Returns:
        Sources in run order.

    Raises:
        ValueError: A name in ``only`` is unknown or disabled.
    """
    sources: list[Source] = []
    for name, site in cfg.settings.jobcloud.items():
        if site.enabled:
            sources.append(JobCloudSource(name, site))
    for company in cfg.companies:
        careers = company.careers
        if careers is None or not careers.enabled:
            continue
        params = careers.model_dump(exclude={"type", "enabled"})
        sources.append(_COMPANY_ADAPTERS[careers.type](company, params))
    if only:
        wanted = set(only)
        unknown = wanted - {s.name for s in sources}
        if unknown:
            raise ValueError(
                f"unknown or disabled source(s): {', '.join(sorted(unknown))}. "
                f"Available: {', '.join(s.name for s in sources)}"
            )
        sources = [s for s in sources if s.name in wanted]
    return sources
