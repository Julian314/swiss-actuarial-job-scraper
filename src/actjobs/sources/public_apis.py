"""ATS providers with documented public job-board APIs: SmartRecruiters, Greenhouse, Lever."""

from __future__ import annotations

import html as htmllib
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from actjobs.config import Company
from actjobs.http import BlockedError, FetchError
from actjobs.models import RawJob, RawLocation
from actjobs.pipeline.normalize import html_to_text, parse_iso_datetime
from actjobs.sources.base import Source, SourceContext


class SmartRecruitersSource(Source):
    """``careers: {type: smartrecruiters, company_id: AcmeAG}`` (only CH postings are requested)."""

    supports_detail = True

    def __init__(self, company: Company, cfg: dict[str, Any]) -> None:
        self.company = company
        self.name = f"company:{company.key}"
        self.company_id = str(cfg["company_id"])
        self.api = f"https://api.smartrecruiters.com/v1/companies/{self.company_id}/postings"
        self.default_country = "CH"  # we request country=ch

    def fetch(self, ctx: SourceContext) -> Iterator[RawJob]:
        offset, limit = 0, 100
        while True:
            try:
                data = ctx.http.get_ok(
                    self.api, params={"country": "ch", "limit": limit, "offset": offset}
                ).json()
            except BlockedError:
                raise
            except (FetchError, ValueError) as e:
                ctx.error(f"{self.name}: {e}")
                return
            content = data.get("content") or []
            for p in content:
                loc = p.get("location") or {}
                yield RawJob(
                    source=self.name,
                    source_job_id=str(p["id"]),
                    url=f"https://jobs.smartrecruiters.com/{self.company_id}/{p['id']}",
                    title=str(p.get("name", "")).strip(),
                    company=self.company.name,
                    location_text=loc.get("fullLocation") or loc.get("city"),
                    locations=[
                        RawLocation(
                            city=loc.get("city"),
                            postal_code=loc.get("postalCode"),
                            country=(loc.get("country") or "").upper() or None,
                        )
                    ],
                    posted_at=parse_iso_datetime(p.get("releasedDate")),
                    raw={"id": p["id"], "remote": loc.get("remote")},
                )
            offset += limit
            if not content or offset >= int(data.get("totalFound") or 0):
                return

    def fetch_detail(self, ctx: SourceContext, job: RawJob) -> None:
        data = ctx.http.get_ok(f"{self.api}/{job.source_job_id}").json()
        sections = ((data.get("jobAd") or {}).get("sections")) or {}
        parts = [
            (sections.get(k) or {}).get("text") or ""
            for k in (
                "companyDescription",
                "jobDescription",
                "qualifications",
                "additionalInformation",
            )
        ]
        job.description = html_to_text("\n".join(p for p in parts if p)) or None

    def is_still_open(self, ctx: SourceContext, source_job_id: str, url: str) -> bool | None:
        try:
            resp = ctx.http.get(f"{self.api}/{source_job_id}")
        except FetchError:
            return None
        return False if resp.status_code == 404 else (True if resp.status_code == 200 else None)


class GreenhouseSource(Source):
    """``careers: {type: greenhouse, board: acme}`` (descriptions come with the listing)."""

    def __init__(self, company: Company, cfg: dict[str, Any]) -> None:
        self.company = company
        self.name = f"company:{company.key}"
        self.board = str(cfg["board"])

    def fetch(self, ctx: SourceContext) -> Iterator[RawJob]:
        url = f"https://boards-api.greenhouse.io/v1/boards/{self.board}/jobs"
        try:
            data = ctx.http.get_ok(url, params={"content": "true"}).json()
        except BlockedError:
            raise
        except (FetchError, ValueError) as e:
            ctx.error(f"{self.name}: {e}")
            return
        for j in data.get("jobs") or []:
            offices = [o.get("location") or o.get("name") for o in j.get("offices") or []]
            loc_text = "; ".join(x for x in [(j.get("location") or {}).get("name"), *offices] if x)
            content = j.get("content")
            yield RawJob(
                source=self.name,
                source_job_id=str(j["id"]),
                url=j.get("absolute_url") or "",
                title=str(j.get("title", "")).strip(),
                company=self.company.name,
                location_text=loc_text or None,
                posted_at=parse_iso_datetime(j.get("first_published") or j.get("updated_at")),
                description=html_to_text(htmllib.unescape(content)) if content else None,
                raw={"id": j["id"]},
            )


class LeverSource(Source):
    """``careers: {type: lever, site: acme, region: eu}`` (region 'eu' uses api.eu.lever.co)."""

    def __init__(self, company: Company, cfg: dict[str, Any]) -> None:
        self.company = company
        self.name = f"company:{company.key}"
        self.site = str(cfg["site"])
        host = "api.eu.lever.co" if cfg.get("region") == "eu" else "api.lever.co"
        self.api = f"https://{host}/v0/postings/{self.site}"

    def fetch(self, ctx: SourceContext) -> Iterator[RawJob]:
        try:
            data = ctx.http.get_ok(self.api, params={"mode": "json"}).json()
        except BlockedError:
            raise
        except (FetchError, ValueError) as e:
            ctx.error(f"{self.name}: {e}")
            return
        for p in data or []:
            cats = p.get("categories") or {}
            locs = cats.get("allLocations") or [cats.get("location")]
            country = p.get("country")
            created = p.get("createdAt")
            desc = "\n\n".join(
                x
                for x in [
                    p.get("descriptionPlain"),
                    *(html_to_text(lst.get("content")) for lst in p.get("lists") or []),
                    p.get("additionalPlain"),
                ]
                if x
            )
            yield RawJob(
                source=self.name,
                source_job_id=str(p["id"]),
                url=p.get("hostedUrl") or "",
                title=str(p.get("text", "")).strip(),
                company=self.company.name,
                location_text="; ".join(x for x in locs if x) or None,
                locations=[RawLocation(country=country)] if country else [],
                posted_at=datetime.fromtimestamp(created / 1000, UTC) if created else None,
                description=desc or None,
                raw={"id": p["id"], "commitment": cats.get("commitment")},
            )
