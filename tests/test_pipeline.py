"""End-to-end runs against a fake jobs.ch (recorded fixtures, no network)."""

from __future__ import annotations

import sqlite3

import pytest

from actjobs.db.repository import JobFilter
from actjobs.models import SourceStatus
from actjobs.service import JobService

VALUCOR = "6a75a11c-5777-4e25-84a7-0041c3cce221"


def no_sleep(_s: float) -> None:
    return None


@pytest.fixture
def svc(app_config) -> JobService:
    return JobService(cfg=app_config)


def run(svc: JobService, **kw):
    return svc.run_scrape(sleep=no_sleep, **kw)


def db(svc: JobService) -> sqlite3.Connection:
    conn = sqlite3.connect(svc.cfg.db_path)
    conn.row_factory = sqlite3.Row
    return conn


def job_by_title(conn: sqlite3.Connection, fragment: str) -> sqlite3.Row:
    rows = conn.execute("SELECT * FROM jobs WHERE title LIKE ?", (f"%{fragment}%",)).fetchall()
    assert len(rows) == 1, [r["title"] for r in rows]
    return rows[0]


def test_first_run_stores_and_classifies(svc, jobsch) -> None:
    result, digest = run(svc)
    assert result.status == "ok", result.warnings
    src = result.sources[0]
    assert src.name == "jobs.ch" and src.status is SourceStatus.OK
    conn = db(svc)

    valucor = job_by_title(conn, "Junior Aktuar")
    assert valucor["is_relevant"] == 1
    assert valucor["seniority"] == "junior"
    assert valucor["category"] == "actuarial"
    assert valucor["canton"] == "ZH"
    assert (valucor["workload_min"], valucor["workload_max"]) == (80, 100)
    assert "SST" in (valucor["description"] or "")  # detail page fetched for promising jobs
    company = conn.execute(
        "SELECT * FROM companies WHERE id=?", (valucor["company_id"],)
    ).fetchone()
    assert company["key"] == "valucor" and company["sector"] == "consulting"

    werkstudent = job_by_title(conn, "Werkstudent Aktuariat")
    assert werkstudent["seniority"] == "working_student"

    # stored (came from the actuarial category listing) but not relevant
    coder = job_by_title(conn, "Medizinischer Codierer")
    assert coder["is_relevant"] == 0

    # Liechtenstein (Schaan) postings are excluded entirely
    assert conn.execute("SELECT COUNT(*) FROM jobs WHERE city='Schaan'").fetchone()[0] == 0
    # Fuzzy-search noise from unknown companies is not stored
    assert (
        conn.execute("SELECT COUNT(*) FROM jobs WHERE title LIKE 'Architekt%'").fetchone()[0] == 0
    )

    titles = {j.title for j in digest.jobs}
    assert "Junior Aktuar (Actuarial Consultant)" in titles
    assert "Werkstudent Aktuariat" in titles
    assert not any(t.startswith("Senior Aktuar") for t in titles)  # hidden by seniority filter
    assert digest.hidden_new >= 1

    reports = list((svc.cfg.root / "reports").glob("*.md"))
    assert len(reports) == 1 and "Junior Aktuar" in reports[0].read_text()


def test_cross_listing_dedupe(svc, jobsch) -> None:
    run(svc)
    conn = db(svc)
    job = job_by_title(conn, "Reinsurance Pricing Actuary")
    listings = conn.execute("SELECT * FROM job_sources WHERE job_id=?", (job["id"],)).fetchall()
    # the same Swiss Life job is listed under two IDs on jobs.ch
    assert len(listings) == 2


def test_second_run_is_idempotent(svc, jobsch) -> None:
    run(svc)
    conn = db(svc)
    n_jobs = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    detail_requests = sum("/detail/" in u for u in jobsch.requests)

    r2, d2 = run(svc)
    assert r2.status == "ok"
    assert r2.sources[0].new == 0 and d2.jobs == []
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == n_jobs
    assert conn.execute("SELECT COUNT(DISTINCT run_id) FROM job_observations").fetchone()[0] == 2
    # descriptions are not fetched again
    assert sum("/detail/" in u for u in jobsch.requests) == detail_requests


def test_job_closes_after_missed_runs_and_reopens(svc, jobsch) -> None:
    run(svc)
    jobsch.removed_ids.add(VALUCOR)
    jobsch.gone_ids.add(VALUCOR)

    run(svc)  # missed once (threshold is 2)
    conn = db(svc)
    assert job_by_title(conn, "Junior Aktuar")["status"] == "active"

    result, _ = run(svc)  # missed twice -> verified gone -> closed
    row = job_by_title(conn, "Junior Aktuar")
    assert row["status"] == "closed"
    assert row["closed_at"] == row["last_seen_at"]
    assert result.closed >= 1

    jobsch.removed_ids.clear()
    jobsch.gone_ids.clear()
    run(svc)
    row = job_by_title(conn, "Junior Aktuar")
    assert row["status"] == "active" and row["reopen_count"] == 1 and row["closed_at"] is None


def test_missing_but_still_online_is_not_closed(svc, jobsch) -> None:
    run(svc)
    jobsch.removed_ids.add(VALUCOR)  # gone from listings, detail page still live
    run(svc)
    run(svc)
    conn = db(svc)
    assert job_by_title(conn, "Junior Aktuar")["status"] == "active"
    missed = conn.execute(
        "SELECT MAX(missed_runs) FROM job_sources WHERE source_job_id=?", (VALUCOR,)
    ).fetchone()[0]
    assert missed == 0  # verification reset the counter


def test_failed_listing_never_closes_jobs(svc, jobsch) -> None:
    run(svc)
    jobsch.fail_category = True
    jobsch.removed_ids.add(VALUCOR)
    jobsch.gone_ids.add(VALUCOR)
    for _ in range(3):
        result, digest = run(svc)
        assert result.sources[0].status is SourceStatus.DEGRADED
        assert result.status == "partial"
        assert any("jobs.ch" in w for w in digest.warnings)
    assert job_by_title(db(svc), "Junior Aktuar")["status"] == "active"


def test_sudden_drop_marks_source_unhealthy(svc, jobsch) -> None:
    run(svc)
    run(svc)
    # keep only one posting everywhere: far below the rolling average
    keep = jobsch.ids("category")[0]
    for key in ("category", "p1", "p2"):
        for i in jobsch.ids(key):
            if i != keep:
                jobsch.removed_ids.add(i)
    for _ in range(3):
        result, _ = run(svc)
        assert result.sources[0].status is SourceStatus.UNHEALTHY
    conn = db(svc)
    assert conn.execute("SELECT COUNT(*) FROM jobs WHERE status='closed'").fetchone()[0] == 0


def test_robots_block_is_reported(svc, jobsch) -> None:
    jobsch.robots = "User-agent: *\nDisallow: /\n"
    result, digest = run(svc)
    assert result.sources[0].status is SourceStatus.BLOCKED
    assert result.status == "failed"
    assert digest.warnings


def test_dry_run_writes_nothing(svc, jobsch) -> None:
    result, digest = run(svc, dry_run=True)
    assert result.sources[0].new > 0
    assert digest.jobs
    assert not svc.cfg.db_path.exists()
    assert not (svc.cfg.root / "reports").exists()


def test_dry_run_on_existing_db_leaves_it_untouched(svc, jobsch) -> None:
    run(svc)
    conn = db(svc)
    before = conn.execute("SELECT COUNT(*) FROM scrape_runs").fetchone()[0]
    run(svc, dry_run=True)
    assert conn.execute("SELECT COUNT(*) FROM scrape_runs").fetchone()[0] == before


def test_service_queries_for_bot(svc, jobsch) -> None:
    run(svc)
    jobs = svc.unnotified("discord:test")
    assert jobs and all(j.is_relevant for j in jobs)
    svc.mark_notified([j.id for j in jobs], "discord:test")
    assert svc.unnotified("discord:test") == []
    # all levels, including senior
    everything = svc.query_jobs(JobFilter())
    assert any(j.seniority == "senior" for j in everything)
    s = svc.stats()
    assert s["active_relevant"] == len(everything)
    assert s["by_category"][0]["category"] == "actuarial"


def test_reclassify_after_rule_change(svc, jobsch) -> None:
    run(svc)
    conn = db(svc)
    assert job_by_title(conn, "Werkstudent Aktuariat")["is_relevant"] == 1
    # an absurd veto for "werkstudent" flips that job
    svc.cfg.keywords["exclude"].append({"pattern": "werkstudent", "veto": True})
    svc.cfg.keywords["veto_override"] = 100
    from actjobs.pipeline.classify import Classifier

    svc.classifier = Classifier(svc.cfg.keywords, "changed")
    res = svc.reclassify(use_llm=False)
    assert res["no_longer_relevant"] >= 1
    row = job_by_title(conn, "Werkstudent Aktuariat")
    assert row["is_relevant"] == 0 and row["classifier_version"].endswith("-changed")


def test_concurrent_run_is_refused(svc, jobsch) -> None:
    from actjobs.service import RunInProgressError

    with svc._lock(), pytest.raises(RunInProgressError):
        run(svc)
