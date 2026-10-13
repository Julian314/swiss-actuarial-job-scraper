"""SAP SuccessFactors Career Site Builder (server-rendered ``/search/`` pages).

Used by e.g. Swiss Re (careers.swissre.com) and PartnerRe. Config::

    careers:
      type: successfactors
      base_url: https://careers.swissre.com
      params: {optionsFacetsDD_country: CH}   # restrict listing to Switzerland
      swiss_only: true
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlencode, urljoin

from selectolax.lexbor import LexborHTMLParser

from actjobs.config import Company
from actjobs.http import BlockedError, FetchError
from actjobs.models import RawJob
from actjobs.pipeline.normalize import html_to_text, parse_human_date
from actjobs.sources.base import Source, SourceContext, json_ld_description

_TOTAL_RE = re.compile(
    r"(\d[\d'.,]*)\s*(?:–|-|bis|à)\s*(\d[\d'.,]*)\s*(?:of|von|sur|di)\s*(\d[\d'.,]*)"
)
_ID_RE = re.compile(r"/(\d{5,})/?(?:$|\?)")


def _int(s: str) -> int:
    return int(re.sub(r"\D", "", s) or 0)


class SuccessFactorsSource(Source):
    """Pages through ``/search/?startrow=N`` until the total from the pagination label."""

    supports_detail = True

    def __init__(self, company: Company, cfg: dict[str, Any]) -> None:
        self.company = company
        self.name = f"company:{company.key}"
        self.base_url = str(cfg["base_url"]).rstrip("/")
        self.search_path = str(cfg.get("search_path", "/search/"))
        self.params: dict[str, Any] = {"q": "", **(cfg.get("params") or {})}
        self.max_pages = int(cfg.get("max_pages", 40))
        self.default_country = "CH" if cfg.get("swiss_only") else None

    def _page_url(self, startrow: int) -> str:
        params = {**self.params, "startrow": startrow}
        return f"{self.base_url}{self.search_path}?{urlencode(params)}"

    def fetch(self, ctx: SourceContext) -> Iterator[RawJob]:
        startrow = 0
        seen: set[str] = set()
        for _ in range(self.max_pages):
            url = self._page_url(startrow)
            try:
                resp = ctx.http.get_ok(url)
            except BlockedError:
                raise
            except FetchError as e:
                ctx.error(f"{self.name}: {e}")
                return
            jobs, total = self.parse_listing(resp.text)
            new = [j for j in jobs if j.source_job_id not in seen]
            for j in new:
                seen.add(j.source_job_id)
                yield j
            startrow += len(jobs)
            if not new or (total is not None and startrow >= total):
                return

    def parse_listing(self, html: str) -> tuple[list[RawJob], int | None]:
        """Parse one search page into postings and the total result count (if shown).

        Raises:
            FetchError: The page has no result table at all (layout change).
        """
        tree = LexborHTMLParser(html)
        total: int | None = None
        label = tree.css_first(".paginationLabel")
        if label:
            m = _TOTAL_RE.search(label.text(separator=" "))
            if m:
                total = _int(m.group(3))
        jobs: list[RawJob] = []
        for row in tree.css("tr.data-row"):
            link = row.css_first("a.jobTitle-link")
            if not link:
                continue
            href = link.attributes.get("href") or ""
            m = _ID_RE.search(href)
            job_id = m.group(1) if m else href
            loc = row.css_first("span.jobLocation")
            date = row.css_first("span.jobDate")
            jobs.append(
                RawJob(
                    source=self.name,
                    source_job_id=job_id,
                    url=urljoin(self.base_url + "/", href),
                    title=link.text(strip=True),
                    company=self.company.name,
                    location_text=loc.text(strip=True) if loc else None,
                    posted_at=parse_human_date(date.text(strip=True)) if date else None,
                    raw={"href": href},
                )
            )
        if not jobs and total is None and "data-row" not in html and "searchResults" not in html:
            raise FetchError(f"{self.name}: no result table found; layout may have changed")
        return jobs, total

    def fetch_detail(self, ctx: SourceContext, job: RawJob) -> None:
        resp = ctx.http.get_ok(job.url)
        tree = LexborHTMLParser(resp.text)
        node = tree.css_first('[itemprop="description"]') or tree.css_first(".jobdescription")
        if node:
            job.description = html_to_text(node.html or "") or None
        else:
            job.description = json_ld_description(resp.text)
        country = tree.css_first('[itemprop="addressCountry"]')
        if country and not job.location_text:
            job.location_text = country.text(strip=True)

    def is_still_open(self, ctx: SourceContext, source_job_id: str, url: str) -> bool | None:
        """Gone on 404/410, an error-page redirect or a "no longer available" notice."""
        try:
            resp = ctx.http.get(url)
        except FetchError:
            return None
        if resp.status_code in (404, 410):
            return False
        if resp.status_code >= 400:
            return None
        # CSB redirects removed jobs to /errorpage/ or the search page, or shows a notice.
        if "/errorpage" in str(resp.url):
            return False
        lowered = resp.text.lower()
        if (
            "jobtitle-link" in lowered
            or "no longer available" in lowered
            or "nicht mehr" in lowered
        ):
            return False
        return (
            True if 'itemprop="description"' in resp.text or "jobdescription" in lowered else None
        )
