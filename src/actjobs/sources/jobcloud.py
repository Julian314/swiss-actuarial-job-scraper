"""jobs.ch and jobup.ch (JobCloud), via their public HTML pages.

robots.txt disallows /api/ on both sites, so we read the server-rendered search pages, which
embed the result list as JSON in ``__INIT__``. Detail pages carry a schema.org JobPosting.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from urllib.parse import urlencode

from actjobs.config import JobCloudSearch, JobCloudSiteSettings
from actjobs.http import BlockedError, FetchError
from actjobs.models import RawJob, RawLocation
from actjobs.pipeline.normalize import html_to_text, parse_iso_datetime
from actjobs.sources.base import (
    Source,
    SourceContext,
    extract_assigned_json,
    find_json_ld,
)

_RAW_KEYS = (
    "id", "title", "place", "locations", "employmentGrades", "employmentTypeIds",
    "employmentPositionIds", "publicationDate", "initialPublicationDate", "languageSkills",
    "isActive",
)  # fmt: skip


class JobCloudSource(Source):
    """One JobCloud board, configured by a ``[jobcloud."<name>"]`` table in settings.toml.

    Runs every configured search in order. Keyword searches stop paging at the first page
    with no promising title, because the board's fuzzy matching ranks noise last.
    """

    default_country = "CH"
    supports_detail = True

    def __init__(self, name: str, site: JobCloudSiteSettings) -> None:
        self.name = name
        self.site = site
        self.base_url = site.base_url.rstrip("/")

    def _search_url(self, search: JobCloudSearch, page: int) -> str:
        params: dict[str, Any] = {}
        if search.term:
            params["term"] = search.term
        if page > 1:
            params["page"] = page
        path = search.path if search.path.startswith("/") else f"/{search.path}"
        return f"{self.base_url}{path}" + (f"?{urlencode(params)}" if params else "")

    def detail_url(self, job_id: str) -> str:
        """Public detail page for a posting ID (``detail_path`` with ``{id}`` filled in)."""
        return self.base_url + self.site.detail_path.format(id=job_id)

    def fetch(self, ctx: SourceContext) -> Iterator[RawJob]:
        seen: set[str] = set()
        for search in self.site.searches:
            max_pages = search.max_pages or self.site.max_pages
            page = 1
            while page <= max_pages:
                url = self._search_url(search, page)
                try:
                    resp = ctx.http.get_ok(url)
                    state = extract_assigned_json(resp.text, "__INIT__")
                    main = state["vacancy"]["results"]["main"]
                except (KeyError, TypeError) as e:
                    ctx.error(f"{self.name}: unexpected page structure at {url}: {e!r}")
                    break
                except BlockedError:
                    raise
                except FetchError as e:
                    ctx.error(f"{self.name}: {e}")
                    break
                results = main.get("results") or []
                meta = main.get("meta") or {}
                promising = 0
                for item in results:
                    job = self._to_raw(item, search)
                    if job is None:
                        continue
                    if ctx.title_score(job.title) >= ctx.borderline_score:
                        promising += 1
                    if job.source_job_id in seen:
                        continue
                    seen.add(job.source_job_id)
                    yield job
                num_pages = int(meta.get("numPages") or 1)
                if not results or page >= num_pages:
                    break
                # Keyword search is fuzzy ("aktuar" also finds "Architekt"); results are ranked,
                # so once a whole page has nothing promising the rest is noise.
                if search.kind == "keyword" and promising == 0:
                    break
                page += 1

    def _to_raw(self, item: dict[str, Any], search: JobCloudSearch) -> RawJob | None:
        """Map one ``__INIT__`` result to a RawJob; None if it lacks an ID or title."""
        job_id = item.get("id") or item.get("job_id")
        title = item.get("title")
        if not job_id or not title:
            return None
        company = item.get("company") or {}
        locations = [
            RawLocation(
                city=loc.get("city"),
                canton=loc.get("cantonCode"),
                postal_code=loc.get("postalCode"),
                country=loc.get("countryCode"),
            )
            for loc in item.get("locations") or []
            if isinstance(loc, dict)
        ]
        grades = [g for g in item.get("employmentGrades") or [] if isinstance(g, int | float)]
        languages: list[str] = []
        for ls in item.get("languageSkills") or []:
            code = (ls.get("language") or ls.get("languageCode")) if isinstance(ls, dict) else ls
            if isinstance(code, str) and code:
                languages.append(code.lower()[:2])
        hints: dict[str, Any] = {"listing_kind": search.kind}
        if search.category_hint:
            hints["category_hint"] = search.category_hint.value
        return RawJob(
            source=self.name,
            source_job_id=str(job_id),
            url=self.detail_url(str(job_id)),
            title=str(title).strip(),
            company=(company.get("name") if isinstance(company, dict) else None)
            or item.get("company_name"),
            location_text=item.get("place"),
            locations=locations,
            posted_at=parse_iso_datetime(
                item.get("initialPublicationDate") or item.get("publicationDate")
            ),
            workload_min=int(min(grades)) if grades else None,
            workload_max=int(max(grades)) if grades else None,
            languages=sorted(set(languages)),
            hints=hints,
            raw={k: item[k] for k in _RAW_KEYS if k in item},
        )

    def fetch_detail(self, ctx: SourceContext, job: RawJob) -> None:
        """Description and publication date from the detail page's JSON-LD JobPosting."""
        resp = ctx.http.get_ok(job.url)
        posting = find_json_ld(resp.text)
        if not posting:
            return
        if posting.get("description"):
            job.description = html_to_text(str(posting["description"])) or None
        if not job.posted_at and posting.get("datePosted"):
            job.posted_at = parse_iso_datetime(str(posting["datePosted"]))

    def is_still_open(self, ctx: SourceContext, source_job_id: str, url: str) -> bool | None:
        """Gone on 404/410 or a ``server.gone``/``notFound`` flag; open if JSON-LD is present."""
        try:
            resp = ctx.http.get(url or self.detail_url(source_job_id))
        except FetchError:
            return None
        if resp.status_code in (404, 410):
            return False
        if resp.status_code >= 400:
            return None
        try:
            state = extract_assigned_json(resp.text, "__INIT__")
        except FetchError:
            return None
        server = state.get("server") or {}
        if server.get("gone") or server.get("notFound"):
            return False
        return find_json_ld(resp.text) is not None or None
