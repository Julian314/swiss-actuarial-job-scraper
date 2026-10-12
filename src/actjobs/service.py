"""Public, stable Python API. The CLI and the future Discord bot both go through here.

Example (bot)::

    from actjobs.service import JobService
    svc = JobService()                       # reads ./config/settings.toml or $ACTJOBS_CONFIG
    result, digest = svc.run_scrape(trigger="discord", notify=False)
    for job in svc.unnotified("discord:1234"):
        ...post job...
    svc.mark_notified([j.id for j in jobs], "discord:1234")
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from actjobs.config import AppConfig, OutputSettings, load_config
from actjobs.db.migrate import connect, migrate
from actjobs.db.repository import JobFilter, Repository, utcnow
from actjobs.http import HttpClient
from actjobs.models import JobRecord
from actjobs.notify import (
    ConsoleNotifier,
    DiscordWebhookNotifier,
    MarkdownFileNotifier,
    Notifier,
    discord_webhook_url,
)
from actjobs.pipeline.classify import Classifier
from actjobs.pipeline.llm import LLMAdjudicator, build_adjudicator
from actjobs.pipeline.location import resolve_location
from actjobs.pipeline.runner import Runner, RunResult
from actjobs.report import Digest
from actjobs.sources import build_sources
from actjobs.sources.base import SourceContext

log = logging.getLogger(__name__)


class RunInProgressError(RuntimeError):
    pass


@dataclass
class SourceCheck:
    name: str
    ok: bool
    sampled: int
    swiss: int
    sample_titles: list[str]
    error: str | None
    requests: int


def output_filter(out: OutputSettings, **overrides: Any) -> JobFilter:
    f = JobFilter(
        seniorities=[s.value for s in out.seniorities],
        categories=[c.value for c in out.categories],
        cantons=list(out.cantons),
        languages=list(out.languages),
        min_workload=out.min_workload,
        include_borderline=out.include_borderline,
    )
    return replace(f, **overrides)


class JobService:
    def __init__(self, config_path: Path | str | None = None, *, cfg: AppConfig | None = None):
        self.cfg = cfg or load_config(config_path)
        self.classifier = Classifier(self.cfg.keywords, self.cfg.keywords_hash)

    # ------------------------------------------------------------- plumbing
    @contextlib.contextmanager
    def repository(self, *, dry_run: bool = False) -> Iterator[Repository]:
        db = self.cfg.db_path
        if dry_run:
            conn = sqlite3.connect(":memory:")
            if db.exists():
                src = connect(db, readonly=True)
                src.backup(conn)
                src.close()
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
        else:
            conn = connect(db)
        try:
            migrate(conn)
            yield Repository(conn)
        finally:
            conn.close()

    @contextlib.contextmanager
    def _lock(self) -> Iterator[None]:
        lock_path = self.cfg.db_path.with_suffix(".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("w") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise RunInProgressError(f"another scrape is running (lock: {lock_path})") from e
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def http_client(
        self,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> HttpClient:
        kwargs: dict[str, Any] = {"transport": transport}
        if sleep is not None:
            kwargs["sleep"] = sleep
        return HttpClient(self.cfg.settings.http, **kwargs)

    def default_notifiers(self, *, dry_run: bool = False) -> list[Notifier]:
        out = self.cfg.settings.output
        notifiers: list[Notifier] = []
        if out.console:
            notifiers.append(ConsoleNotifier())
        if dry_run:
            return notifiers
        if out.markdown:
            notifiers.append(
                MarkdownFileNotifier(
                    self.cfg.path(self.cfg.settings.general.report_dir),
                    self.cfg.settings.general.timezone,
                )
            )
        url = discord_webhook_url(self.cfg.settings.discord.webhook_url)
        if url:
            notifiers.append(DiscordWebhookNotifier(url, self.cfg.settings.discord.channel_key))
        return notifiers

    # ----------------------------------------------------------------- run
    def run_scrape(
        self,
        *,
        dry_run: bool = False,
        only: list[str] | None = None,
        trigger: str = "manual",
        notify: bool = True,
        notifiers: list[Notifier] | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] | None = None,
        adjudicator: LLMAdjudicator | None = None,
    ) -> tuple[RunResult, Digest]:
        all_sources = build_sources(self.cfg)
        sources = build_sources(self.cfg, only) if only else all_sources
        adjudicator = adjudicator or build_adjudicator(self.cfg.settings.llm)
        with (
            self._lock(),
            self.repository(dry_run=dry_run) as repo,
            self.http_client(transport, sleep) as http,
        ):
            runner = Runner(self.cfg, repo, http, self.classifier, adjudicator)
            try:
                result = runner.run(
                    sources,
                    trigger=trigger,
                    dry_run=dry_run,
                    all_source_names=[s.name for s in all_sources],
                )
            finally:
                close = getattr(adjudicator, "close", None)
                if close:
                    close()
            digest = self._digest(repo, result)
            if notify:
                for n in (
                    notifiers if notifiers is not None else self.default_notifiers(dry_run=dry_run)
                ):
                    try:
                        delivered = n.send(digest)
                    except Exception:
                        log.exception("notifier %s failed", type(n).__name__)
                        continue
                    if delivered and not dry_run:
                        repo.mark_notified(delivered, n.channel)
        return result, digest

    def _digest(self, repo: Repository, result: RunResult | None) -> Digest:
        out = self.cfg.settings.output
        if result is None:
            jobs, all_new = [], []
        else:
            all_new = repo.query_jobs(
                JobFilter(first_run_id=result.run_id, include_borderline=out.include_borderline)
            )
            jobs = repo.query_jobs(output_filter(out, first_run_id=result.run_id))
        return Digest(
            generated_at=datetime.now(UTC),
            run=result,
            jobs=jobs,
            hidden_new=len(all_new) - len(jobs),
            stats=repo.stats(),
            warnings=list(result.warnings) if result else [],
        )

    # -------------------------------------------------------------- queries
    def query_jobs(self, f: JobFilter | None = None) -> list[JobRecord]:
        with self.repository() as repo:
            return repo.query_jobs(f or output_filter(self.cfg.settings.output))

    def new_since(self, iso_timestamp: str, *, apply_output_filter: bool = True) -> list[JobRecord]:
        f = (
            output_filter(self.cfg.settings.output, first_seen_after=iso_timestamp)
            if apply_output_filter
            else JobFilter(first_seen_after=iso_timestamp)
        )
        return self.query_jobs(replace(f, order="newest"))

    def unnotified(self, channel: str, f: JobFilter | None = None) -> list[JobRecord]:
        base = f or output_filter(self.cfg.settings.output)
        return self.query_jobs(replace(base, not_notified_channel=channel, order="newest"))

    def mark_notified(self, job_ids: list[int], channel: str) -> None:
        with self.repository() as repo:
            repo.mark_notified(job_ids, channel)

    def stats(self) -> dict[str, Any]:
        with self.repository() as repo:
            return repo.stats()

    def last_run(self) -> dict[str, Any] | None:
        with self.repository() as repo:
            row = repo.latest_run()
            if row is None:
                return None
            return {**dict(row), "sources": [dict(r) for r in repo.source_runs_for(row["id"])]}

    def needs_catch_up(self, max_age_hours: float = 20) -> bool:
        with self.repository() as repo:
            row = repo.last_successful_run()
        if row is None:
            return True
        last = datetime.fromisoformat(row["started_at"])
        return (datetime.now(UTC) - last).total_seconds() > max_age_hours * 3600

    # ---------------------------------------------------------- maintenance
    def reclassify(self, *, use_llm: bool = True) -> dict[str, int]:
        """Re-run classification on stored jobs after editing keywords.yaml."""
        adjudicator = build_adjudicator(self.cfg.settings.llm) if use_llm else None
        changed = became_relevant = no_longer_relevant = 0
        with self.repository() as repo, self.http_client() as http:
            runner = Runner(self.cfg, repo, http, self.classifier, adjudicator)
            now = utcnow()
            for row in repo.iter_jobs_for_reclassify():
                before = repo.get_job(row["id"])
                cls = runner.classify(
                    row["fingerprint"],
                    row["title"],
                    row["description"],
                    row["sector"],
                    row["category_hint"],
                    before["company"] if before else None,
                )
                fields = {
                    "seniority": cls.seniority.value,
                    "category": cls.category.value,
                    "relevance_score": cls.relevance_score,
                    "is_relevant": cls.is_relevant,
                    "is_borderline": cls.is_borderline,
                    "matched_terms": cls.matched_terms,
                    "classifier_version": self.classifier.version,
                    "llm_verdict": cls.llm_verdict,
                    "employment_type": cls.employment_type,
                }
                if before and (
                    before["is_relevant"] != int(cls.is_relevant)
                    or before["category"] != cls.category.value
                    or before["seniority"] != cls.seniority.value
                    or before["relevance_score"] != cls.relevance_score
                ):
                    changed += 1
                    if cls.is_relevant and not before["is_relevant"]:
                        became_relevant += 1
                    if before["is_relevant"] and not cls.is_relevant:
                        no_longer_relevant += 1
                repo.update_job(row["id"], now, **fields)
        return {
            "changed": changed,
            "became_relevant": became_relevant,
            "no_longer_relevant": no_longer_relevant,
        }

    def check_sources(
        self,
        only: list[str] | None = None,
        sample: int = 25,
        transport: httpx.BaseTransport | None = None,
    ) -> list[SourceCheck]:
        """Live smoke test: fetch a small sample from each source without storing anything."""
        checks: list[SourceCheck] = []
        include_li = self.cfg.settings.general.include_liechtenstein
        with self.http_client(transport) as http:
            for source in build_sources(self.cfg, only):
                ctx = SourceContext(
                    http=http,
                    title_score=self.classifier.classify_title,
                    borderline_score=self.classifier.borderline_low,
                )
                req0 = http.request_count
                titles: list[str] = []
                swiss = sampled = 0
                error: str | None = None
                try:
                    for raw in source.fetch(ctx):
                        sampled += 1
                        loc = resolve_location(
                            raw,
                            default_country=source.default_country,
                            include_liechtenstein=include_li,
                        )
                        if loc.is_swiss:
                            swiss += 1
                            if len(titles) < 3:
                                titles.append(raw.title)
                        if sampled >= sample:
                            break
                except Exception as e:
                    error = f"{type(e).__name__}: {e}"
                if ctx.errors and not error:
                    error = ctx.errors[0]
                checks.append(
                    SourceCheck(
                        name=source.name,
                        ok=error is None and sampled > 0,
                        sampled=sampled,
                        swiss=swiss,
                        sample_titles=titles,
                        error=error,
                        requests=http.request_count - req0,
                    )
                )
        return checks


# Convenience functions for quick scripting / the bot.
def run_scrape(**kwargs: Any) -> tuple[RunResult, Digest]:
    return JobService().run_scrape(**kwargs)


def query_jobs(f: JobFilter | None = None) -> list[JobRecord]:
    return JobService().query_jobs(f)
