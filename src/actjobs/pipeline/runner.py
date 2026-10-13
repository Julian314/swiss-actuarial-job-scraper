"""One scrape run: fetch every source, normalize, dedupe, classify, store, then close stale jobs."""

from __future__ import annotations

import logging
import statistics
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from actjobs.config import AppConfig
from actjobs.db.repository import CompanyRef, JobData, Repository, utcnow
from actjobs.http import BlockedError, FetchError, HttpClient
from actjobs.models import Category, Classification, RawJob, ResolvedLocation, SourceStatus
from actjobs.pipeline.classify import Classifier, ClassifierInput
from actjobs.pipeline.dedupe import fingerprint
from actjobs.pipeline.llm import PROMPT_VERSION, LLMAdjudicator, NullAdjudicator
from actjobs.pipeline.location import resolve_location
from actjobs.pipeline.normalize import (
    clean_title,
    company_key,
    parse_salary,
    parse_workload,
    title_key,
)
from actjobs.sources.base import Source, SourceContext

log = logging.getLogger(__name__)

# Safety net: active jobs that no source has seen for this long are closed.
STALE_AFTER_DAYS = 60


@dataclass
class SourceResult:
    """Outcome of one source in one run (mirrors a ``source_runs`` row).

    ``swiss`` counts postings that were not foreign (including skipped ones), ``stored``
    counts new + seen + reopened, and ``seen_ids`` feeds missed-run counting.
    """

    name: str
    status: SourceStatus = SourceStatus.OK
    fetched: int = 0
    swiss: int = 0
    stored: int = 0
    new: int = 0
    reopened: int = 0
    errors: int = 0
    requests: int = 0
    error: str | None = None
    duration_s: float = 0.0
    seen_ids: set[str] = field(default_factory=set)


@dataclass
class RunResult:
    """Outcome of one run. ``status`` is ``ok``, ``partial`` or ``failed``."""

    run_id: int
    status: str
    started_at: str
    finished_at: str
    dry_run: bool
    sources: list[SourceResult]
    new_job_ids: list[int]
    closed: int
    warnings: list[str]


class Runner:
    """Executes one scrape run: fetch each source, process every posting, close vanished jobs.

    Create one instance per run (it accumulates new job IDs). ``JobService.run_scrape``
    provides the lock, the connection and the HTTP client.

    Args:
        cfg: Loaded configuration.
        repo: Repository on the run's connection (a throw-away copy for dry runs).
        http: Shared polite HTTP client.
        classifier: Rule-based classifier built from ``keywords.yaml``.
        adjudicator: Optional local LLM for borderline jobs; defaults to none.
    """

    def __init__(
        self,
        cfg: AppConfig,
        repo: Repository,
        http: HttpClient,
        classifier: Classifier,
        adjudicator: LLMAdjudicator | None = None,
    ) -> None:
        self.cfg = cfg
        self.repo = repo
        self.http = http
        self.classifier = classifier
        self.adjudicator = adjudicator or NullAdjudicator()
        self._new_ids: list[int] = []

    # ------------------------------------------------------------------ run
    def run(
        self,
        sources: list[Source],
        *,
        trigger: str = "manual",
        dry_run: bool = False,
        all_source_names: list[str] | None = None,
    ) -> RunResult:
        """Run the given sources sequentially, then the closing lifecycle.

        Args:
            sources: Sources to fetch this time.
            trigger: Free text stored in ``scrape_runs.trigger``.
            dry_run: Only recorded in the result; the caller supplies a throw-away DB.
            all_source_names: Every enabled source. Closing requires all of a job's listings
                on these sources to be stale, even if only a subset ran. Defaults to
                ``sources``.

        Returns:
            Per-source results, new job IDs, number of closed jobs and warnings.
        """
        self.repo.sync_companies(self.cfg.companies)
        started = utcnow()
        run_id = self.repo.start_run(trigger, self.classifier.version)
        log.info("run %s started with %d sources", run_id, len(sources))
        results = [self._run_source(run_id, s) for s in sources]
        warnings = [
            f"{r.name}: {r.status.value}" + (f" ({r.error})" if r.error else "")
            for r in results
            if r.status is not SourceStatus.OK
        ]
        closed = self._lifecycle(sources, results, all_source_names or [s.name for s in sources])
        ok = [r for r in results if r.status is SourceStatus.OK]
        status = (
            "ok"
            if len(ok) == len(results)
            else (
                "partial"
                if results
                and any(
                    r.status in (SourceStatus.OK, SourceStatus.DEGRADED, SourceStatus.UNHEALTHY)
                    for r in results
                )
                else "failed"
            )
        )
        if not results:
            status = "failed"
            warnings.append("no sources enabled")
        self.repo.finish_run(run_id, status, "; ".join(warnings) or None)
        log.info(
            "run %s finished: %s, %d new, %d closed", run_id, status, len(self._new_ids), closed
        )
        return RunResult(
            run_id=run_id,
            status=status,
            started_at=started,
            finished_at=utcnow(),
            dry_run=dry_run,
            sources=results,
            new_job_ids=list(self._new_ids),
            closed=closed,
            warnings=warnings,
        )

    def _context(self) -> SourceContext:
        return SourceContext(
            http=self.http,
            title_score=self.classifier.classify_title,
            borderline_score=self.classifier.borderline_low,
        )

    def _run_source(self, run_id: int, source: Source) -> SourceResult:
        """Fetch and process one source in isolation, then assign its health status."""
        res = SourceResult(name=source.name)
        srun = self.repo.start_source_run(run_id, source.name)
        ctx = self._context()
        t0 = time.monotonic()
        req0 = self.http.request_count
        log.info("source %s: fetching", source.name)
        try:
            for raw in source.fetch(ctx):
                res.fetched += 1
                res.seen_ids.add(raw.source_job_id)
                try:
                    outcome = self._process(run_id, source, raw, ctx)
                except Exception as e:  # one bad posting must not kill the source
                    log.exception("source %s: failed to process %s", source.name, raw.url)
                    ctx.error(f"{source.name}: processing {raw.url}: {e!r}")
                    continue
                if outcome != "foreign":
                    res.swiss += 1
                if outcome in ("new", "seen", "reopened"):
                    res.stored += 1
                if outcome == "new":
                    res.new += 1
                elif outcome == "reopened":
                    res.reopened += 1
            res.status = SourceStatus.DEGRADED if ctx.errors else SourceStatus.OK
        except FetchError as e:
            blocked = isinstance(e, BlockedError)
            res.status = SourceStatus.BLOCKED if blocked else SourceStatus.FAILED
            res.error = str(e)
            log.error("source %s %s: %s", source.name, res.status.value, e)
        except Exception as e:
            res.status = SourceStatus.FAILED
            res.error = f"{type(e).__name__}: {e}"
            log.exception("source %s crashed", source.name)

        if res.status is SourceStatus.OK:
            history = self.repo.recent_fetch_counts(
                source.name, self.cfg.settings.lifecycle.health_window_runs, run_id
            )
            ratio = self.cfg.settings.lifecycle.health_min_ratio
            if res.fetched == 0 and source.expect_results:
                res.status = SourceStatus.UNHEALTHY
                res.error = "0 postings returned"
            elif (
                history
                and statistics.mean(history) >= 5
                and res.fetched < ratio * statistics.mean(history)
            ):
                res.status = SourceStatus.UNHEALTHY
                res.error = (
                    f"only {res.fetched} postings vs. recent average {statistics.mean(history):.0f}"
                )
        if ctx.errors and not res.error:
            res.error = f"{len(ctx.errors)} error(s); first: {ctx.errors[0]}"
        res.errors = len(ctx.errors)
        res.requests = self.http.request_count - req0
        res.duration_s = round(time.monotonic() - t0, 1)
        self.repo.finish_source_run(
            srun,
            status=res.status.value,
            fetched=res.fetched,
            swiss=res.swiss,
            stored=res.stored,
            new=res.new,
            reopened=res.reopened,
            errors=res.errors,
            requests=res.requests,
            error=res.error,
            duration_s=res.duration_s,
        )
        log.info(
            "source %s: %s, fetched=%d swiss=%d new=%d requests=%d in %.0fs",
            source.name, res.status.value, res.fetched, res.swiss, res.new, res.requests,
            res.duration_s,
        )  # fmt: skip
        return res

    # -------------------------------------------------------------- posting
    def _process(self, run_id: int, source: Source, raw: RawJob, ctx: SourceContext) -> str:
        """Locate, dedupe, classify and store one posting.

        Returns:
            ``foreign`` (not in Switzerland), ``skipped`` (new but unpromising; not stored),
            ``seen`` / ``reopened`` (matched an existing job), or ``new``.
        """
        settings = self.cfg.settings
        loc = resolve_location(
            raw,
            default_country=source.default_country,
            include_liechtenstein=settings.general.include_liechtenstein,
        )
        if not loc.is_swiss:
            return "foreign"
        company = self.repo.resolve_company(raw.company)
        ckey = company.key if company else company_key(raw.company)
        tkey = title_key(raw.title)
        fp = fingerprint(ckey, tkey, loc.canton, loc.city)
        now = utcnow()

        existing = (
            self.repo.find_by_source(raw.source, raw.source_job_id)
            or self.repo.find_by_fingerprint(fp)
            or self.repo.find_same_posting(company.id if company else None, tkey, loc.canton)
        )
        hint = raw.hints.get("category_hint")
        sector = company.sector if company else None

        if existing:
            reopened = self.repo.touch_job(existing.id, now)
            self.repo.link_source(
                existing.id, raw.source, raw.source_job_id, raw.url, _raw_payload(raw), now
            )
            self.repo.observe(run_id, existing.id)
            title_score = self.classifier.classify(
                ClassifierInput(raw.title, None, sector, hint)
            ).relevance_score
            needs_detail = (
                existing.description is None
                and raw.description is None
                and source.supports_detail
                and title_score >= self.classifier.borderline_low
            )
            if needs_detail:
                self._fetch_detail(source, raw, ctx)
            description = existing.description or raw.description
            data = self._job_data(raw, loc, company, fp, tkey, description, hint, sector)
            self.repo.fill_missing(existing.id, now, data)
            newly_described = bool(raw.description) and not existing.description
            if newly_described or existing.classifier_version != self.classifier.version:
                self.repo.update_job(existing.id, now, **_classification_fields(data))
            return "reopened" if reopened else "seen"

        # New posting: classify on the title first; fetch the detail page only when promising.
        first = self.classifier.classify(ClassifierInput(raw.title, raw.description, sector, hint))
        promising = first.relevance_score >= self.classifier.borderline_low or hint is not None
        if promising and raw.description is None and source.supports_detail:
            self._fetch_detail(source, raw, ctx)
            if raw.locations or raw.location_text:
                loc2 = resolve_location(
                    raw,
                    default_country=source.default_country,
                    include_liechtenstein=settings.general.include_liechtenstein,
                )
                if loc2.is_swiss is False:
                    return "foreign"
        data = self._job_data(raw, loc, company, fp, tkey, raw.description, hint, sector)
        keep = (
            promising
            or data.relevance_score > 0
            or (company is not None and company.in_registry)
            or raw.hints.get("listing_kind") == "category"
        )
        if not keep:
            return "skipped"
        job_id = self.repo.insert_job(data, run_id, now)
        self.repo.link_source(
            job_id, raw.source, raw.source_job_id, raw.url, _raw_payload(raw), now
        )
        self.repo.observe(run_id, job_id)
        self._new_ids.append(job_id)
        return "new"

    def _fetch_detail(self, source: Source, raw: RawJob, ctx: SourceContext) -> None:
        """Call ``source.fetch_detail``; failures are recorded, never raised."""
        try:
            source.fetch_detail(ctx, raw)
        except FetchError as e:
            ctx.error(f"{source.name}: detail {raw.url}: {e}")
        except (ValueError, KeyError) as e:
            ctx.error(f"{source.name}: detail parse {raw.url}: {e!r}")

    def _job_data(
        self,
        raw: RawJob,
        loc: ResolvedLocation,
        company: CompanyRef | None,
        fp: str,
        tkey: str,
        description: str | None,
        hint: str | None,
        sector: str | None,
    ) -> JobData:
        """Classify and assemble every column for inserting or updating a job."""
        cls = self.classify(fp, raw.title, description, sector, hint, raw.company)
        wl_min, wl_max = raw.workload_min, raw.workload_max
        if wl_min is None:
            wl_min, wl_max = parse_workload(raw.title)
        if wl_min is None and description:
            wl_min, wl_max = parse_workload(description[:800])
        sal_min, sal_max, sal_period = parse_salary(description)
        return JobData(
            fingerprint=fp,
            company_id=company.id if company else None,
            company_name_raw=raw.company,
            title=raw.title,
            title_normalized=clean_title(raw.title),
            title_key=tkey,
            description=description,
            location_raw=raw.location_text
            or ", ".join(x for x in [loc.city, loc.canton] if x)
            or None,
            city=loc.city,
            canton=loc.canton,
            postal_code=loc.postal_code,
            remote=loc.remote,
            workload_min=wl_min,
            workload_max=wl_max,
            employment_type=cls.employment_type,
            salary_min=sal_min,
            salary_max=sal_max,
            salary_period=sal_period,
            languages_required=raw.languages,
            seniority=cls.seniority.value,
            category=cls.category.value,
            relevance_score=cls.relevance_score,
            is_relevant=cls.is_relevant,
            is_borderline=cls.is_borderline,
            matched_terms=cls.matched_terms,
            classifier_version=self.classifier.version,
            llm_verdict=cls.llm_verdict,
            posted_at=raw.posted_at.isoformat(timespec="seconds") if raw.posted_at else None,
        )

    def classify(
        self,
        fp: str,
        title: str,
        description: str | None,
        sector: str | None,
        hint: str | None,
        company_name: str | None,
    ) -> Classification:
        """Rules first; a borderline result may be settled by the optional local LLM.

        LLM verdicts are cached in ``llm_cache`` by (fingerprint, model, prompt version). A
        verdict with confidence >= 0.5 overrides ``is_relevant`` (and ``category`` if the rules
        said ``other``); it is recorded in ``llm_verdict`` either way.
        """
        cls = self.classifier.classify(ClassifierInput(title, description, sector, hint))
        if not cls.is_borderline or isinstance(self.adjudicator, NullAdjudicator):
            return cls
        model = self.adjudicator.model_id
        cached = self.repo.llm_cache_get(fp, model, PROMPT_VERSION)
        if cached is None:
            verdict = self.adjudicator.adjudicate(title, company_name, description)
            if verdict is None:
                return cls
            cached = verdict.as_dict()
            self.repo.llm_cache_put(fp, model, PROMPT_VERSION, cached)
        cls.llm_verdict = {**cached, "model": model}
        if float(cached.get("confidence", 0)) >= 0.5:
            cls.is_relevant = bool(cached["relevant"])
            cls.is_borderline = not cls.is_relevant and cls.is_borderline
            if cls.is_relevant and cls.category is Category.OTHER:
                cls.category = Category(cached.get("category", "other"))
        return cls

    # ------------------------------------------------------------ lifecycle
    def _lifecycle(
        self, sources: list[Source], results: list[SourceResult], all_source_names: list[str]
    ) -> int:
        """Count misses for healthy sources, close stale jobs, and return how many closed.

        Relevant candidates are re-checked with ``Source.is_still_open`` first when
        ``verify_before_close`` is set; an explicit True keeps the job open.
        """
        lc = self.cfg.settings.lifecycle
        by_name = {s.name: s for s in sources}
        for r in results:
            if r.status.allows_closing:
                self.repo.increment_missed(r.name, r.seen_ids)
        now = utcnow()
        closed = 0
        ctx = self._context()
        for cand in self.repo.close_candidates(all_source_names, lc.close_after_missed_runs):
            if lc.verify_before_close and cand["is_relevant"]:
                still_open = False
                for listing in self.repo.job_listings(cand["id"]):
                    src = by_name.get(listing["source"])
                    if src is None:
                        continue
                    try:
                        if src.is_still_open(ctx, listing["source_job_id"], listing["url"]):
                            still_open = True
                            break
                    except Exception:
                        log.exception("verification failed for job %s", cand["id"])
                if still_open:
                    log.info("job %s missing from listings but still online; keeping", cand["id"])
                    self.repo.reset_missed(cand["id"])
                    continue
            self.repo.close_job(cand["id"], now)
            closed += 1
        cutoff = (datetime.now(UTC) - timedelta(days=STALE_AFTER_DAYS)).isoformat(
            timespec="seconds"
        )
        closed += self.repo.close_stale(cutoff, now)
        return closed


def _raw_payload(raw: RawJob) -> dict:
    """What is stored in ``job_sources.raw``."""
    return {"hints": raw.hints, "data": raw.raw}


def _classification_fields(data: JobData) -> dict:
    return {
        "seniority": data.seniority,
        "category": data.category,
        "relevance_score": data.relevance_score,
        "is_relevant": data.is_relevant,
        "is_borderline": data.is_borderline,
        "matched_terms": data.matched_terms,
        "classifier_version": data.classifier_version,
        "llm_verdict": data.llm_verdict,
        "employment_type": data.employment_type,
    }
