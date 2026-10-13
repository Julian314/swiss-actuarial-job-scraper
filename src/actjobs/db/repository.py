"""All SQL lives here. The pipeline and service talk to the database only through Repository."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from actjobs.config import Company
from actjobs.models import JobRecord
from actjobs.pipeline.normalize import company_key


def utcnow() -> str:
    """Current UTC time in the stored format, e.g. ``2026-10-12T05:00:00+00:00``."""
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(slots=True)
class CompanyRef:
    """A resolved company row. ``in_registry`` is False for ``auto:`` companies."""

    id: int
    key: str
    name: str
    sector: str
    in_registry: bool


@dataclass(slots=True)
class JobRow:
    """The parts of a stored job the pipeline needs to make decisions."""

    id: int
    fingerprint: str
    status: str
    description: str | None
    classifier_version: str | None
    canton: str | None
    title: str


@dataclass(slots=True)
class JobData:
    """Everything needed to insert or update a job (computed by the pipeline)."""

    fingerprint: str
    company_id: int | None
    company_name_raw: str | None
    title: str
    title_normalized: str
    title_key: str
    description: str | None
    location_raw: str | None
    city: str | None
    canton: str | None
    postal_code: str | None
    remote: bool
    workload_min: int | None
    workload_max: int | None
    employment_type: str | None
    salary_min: int | None
    salary_max: int | None
    salary_period: str | None
    languages_required: list[str]
    seniority: str
    category: str
    relevance_score: float
    is_relevant: bool
    is_borderline: bool
    matched_terms: list[str]
    classifier_version: str
    llm_verdict: dict[str, Any] | None
    posted_at: str | None


@dataclass(slots=True)
class JobFilter:
    """Criteria for ``Repository.query_jobs``. Empty sequences mean "no restriction".

    Attributes:
        status: ``active``, ``closed``, or None for both.
        relevant_only: Only relevant jobs (plus borderline ones if ``include_borderline``).
        include_borderline: See ``relevant_only``.
        seniorities, categories, cantons, sectors: Allowed values (enum strings, canton codes).
        languages: Languages the reader speaks; jobs requiring any other language are dropped
            (applied in Python after ``limit``).
        min_workload: Drop jobs whose maximum workload is below this (unknown workload passes).
        first_seen_after: ISO timestamp; only jobs first seen strictly later.
        first_run_id: Only jobs created by this run (the digest uses this).
        search: Case-insensitive substring of title or company.
        not_notified_channel: Only jobs not yet recorded in ``notifications`` for this channel.
        limit: Maximum rows from SQL.
        order: ``relevance`` (score, then newest) or ``newest``.
        extra_ids: Currently unused.
    """

    status: str | None = "active"
    relevant_only: bool = True
    include_borderline: bool = False
    seniorities: Sequence[str] = ()
    categories: Sequence[str] = ()
    cantons: Sequence[str] = ()
    sectors: Sequence[str] = ()
    languages: Sequence[str] = ()  # job must not require any language outside this set
    min_workload: int = 0
    first_seen_after: str | None = None
    first_run_id: int | None = None
    search: str | None = None
    not_notified_channel: str | None = None
    limit: int | None = None
    order: str = "relevance"  # relevance | newest
    extra_ids: Sequence[int] = field(default_factory=tuple)


_CLASSIFICATION_FIELDS = (
    "seniority",
    "category",
    "relevance_score",
    "is_relevant",
    "is_borderline",
    "matched_terms",
    "classifier_version",
    "llm_verdict",
    "employment_type",
)


def _json(v: Any) -> str | None:
    return None if v is None else json.dumps(v, ensure_ascii=False, separators=(",", ":"))


class Repository:
    """Data access for the whole application; no SQL exists outside this class.

    Every write method commits its own transaction, so an interrupted run keeps the work done
    so far. The instance caches company aliases, so create one per connection.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self._alias_cache: dict[str, CompanyRef] | None = None
        self._prefix_aliases: list[tuple[str, int]] = []

    # ============================================================== companies
    def sync_companies(self, companies: Iterable[Company]) -> None:
        """Upsert the company registry and its aliases (registry wins over auto-created rows)."""
        now = utcnow()
        prefixes: list[tuple[str, int]] = []
        with self.conn:
            for c in companies:
                self.conn.execute(
                    """INSERT INTO companies (key, name, sector, website, in_registry, created_at)
                       VALUES (?, ?, ?, ?, 1, ?)
                       ON CONFLICT(key) DO UPDATE SET name=excluded.name, sector=excluded.sector,
                         website=excluded.website, in_registry=1""",
                    (c.key, c.name, c.sector.value, c.website, now),
                )
                cid = self.conn.execute(
                    "SELECT id FROM companies WHERE key=?", (c.key,)
                ).fetchone()[0]
                for alias in [c.name, *c.aliases]:
                    if alias.endswith("*"):
                        prefixes.append((company_key(alias[:-1]), cid))
                        continue
                    ak = company_key(alias)
                    if not ak:
                        continue
                    # Re-point aliases that an earlier run auto-created for this name.
                    self.conn.execute(
                        """INSERT INTO company_aliases (alias_key, company_id) VALUES (?, ?)
                           ON CONFLICT(alias_key) DO UPDATE SET company_id=excluded.company_id""",
                        (ak, cid),
                    )
            # Merge jobs of auto-created companies that are now covered by the registry.
            self.conn.execute(
                """UPDATE jobs SET company_id = (
                       SELECT a.company_id FROM company_aliases a
                       JOIN companies auto ON auto.key = 'auto:' || a.alias_key
                       WHERE auto.id = jobs.company_id)
                   WHERE company_id IN (
                       SELECT auto.id FROM companies auto
                       JOIN company_aliases a ON auto.key = 'auto:' || a.alias_key
                       WHERE a.company_id != auto.id)"""
            )
        # Longest prefix first so "swiss re" does not swallow "swiss reinsurance brokers" wrongly.
        self._prefix_aliases = sorted(prefixes, key=lambda p: -len(p[0]))
        self._alias_cache = None

    def _load_aliases(self) -> dict[str, CompanyRef]:
        """Exact aliases (``company_key`` → company), cached until the next sync."""
        if self._alias_cache is None:
            rows = self.conn.execute(
                """SELECT a.alias_key, c.id, c.key, c.name, c.sector, c.in_registry
                   FROM company_aliases a JOIN companies c ON c.id = a.company_id"""
            ).fetchall()
            self._alias_cache = {r[0]: CompanyRef(r[1], r[2], r[3], r[4], bool(r[5])) for r in rows}
        return self._alias_cache

    def _company_by_id(self, cid: int) -> CompanyRef:
        r = self.conn.execute(
            "SELECT id, key, name, sector, in_registry FROM companies WHERE id=?", (cid,)
        ).fetchone()
        return CompanyRef(r[0], r[1], r[2], r[3], bool(r[4]))

    def resolve_company(self, name: str | None) -> CompanyRef | None:
        """Map a raw company name to a company row, creating an 'auto:' company if unknown.

        Lookup order: exact alias, then prefix aliases (longest first; a short last word
        needs a word boundary), then a new ``auto:<company_key>`` company with sector
        ``other``. Returns None only for an empty name.
        """
        key = company_key(name)
        if not key:
            return None
        aliases = self._load_aliases()
        if key in aliases:
            return aliases[key]
        for prefix, cid in self._prefix_aliases:
            # Short last words ("Swiss Re*", "AXA*") need a word boundary so they do not swallow
            # "Swiss Retail" or "Axalta"; longer ones ("Zürich Versicherung*") match any suffix.
            short = len(prefix.rsplit(" ", 1)[-1]) <= 3
            if (
                key == prefix
                or key.startswith(prefix + " ")
                or (not short and key.startswith(prefix))
            ):
                ref = self._company_by_id(cid)
                aliases[key] = ref
                return ref
        now = utcnow()
        with self.conn:
            self.conn.execute(
                """INSERT INTO companies (key, name, sector, in_registry, created_at)
                   VALUES (?, ?, 'other', 0, ?) ON CONFLICT(key) DO NOTHING""",
                (f"auto:{key}", (name or key).strip(), now),
            )
            cid = self.conn.execute(
                "SELECT id FROM companies WHERE key=?", (f"auto:{key}",)
            ).fetchone()[0]
            self.conn.execute(
                "INSERT OR IGNORE INTO company_aliases (alias_key, company_id) VALUES (?, ?)",
                (key, cid),
            )
        ref = self._company_by_id(cid)
        aliases[key] = ref
        return ref

    # ================================================================== runs
    def start_run(self, trigger: str, classifier_version: str) -> int:
        """Insert a ``scrape_runs`` row with status ``running``; return its ID."""
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO scrape_runs (started_at, trigger, classifier_version) VALUES (?, ?, ?)",
                (utcnow(), trigger, classifier_version),
            )
        return int(cur.lastrowid or 0)

    def finish_run(self, run_id: int, status: str, notes: str | None = None) -> None:
        """Set the final run status and the joined warnings."""
        with self.conn:
            self.conn.execute(
                "UPDATE scrape_runs SET finished_at=?, status=?, notes=? WHERE id=?",
                (utcnow(), status, notes, run_id),
            )

    def start_source_run(self, run_id: int, source: str) -> int:
        """Insert a ``source_runs`` row with status ``running``; return its ID."""
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO source_runs (run_id, source, started_at) VALUES (?, ?, ?)",
                (run_id, source, utcnow()),
            )
        return int(cur.lastrowid or 0)

    def finish_source_run(self, source_run_id: int, **fields: Any) -> None:
        """Store a source's final status and counters (keys are ``source_runs`` columns)."""
        fields["finished_at"] = utcnow()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.conn:
            self.conn.execute(
                f"UPDATE source_runs SET {cols} WHERE id=?", (*fields.values(), source_run_id)
            )

    def recent_fetch_counts(self, source: str, limit: int, before_run: int) -> list[int]:
        """``fetched`` counts of the source's last ``limit`` ``ok`` runs before ``before_run``."""
        rows = self.conn.execute(
            """SELECT fetched FROM source_runs
               WHERE source=? AND status='ok' AND run_id < ? ORDER BY run_id DESC LIMIT ?""",
            (source, before_run, limit),
        ).fetchall()
        return [r[0] for r in rows]

    def last_successful_run(self) -> sqlite3.Row | None:
        """Latest run with status ``ok`` or ``partial``."""
        return self.conn.execute(
            """SELECT * FROM scrape_runs WHERE status IN ('ok', 'partial')
               ORDER BY id DESC LIMIT 1"""
        ).fetchone()

    def latest_run(self) -> sqlite3.Row | None:
        """Latest run of any status."""
        return self.conn.execute("SELECT * FROM scrape_runs ORDER BY id DESC LIMIT 1").fetchone()

    def source_runs_for(self, run_id: int) -> list[sqlite3.Row]:
        """All ``source_runs`` rows of a run, by source name."""
        return self.conn.execute(
            "SELECT * FROM source_runs WHERE run_id=? ORDER BY source", (run_id,)
        ).fetchall()

    # ================================================================== jobs
    def _job_row(self, where: str, params: Sequence[Any]) -> JobRow | None:
        r = self.conn.execute(
            f"""SELECT id, fingerprint, status, description, classifier_version, canton, title
                FROM jobs WHERE {where}""",
            params,
        ).fetchone()
        return JobRow(*r) if r else None

    def find_by_source(self, source: str, source_job_id: str) -> JobRow | None:
        """The job that this exact listing belongs to."""
        return self._job_row(
            "id = (SELECT job_id FROM job_sources WHERE source=? AND source_job_id=?)",
            (source, source_job_id),
        )

    def find_by_fingerprint(self, fingerprint: str) -> JobRow | None:
        """The job with this cross-source fingerprint."""
        return self._job_row("fingerprint=?", (fingerprint,))

    def find_same_posting(
        self, company_id: int | None, title_key: str, canton: str | None
    ) -> JobRow | None:
        """Cross-source match when the canton is unknown on one side."""
        if company_id is None:
            return None
        rows = self.conn.execute(
            """SELECT id, fingerprint, status, description, classifier_version, canton, title
               FROM jobs WHERE company_id=? AND title_key=?
               ORDER BY status = 'active' DESC, last_seen_at DESC""",
            (company_id, title_key),
        ).fetchall()
        candidates = [JobRow(*r) for r in rows if canton is None or r[5] is None or r[5] == canton]
        return candidates[0] if len(candidates) == 1 else None

    def insert_job(self, data: JobData, run_id: int, now: str) -> int:
        """Insert a new active job first seen in ``run_id``; return its ID."""
        with self.conn:
            cur = self.conn.execute(
                """INSERT INTO jobs (fingerprint, company_id, company_name_raw, title,
                     title_normalized, title_key, description, location_raw, city, canton,
                     postal_code, remote, workload_min, workload_max, employment_type, salary_min,
                     salary_max, salary_period, languages_required, seniority, category,
                     relevance_score, is_relevant, is_borderline, matched_terms,
                     classifier_version, llm_verdict, posted_at, first_seen_at, last_seen_at,
                     first_run_id, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    data.fingerprint, data.company_id, data.company_name_raw, data.title,
                    data.title_normalized, data.title_key, data.description, data.location_raw,
                    data.city, data.canton, data.postal_code, int(data.remote), data.workload_min,
                    data.workload_max, data.employment_type, data.salary_min, data.salary_max,
                    data.salary_period, _json(data.languages_required), data.seniority,
                    data.category, data.relevance_score, int(data.is_relevant),
                    int(data.is_borderline), _json(data.matched_terms), data.classifier_version,
                    _json(data.llm_verdict), data.posted_at, now, now, run_id, now,
                ),
            )  # fmt: skip
        return int(cur.lastrowid or 0)

    def touch_job(self, job_id: int, now: str) -> bool:
        """Mark a job as seen; reopen it if it was closed. Returns True when reopened."""
        with self.conn:
            row = self.conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
            reopened = row is not None and row[0] == "closed"
            self.conn.execute(
                """UPDATE jobs SET last_seen_at=?, updated_at=?, status='active', closed_at=NULL,
                     reopen_count = reopen_count + ?
                   WHERE id=?""",
                (now, now, int(reopened), job_id),
            )
        return reopened

    def update_job(self, job_id: int, now: str, **fields: Any) -> None:
        """Update the given columns; JSON and boolean values are converted for storage.

        Keys are interpolated into SQL, so only pass internal column names.
        """
        if not fields:
            return
        for k in ("matched_terms", "llm_verdict", "languages_required"):
            if k in fields and not isinstance(fields[k], str | None):
                fields[k] = _json(fields[k])
        for k in ("is_relevant", "is_borderline", "remote"):
            if k in fields:
                fields[k] = int(bool(fields[k]))
        fields["updated_at"] = now
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.conn:
            self.conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))

    def fill_missing(self, job_id: int, now: str, data: JobData) -> None:
        """Fill columns that are NULL on the stored job with newly available values."""
        candidates = {
            "description": data.description,
            "city": data.city,
            "canton": data.canton,
            "postal_code": data.postal_code,
            "workload_min": data.workload_min,
            "workload_max": data.workload_max,
            "posted_at": data.posted_at,
            "salary_min": data.salary_min,
            "salary_max": data.salary_max,
            "salary_period": data.salary_period,
        }
        current = self.conn.execute(
            f"SELECT {', '.join(candidates)} FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        updates = {
            k: v
            for (k, v), cur in zip(candidates.items(), current, strict=True)
            if cur is None and v is not None
        }
        self.update_job(job_id, now, **updates)

    def link_source(
        self, job_id: int, source: str, source_job_id: str, url: str, raw: dict[str, Any], now: str
    ) -> None:
        """Upsert a listing for the job and reset its ``missed_runs`` to 0."""
        with self.conn:
            self.conn.execute(
                """INSERT INTO job_sources (job_id, source, source_job_id, url, first_seen_at,
                     last_seen_at, missed_runs, raw)
                   VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                   ON CONFLICT(source, source_job_id) DO UPDATE SET job_id=excluded.job_id,
                     url=excluded.url, last_seen_at=excluded.last_seen_at, missed_runs=0,
                     raw=excluded.raw""",
                (job_id, source, source_job_id, url, now, now, _json(raw)),
            )

    def observe(self, run_id: int, job_id: int) -> None:
        """Record that the job was seen in this run (idempotent)."""
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO job_observations (run_id, job_id) VALUES (?, ?)",
                (run_id, job_id),
            )

    # ============================================================ lifecycle
    def increment_missed(self, source: str, seen_source_ids: set[str]) -> None:
        """After a healthy run of `source`, count a miss for every posting it no longer lists."""
        with self.conn:
            self.conn.execute("CREATE TEMP TABLE IF NOT EXISTS _seen (sid TEXT PRIMARY KEY)")
            self.conn.execute("DELETE FROM _seen")
            self.conn.executemany(
                "INSERT OR IGNORE INTO _seen (sid) VALUES (?)", ((s,) for s in seen_source_ids)
            )
            self.conn.execute(
                """UPDATE job_sources SET missed_runs = missed_runs + 1
                   WHERE source=? AND source_job_id NOT IN (SELECT sid FROM _seen)
                     AND job_id IN (SELECT id FROM jobs WHERE status='active')""",
                (source,),
            )

    def close_candidates(self, active_sources: Sequence[str], threshold: int) -> list[sqlite3.Row]:
        """Active jobs whose every listing on an enabled source has been missing long enough."""
        if not active_sources:
            return []
        ph = ",".join("?" * len(active_sources))
        return self.conn.execute(
            f"""SELECT j.id, j.is_relevant, j.title FROM jobs j
                WHERE j.status='active'
                  AND EXISTS (SELECT 1 FROM job_sources s WHERE s.job_id=j.id AND s.source IN ({ph}))
                  AND NOT EXISTS (SELECT 1 FROM job_sources s WHERE s.job_id=j.id
                                  AND s.source IN ({ph}) AND s.missed_runs < ?)""",
            (*active_sources, *active_sources, threshold),
        ).fetchall()

    def job_listings(self, job_id: int) -> list[sqlite3.Row]:
        """All listings (source, source_job_id, url) of a job."""
        return self.conn.execute(
            "SELECT id, source, source_job_id, url FROM job_sources WHERE job_id=?", (job_id,)
        ).fetchall()

    def reset_missed(self, job_id: int) -> None:
        """Set ``missed_runs`` of every listing of the job back to 0."""
        with self.conn:
            self.conn.execute("UPDATE job_sources SET missed_runs=0 WHERE job_id=?", (job_id,))

    def close_job(self, job_id: int, now: str) -> None:
        # The posting disappeared some time after it was last seen; last_seen_at is the
        # best available estimate for time-on-market analysis.
        with self.conn:
            self.conn.execute(
                """UPDATE jobs SET status='closed', closed_at=last_seen_at, updated_at=?
                   WHERE id=? AND status='active'""",
                (now, job_id),
            )

    def close_stale(self, older_than_iso: str, now: str) -> int:
        """Safety net: close jobs no enabled source has reported for a long time."""
        with self.conn:
            cur = self.conn.execute(
                """UPDATE jobs SET status='closed', closed_at=last_seen_at, updated_at=?
                   WHERE status='active' AND last_seen_at < ?""",
                (now, older_than_iso),
            )
        return cur.rowcount

    # ============================================================ queries
    def query_jobs(self, f: JobFilter) -> list[JobRecord]:
        """Jobs matching the filter, as public records with company, sources and best URL."""
        where: list[str] = []
        params: list[Any] = []
        if f.status:
            where.append("j.status = ?")
            params.append(f.status)
        if f.relevant_only:
            where.append(
                "(j.is_relevant = 1" + (" OR j.is_borderline = 1)" if f.include_borderline else ")")
            )
        for col, values in (
            ("j.seniority", f.seniorities),
            ("j.category", f.categories),
            ("j.canton", f.cantons),
            ("c.sector", f.sectors),
        ):
            if values:
                where.append(f"{col} IN ({','.join('?' * len(values))})")
                params.extend(str(v) for v in values)
        if f.min_workload:
            where.append("(j.workload_max IS NULL OR j.workload_max >= ?)")
            params.append(f.min_workload)
        if f.first_seen_after:
            where.append("j.first_seen_at > ?")
            params.append(f.first_seen_after)
        if f.first_run_id is not None:
            where.append("j.first_run_id = ?")
            params.append(f.first_run_id)
        if f.search:
            where.append("(j.title LIKE ? OR c.name LIKE ? OR j.company_name_raw LIKE ?)")
            params.extend([f"%{f.search}%"] * 3)
        if f.not_notified_channel:
            where.append(
                "NOT EXISTS (SELECT 1 FROM notifications n WHERE n.job_id=j.id AND n.channel=?)"
            )
            params.append(f.not_notified_channel)
        order = (
            "j.first_seen_at DESC, j.relevance_score DESC"
            if f.order == "newest"
            else "j.relevance_score DESC, j.first_seen_at DESC"
        )
        sql = f"""SELECT j.*, c.name AS company, c.sector AS sector,
                    (SELECT group_concat(DISTINCT s.source) FROM job_sources s WHERE s.job_id=j.id)
                        AS sources,
                    (SELECT s.url FROM job_sources s WHERE s.job_id=j.id
                     ORDER BY s.source LIKE 'company:%' DESC, s.last_seen_at DESC LIMIT 1) AS url
                  FROM jobs j LEFT JOIN companies c ON c.id = j.company_id
                  {"WHERE " + " AND ".join(where) if where else ""}
                  ORDER BY {order}"""
        if f.limit:
            sql += f" LIMIT {int(f.limit)}"
        rows = self.conn.execute(sql, params).fetchall()
        records = [_to_record(r) for r in rows]
        if f.languages:
            allowed = {lang.lower() for lang in f.languages}
            records = [r for r in records if set(r.languages_required) <= allowed]
        return records

    def get_job(self, job_id: int) -> sqlite3.Row | None:
        """Every column of one job plus company name and sector."""
        return self.conn.execute(
            """SELECT j.*, c.name AS company, c.sector AS sector FROM jobs j
               LEFT JOIN companies c ON c.id=j.company_id WHERE j.id=?""",
            (job_id,),
        ).fetchone()

    def iter_jobs_for_reclassify(self) -> list[sqlite3.Row]:
        """All jobs with the inputs the classifier needs, including any stored category hint."""
        return self.conn.execute(
            """SELECT j.id, j.title, j.description, j.fingerprint, j.llm_verdict,
                      c.sector AS sector,
                      (SELECT json_extract(s.raw, '$.hints.category_hint') FROM job_sources s
                       WHERE s.job_id = j.id AND json_extract(s.raw, '$.hints.category_hint')
                       IS NOT NULL LIMIT 1) AS category_hint
               FROM jobs j LEFT JOIN companies c ON c.id=j.company_id"""
        ).fetchall()

    def mark_notified(self, job_ids: Iterable[int], channel: str) -> None:
        """Record that these jobs were delivered to ``channel`` (idempotent)."""
        now = utcnow()
        with self.conn:
            self.conn.executemany(
                "INSERT OR IGNORE INTO notifications (job_id, channel, sent_at) VALUES (?, ?, ?)",
                ((jid, channel, now) for jid in job_ids),
            )

    # ============================================================ LLM cache
    def llm_cache_get(self, fingerprint: str, model: str, prompt_version: str) -> dict | None:
        """Cached LLM verdict, if any."""
        r = self.conn.execute(
            """SELECT verdict FROM llm_cache WHERE fingerprint=? AND model=? AND prompt_version=?""",
            (fingerprint, model, prompt_version),
        ).fetchone()
        return json.loads(r[0]) if r else None

    def llm_cache_put(
        self, fingerprint: str, model: str, prompt_version: str, verdict: dict
    ) -> None:
        """Store (or replace) an LLM verdict."""
        with self.conn:
            self.conn.execute(
                """INSERT OR REPLACE INTO llm_cache (fingerprint, model, prompt_version, verdict,
                     created_at) VALUES (?, ?, ?, ?, ?)""",
                (fingerprint, model, prompt_version, _json(verdict), utcnow()),
            )

    # ============================================================ stats
    def stats(self, months: int = 12) -> dict[str, Any]:
        """Counts for ``actjobs stats``: active/all-time totals, breakdowns and monthly trend."""
        q = self.conn.execute
        return {
            "active_relevant": q(
                "SELECT COUNT(*) FROM jobs WHERE status='active' AND is_relevant=1"
            ).fetchone()[0],
            "active_total": q("SELECT COUNT(*) FROM jobs WHERE status='active'").fetchone()[0],
            "all_time_relevant": q("SELECT COUNT(*) FROM jobs WHERE is_relevant=1").fetchone()[0],
            "by_category": [
                dict(r)
                for r in q(
                    """SELECT category, COUNT(*) AS active FROM jobs
                       WHERE status='active' AND is_relevant=1 GROUP BY 1 ORDER BY 2 DESC"""
                )
            ],
            "by_seniority": [
                dict(r)
                for r in q(
                    """SELECT seniority, COUNT(*) AS active FROM jobs
                       WHERE status='active' AND is_relevant=1 GROUP BY 1 ORDER BY 2 DESC"""
                )
            ],
            "top_companies": [
                dict(r)
                for r in q(
                    """SELECT COALESCE(c.name, j.company_name_raw) AS company, c.sector,
                              COUNT(*) AS active
                       FROM jobs j LEFT JOIN companies c ON c.id=j.company_id
                       WHERE j.status='active' AND j.is_relevant=1
                       GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 15"""
                )
            ],
            "by_canton": [
                dict(r)
                for r in q(
                    """SELECT COALESCE(canton, '?') AS canton, COUNT(*) AS active FROM jobs
                       WHERE status='active' AND is_relevant=1 GROUP BY 1 ORDER BY 2 DESC"""
                )
            ],
            "monthly_new": [
                dict(r)
                for r in q(
                    """SELECT strftime('%Y-%m', first_seen_at) AS month, COUNT(*) AS new_relevant,
                              SUM(seniority IN ('intern','working_student','trainee','graduate',
                                                'junior')) AS entry_level
                       FROM jobs WHERE is_relevant=1 GROUP BY 1 ORDER BY 1 DESC LIMIT ?""",
                    (months,),
                )
            ],
            "avg_days_open_closed": q(
                """SELECT ROUND(AVG(julianday(closed_at) - julianday(first_seen_at)), 1)
                   FROM jobs WHERE status='closed' AND is_relevant=1"""
            ).fetchone()[0],
        }


def _to_record(r: sqlite3.Row) -> JobRecord:
    """Convert a ``query_jobs`` row to the public record type."""
    return JobRecord(
        id=r["id"],
        title=r["title_normalized"] or r["title"],
        company=r["company"] or r["company_name_raw"],
        sector=r["sector"],
        city=r["city"],
        canton=r["canton"],
        url=r["url"],
        category=r["category"],
        seniority=r["seniority"],
        relevance_score=r["relevance_score"],
        is_relevant=bool(r["is_relevant"]),
        workload_min=r["workload_min"],
        workload_max=r["workload_max"],
        employment_type=r["employment_type"],
        languages_required=json.loads(r["languages_required"] or "[]"),
        posted_at=r["posted_at"],
        first_seen_at=r["first_seen_at"],
        last_seen_at=r["last_seen_at"],
        status=r["status"],
        sources=(r["sources"] or "").split(",") if r["sources"] else [],
    )
