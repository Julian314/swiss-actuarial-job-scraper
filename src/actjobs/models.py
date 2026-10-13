"""Core data types shared by sources, pipeline, storage and the public service API."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class Seniority(StrEnum):
    """Career level of a posting, derived from title and description signals.

    ``UNSPECIFIED`` means no signal was found; the default digest treats it as possibly
    entry-level.
    """

    INTERN = "intern"
    WORKING_STUDENT = "working_student"
    TRAINEE = "trainee"
    GRADUATE = "graduate"
    JUNIOR = "junior"
    UNSPECIFIED = "unspecified"
    SENIOR = "senior"
    LEAD = "lead"


# Levels open to students and recent graduates. If a title matches any of them, it wins over
# senior/lead (see ``Classifier.seniority``).
ENTRY_LEVEL = frozenset(
    {
        Seniority.INTERN,
        Seniority.WORKING_STUDENT,
        Seniority.TRAINEE,
        Seniority.GRADUATE,
        Seniority.JUNIOR,
    }
)


class Category(StrEnum):
    """Job family. Ties are broken in this order (see ``classify._CAT_PRIORITY``)."""

    ACTUARIAL = "actuarial"
    UNDERWRITING = "underwriting"
    RISK_MANAGEMENT = "risk_management"
    QUANT_ALM = "quant_alm"
    INSURANCE_FINANCE = "insurance_finance"
    PENSION = "pension"
    DATA_ANALYTICS = "data_analytics"
    OTHER = "other"


class Sector(StrEnum):
    """Employer sector from the company registry; feeds the classifier's sector bonus."""

    INSURANCE = "insurance"
    REINSURANCE = "reinsurance"
    HEALTH_INSURANCE = "health_insurance"
    PENSION_FUND = "pension_fund"
    BANK = "bank"
    CONSULTING = "consulting"
    REGULATOR = "regulator"
    OTHER = "other"


# Sectors that count as "insurance industry" (currently unused; kept for analysis code).
INSURANCE_SECTORS = frozenset(
    {Sector.INSURANCE, Sector.REINSURANCE, Sector.HEALTH_INSURANCE, Sector.PENSION_FUND}
)


class SourceStatus(StrEnum):
    """Health of one source in one run; stored in ``source_runs.status``."""

    OK = "ok"
    DEGRADED = "degraded"  # finished, but some requests failed
    UNHEALTHY = "unhealthy"  # finished, but result count looks implausible
    BLOCKED = "blocked"  # robots.txt disallow, 403, captcha
    FAILED = "failed"

    @property
    def allows_closing(self) -> bool:
        """Only a fully trustworthy run may be used to infer that postings disappeared."""
        return self is SourceStatus.OK


@dataclass(slots=True)
class RawLocation:
    """A structured location as delivered by a source (all fields optional)."""

    city: str | None = None
    canton: str | None = None
    postal_code: str | None = None
    country: str | None = None  # ISO 3166-1 alpha-2 when known


@dataclass(slots=True)
class RawJob:
    """A posting exactly as one source sees it, before normalization."""

    source: str
    source_job_id: str
    url: str
    title: str
    company: str | None = None
    location_text: str | None = None
    locations: list[RawLocation] = field(default_factory=list)
    posted_at: datetime | None = None
    description: str | None = None  # plain text
    workload_min: int | None = None
    workload_max: int | None = None
    languages: list[str] = field(default_factory=list)
    # Free-form hints, e.g. {"category_hint": "actuarial"} for a board's actuarial category.
    hints: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ResolvedLocation:
    """Result of ``pipeline.location.resolve_location``."""

    is_swiss: bool | None  # None = could not tell
    country: str | None = None
    canton: str | None = None
    city: str | None = None
    postal_code: str | None = None
    remote: bool = False


@dataclass(slots=True)
class Classification:
    """Result of ``Classifier.classify``, possibly adjusted by the local LLM.

    ``is_relevant`` and ``is_borderline`` are mutually exclusive unless the LLM rejected a
    borderline job, in which case it stays borderline. ``matched_terms`` lists every rule
    hit as ``title:``, ``desc:``, ``exclude:``, ``hint:`` or ``sector:`` entries.
    """

    relevance_score: float
    is_relevant: bool
    is_borderline: bool
    category: Category
    seniority: Seniority
    employment_type: str | None
    matched_terms: list[str]
    vetoed: bool = False
    llm_verdict: dict[str, Any] | None = None


@dataclass(slots=True)
class JobRecord:
    """A stored, deduplicated job as returned by the service API.

    ``title`` is the cleaned display title, ``url`` prefers the employer's own listing, and
    ``sources`` lists every source that has carried the job.
    """

    id: int
    title: str
    company: str | None
    sector: str | None
    city: str | None
    canton: str | None
    url: str | None
    category: str
    seniority: str
    relevance_score: float
    is_relevant: bool
    workload_min: int | None
    workload_max: int | None
    employment_type: str | None
    languages_required: list[str]
    posted_at: str | None
    first_seen_at: str
    last_seen_at: str
    status: str
    sources: list[str]
