"""Workday career sites via the public JSON endpoints behind ``*.myworkdayjobs.com``.

Config::

    careers:
      type: workday
      base_url: https://acme.wd3.myworkdayjobs.com
      tenant: acme
      site: External
      country: Switzerland        # facet value descriptor to filter on (auto-discovered)
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from actjobs.config import Company
from actjobs.http import BlockedError, FetchError
from actjobs.models import RawJob, RawLocation
from actjobs.pipeline.normalize import html_to_text, parse_iso_datetime, parse_relative_posted
from actjobs.sources.base import Source, SourceContext

_MULTI_LOC_RE = re.compile(r"^\d+\s+(?:locations|standorte|sites|sedi|lieux)$", re.I)
_PAGE = 20
_HEADERS = {"Accept": "application/json", "Accept-Language": "en-US"}


SWITZERLAND = ("Switzerland", "Schweiz", "Suisse", "Svizzera", "Suiza")


def _find_facet(
    facets: list[dict[str, Any]], descriptors: tuple[str, ...]
) -> tuple[str, str] | None:
    """Search (possibly nested) facets for a value whose descriptor matches, e.g. Switzerland.

    Workday localizes descriptors according to Accept-Language, so several spellings are tried.
    """
    want = {d.casefold() for d in descriptors}
    for facet in facets or []:
        param = facet.get("facetParameter")
        for value in facet.get("values") or []:
            if "values" in value and value.get("facetParameter"):
                hit = _find_facet([value], descriptors)
                if hit:
                    return hit
            if str(value.get("descriptor", "")).casefold() in want and param and value.get("id"):
                return param, value["id"]
    return None


class WorkdaySource(Source):
    """Pages through the ``/wday/cxs/<tenant>/<site>/jobs`` JSON API, 20 postings at a time.

    The Switzerland country facet is discovered from the first response and applied; without
    it, multi-location postings get a detail fetch to learn their country.
    """

    supports_detail = True

    def __init__(self, company: Company, cfg: dict[str, Any]) -> None:
        self.company = company
        self.name = f"company:{company.key}"
        self.base_url = str(cfg["base_url"]).rstrip("/")
        self.tenant = str(cfg["tenant"])
        self.site = str(cfg["site"])
        country = cfg.get("country")
        self.countries: tuple[str, ...] = (str(country),) if country else SWITZERLAND
        self.search_text = str(cfg.get("search_text", ""))
        self.max_pages = int(cfg.get("max_pages", 50))
        self.api = f"{self.base_url}/wday/cxs/{self.tenant}/{self.site}"
        self._facet_applied = False

    def _post(self, ctx: SourceContext, offset: int, facets: dict[str, list[str]]) -> dict:
        payload = {
            "appliedFacets": facets,
            "limit": _PAGE,
            "offset": offset,
            "searchText": self.search_text,
        }
        return ctx.http.post_json(f"{self.api}/jobs", payload, headers=_HEADERS).json()

    def fetch(self, ctx: SourceContext) -> Iterator[RawJob]:
        try:
            first = self._post(ctx, 0, {})
        except BlockedError:
            raise
        except (FetchError, ValueError) as e:
            ctx.error(f"{self.name}: {e}")
            return
        facets: dict[str, list[str]] = {}
        hit = _find_facet(first.get("facets") or [], self.countries)
        if hit:
            facets = {hit[0]: [hit[1]]}
            self._facet_applied = True
            self.default_country = "CH"
            first = self._post(ctx, 0, facets)
        else:
            ctx.error(f"{self.name}: no country facet for Switzerland; filtering by location text")
        total = int(first.get("total") or 0)  # Workday only reports total on the first page
        page, offset = first, 0
        for _ in range(self.max_pages):
            postings = page.get("jobPostings") or []
            for p in postings:
                job = self._to_raw(p)
                if job is None:
                    continue
                if not self._facet_applied and _MULTI_LOC_RE.match(job.location_text or ""):
                    try:
                        self.fetch_detail(ctx, job)
                    except FetchError as e:
                        ctx.error(f"{self.name}: detail {job.url}: {e}")
                yield job
            offset += _PAGE
            if not postings or offset >= total:
                return
            try:
                page = self._post(ctx, offset, facets)
            except BlockedError:
                raise
            except (FetchError, ValueError) as e:
                ctx.error(f"{self.name}: {e}")
                return

    def _to_raw(self, p: dict[str, Any]) -> RawJob | None:
        """Map one ``jobPostings`` entry; the requisition ID (first bullet) is the stable ID."""
        path = p.get("externalPath")
        title = p.get("title")
        if not path or not title:
            return None
        bullets = p.get("bulletFields") or []
        job_id = str(bullets[0]) if bullets else path
        return RawJob(
            source=self.name,
            source_job_id=job_id,
            url=f"{self.base_url}/{self.site}{path}",
            title=str(title).strip(),
            company=self.company.name,
            location_text=p.get("locationsText"),
            posted_at=parse_relative_posted(p.get("postedOn"), datetime.now(UTC)),
            raw={"externalPath": path, "postedOn": p.get("postedOn")},
        )

    def fetch_detail(self, ctx: SourceContext, job: RawJob) -> None:
        """Description, start date, country and all locations from ``jobPostingInfo``."""
        path = job.raw.get("externalPath")
        if not path:
            return
        resp = ctx.http.get_ok(f"{self.api}{path}", headers=_HEADERS)
        info = (resp.json() or {}).get("jobPostingInfo") or {}
        if info.get("jobDescription"):
            job.description = html_to_text(info["jobDescription"]) or None
        if info.get("startDate"):
            job.posted_at = parse_iso_datetime(info["startDate"]) or job.posted_at
        country = (info.get("country") or {}).get("descriptor")
        locs = [info.get("location"), *(info.get("additionalLocations") or [])]
        if country:
            swiss = country.casefold() in {c.casefold() for c in SWITZERLAND}
            code = "CH" if swiss else country
            job.locations = [RawLocation(city=locs[0], country=code)]
        texts = [x for x in locs if x]
        if texts:
            job.location_text = "; ".join(texts)

    def is_still_open(self, ctx: SourceContext, source_job_id: str, url: str) -> bool | None:
        path = url.split(f"/{self.site}", 1)[-1] if f"/{self.site}" in url else None
        if not path:
            return None
        try:
            resp = ctx.http.get(f"{self.api}{path}", headers=_HEADERS)
        except FetchError:
            return None
        if resp.status_code in (404, 410):
            return False
        return True if resp.status_code == 200 else None
