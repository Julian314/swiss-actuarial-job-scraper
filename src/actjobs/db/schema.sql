-- Schema version 1. All timestamps are ISO-8601 UTC strings ("2026-10-12T05:00:00+00:00").

CREATE TABLE IF NOT EXISTS companies (
    id          INTEGER PRIMARY KEY,
    key         TEXT NOT NULL UNIQUE,          -- registry key, or "auto:<normalized name>"
    name        TEXT NOT NULL,
    sector      TEXT NOT NULL DEFAULT 'other',
    website     TEXT,
    in_registry INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS company_aliases (
    alias_key  TEXT PRIMARY KEY,              -- normalize.company_key(name)
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS scrape_runs (
    id          INTEGER PRIMARY KEY,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL DEFAULT 'running', -- running | ok | partial | failed
    trigger     TEXT NOT NULL DEFAULT 'manual',  -- manual | schedule | systemd
    classifier_version TEXT,
    notes       TEXT
);

CREATE TABLE IF NOT EXISTS source_runs (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES scrape_runs(id) ON DELETE CASCADE,
    source      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL DEFAULT 'running', -- ok | degraded | unhealthy | blocked | failed
    fetched     INTEGER NOT NULL DEFAULT 0,      -- postings returned by the source
    swiss       INTEGER NOT NULL DEFAULT 0,      -- postings located in Switzerland
    stored      INTEGER NOT NULL DEFAULT 0,
    new         INTEGER NOT NULL DEFAULT 0,
    reopened    INTEGER NOT NULL DEFAULT 0,
    closed      INTEGER NOT NULL DEFAULT 0,
    errors      INTEGER NOT NULL DEFAULT 0,
    requests    INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    duration_s  REAL,
    UNIQUE (run_id, source)
);

CREATE TABLE IF NOT EXISTS jobs (
    id                 INTEGER PRIMARY KEY,
    fingerprint        TEXT NOT NULL UNIQUE,
    company_id         INTEGER REFERENCES companies(id),
    company_name_raw   TEXT,
    title              TEXT NOT NULL,
    title_normalized   TEXT NOT NULL,           -- display title without gender/workload noise
    title_key          TEXT NOT NULL,           -- folded alnum key used for dedupe
    description        TEXT,
    location_raw       TEXT,
    city               TEXT,
    canton             TEXT,
    postal_code        TEXT,
    remote             INTEGER NOT NULL DEFAULT 0,
    workload_min       INTEGER,
    workload_max       INTEGER,
    employment_type    TEXT,
    salary_min         INTEGER,
    salary_max         INTEGER,
    salary_period      TEXT,
    languages_required TEXT,                    -- JSON array of ISO 639-1 codes
    seniority          TEXT NOT NULL DEFAULT 'unspecified',
    category           TEXT NOT NULL DEFAULT 'other',
    relevance_score    REAL NOT NULL DEFAULT 0,
    is_relevant        INTEGER NOT NULL DEFAULT 0,
    is_borderline      INTEGER NOT NULL DEFAULT 0,
    matched_terms      TEXT,                    -- JSON array
    classifier_version TEXT,
    llm_verdict        TEXT,                    -- JSON object or NULL
    posted_at          TEXT,
    first_seen_at      TEXT NOT NULL,
    last_seen_at       TEXT NOT NULL,
    closed_at          TEXT,
    status             TEXT NOT NULL DEFAULT 'active', -- active | closed
    reopen_count       INTEGER NOT NULL DEFAULT 0,
    first_run_id       INTEGER REFERENCES scrape_runs(id),
    updated_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_status_relevant ON jobs(status, is_relevant);
CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen_at);
CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company_id, title_key);
CREATE INDEX IF NOT EXISTS idx_jobs_category ON jobs(category, seniority);

CREATE TABLE IF NOT EXISTS job_sources (
    id            INTEGER PRIMARY KEY,
    job_id        INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    source        TEXT NOT NULL,
    source_job_id TEXT NOT NULL,
    url           TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    missed_runs   INTEGER NOT NULL DEFAULT 0,   -- consecutive healthy runs without this posting
    raw           TEXT,                         -- compact JSON of the source record
    UNIQUE (source, source_job_id)
);
CREATE INDEX IF NOT EXISTS idx_job_sources_job ON job_sources(job_id);

CREATE TABLE IF NOT EXISTS job_observations (
    run_id INTEGER NOT NULL REFERENCES scrape_runs(id) ON DELETE CASCADE,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    PRIMARY KEY (run_id, job_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS notifications (
    job_id  INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    channel TEXT NOT NULL,                      -- e.g. "discord:<channel id>", "digest"
    sent_at TEXT NOT NULL,
    PRIMARY KEY (job_id, channel)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS llm_cache (
    fingerprint    TEXT NOT NULL,
    model          TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    verdict        TEXT NOT NULL,               -- JSON
    created_at     TEXT NOT NULL,
    PRIMARY KEY (fingerprint, model, prompt_version)
) WITHOUT ROWID;

-- ----------------------------------------------------------------- analysis views
CREATE VIEW IF NOT EXISTS v_jobs AS
SELECT j.*, c.name AS company, c.sector AS sector,
       (SELECT url FROM job_sources s WHERE s.job_id = j.id ORDER BY s.last_seen_at DESC LIMIT 1) AS url,
       CAST(julianday(COALESCE(j.closed_at, j.last_seen_at)) - julianday(j.first_seen_at) AS INTEGER)
           AS days_open
FROM jobs j LEFT JOIN companies c ON c.id = j.company_id;

CREATE VIEW IF NOT EXISTS v_active_relevant AS
SELECT * FROM v_jobs WHERE status = 'active' AND is_relevant = 1;

CREATE VIEW IF NOT EXISTS v_daily_new_by_category AS
SELECT date(first_seen_at) AS day, category, seniority, COUNT(*) AS new_jobs
FROM jobs WHERE is_relevant = 1
GROUP BY 1, 2, 3;

CREATE VIEW IF NOT EXISTS v_monthly_by_company_sector AS
SELECT strftime('%Y-%m', j.first_seen_at) AS month, COALESCE(c.sector, 'other') AS sector,
       COALESCE(c.name, j.company_name_raw) AS company, j.category, COUNT(*) AS new_jobs,
       ROUND(AVG(CASE WHEN j.status = 'closed'
                      THEN julianday(j.closed_at) - julianday(j.first_seen_at) END), 1) AS avg_days_open
FROM jobs j LEFT JOIN companies c ON c.id = j.company_id
WHERE j.is_relevant = 1
GROUP BY 1, 2, 3, 4;

CREATE VIEW IF NOT EXISTS v_source_health AS
SELECT r.started_at, s.source, s.status, s.fetched, s.swiss, s.new, s.closed, s.errors,
       s.requests, s.duration_s, s.error
FROM source_runs s JOIN scrape_runs r ON r.id = s.run_id
ORDER BY r.started_at DESC;
