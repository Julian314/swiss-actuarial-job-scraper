"""Core data types shared by sources, pipeline, storage and the public service API."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class Seniority(StrEnum):
    INTERN = "intern"
    WORKING_STUDENT = "working_student"
    TRAINEE = "trainee"
    GRADUATE = "graduate"
    JUNIOR = "junior"
    UNSPECIFIED = "unspecified"
    SENIOR = "senior"
    LEAD = "lead"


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
    ACTUARIAL = "actuarial"
    UNDERWRITING = "underwriting"
    RISK_MANAGEMENT = "risk_management"
    QUANT_ALM = "quant_alm"
    INSURANCE_FINANCE = "insurance_finance"
    PENSION = "pension"
    DATA_ANALYTICS = "data_analytics"
    OTHER = "other"


class Sector(StrEnum):
    INSURANCE = "insurance"
    REINSURANCE = "reinsurance"
    HEALTH_INSURANCE = "health_insurance"
    PENSION_FUND = "pension_fund"
    BANK = "bank"
    CONSULTING = "consulting"
    REGULATOR = "regulator"
    OTHER = "other"


INSURANCE_SECTORS = frozenset(
    {Sector.INSURANCE, Sector.REINSURANCE, Sector.HEALTH_INSURANCE, Sector.PENSION_FUND}
)


class SourceStatus(StrEnum):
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
    is_swiss: bool | None  # None = could not tell
    country: str | None = None
    canton: str | None = None
    city: str | None = None
    postal_code: str | None = None
    remote: bool = False


@dataclass(slots=True)
class Classification:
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
    """A stored, deduplicated job as returned by the service API."""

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
