# Data model (SQLite)

Schema: `src/actjobs/db/schema.sql`. Migrations: `src/actjobs/db/migrate.py`.
Access: `src/actjobs/db/repository.py`, which holds all SQL.
Default location: `data/jobs.db`, plus `-wal`/`-shm` files while it's open, and `data/jobs.lock`.

## 1. Entity-relationship overview

```mermaid
erDiagram
    companies ||--o{ company_aliases : "is known as"
    companies ||--o{ jobs : employs
    jobs ||--|{ job_sources : "is listed as"
    jobs ||--o{ job_observations : "seen in"
    scrape_runs ||--o{ job_observations : records
    scrape_runs ||--o{ source_runs : "has one per source"
    scrape_runs ||--o{ jobs : "first_run_id"
    jobs ||--o{ notifications : "sent to channel"
    jobs }o..o{ llm_cache : "by fingerprint (no FK)"

    companies {
        int id PK
        text key UK "registry key or auto:<name>"
        text name
        text sector
        int in_registry
    }
    company_aliases {
        text alias_key PK "company_key(name)"
        int company_id FK
    }
    jobs {
        int id PK
        text fingerprint UK
        int company_id FK
        text title
        text title_key
        text canton
        text category
        text seniority
        real relevance_score
        int is_relevant
        text status "active | closed"
        text first_seen_at
        text last_seen_at
        text closed_at
        int first_run_id FK
    }
    job_sources {
        int id PK
        int job_id FK
        text source
        text source_job_id
        int missed_runs
        text raw "JSON"
    }
    job_observations {
        int run_id PK
        int job_id PK
    }
    scrape_runs {
        int id PK
        text started_at
        text status
        text trigger
        text classifier_version
    }
    source_runs {
        int id PK
        int run_id FK
        text source
        text status
        int fetched
    }
    notifications {
        int job_id PK
        text channel PK
        text sent_at
    }
    llm_cache {
        text fingerprint PK
        text model PK
        text prompt_version PK
        text verdict "JSON"
    }
```

The **central idea:** a `jobs` row is one real-world opening, and a `job_sources` row is one
place where that opening is listed. A job seen on jobs.ch, jobup.ch and Swiss Re's site is
1 job with 3 listings.

## 2. Conventions

- **Timestamps** are ISO-8601 UTC `TEXT` with second precision, e.g. `2026-10-12T05:00:00+00:00`,
  produced by `repository.utcnow()`. They sort lexicographically, and SQLite's `date()`,
  `strftime()` and `julianday()` accept them.
- **Booleans** are `INTEGER` 0/1 (`is_relevant`, `is_borderline`, `remote`, `in_registry`).
- **JSON columns** are compact JSON `TEXT`: `languages_required` and `matched_terms` (arrays),
  `llm_verdict`, `job_sources.raw` and `llm_cache.verdict` (objects). Query them with `json_extract`
  or `json_each`.
- **Enums** are stored as their string values (`models.py`).
- **Foreign keys** are enforced (`PRAGMA foreign_keys=ON` on every connection). Deleting a job
  cascades to its listings, observations and notifications.

## 3. Tables

### `jobs`: one row per real-world opening

| Column | Meaning |
|---|---|
| `fingerprint` | `dedupe.fingerprint(company_key, title_key, canton or city)`, SHA-1 truncated to 20 hex chars. Unique. |
| `company_id` / `company_name_raw` | The resolved company, and the name exactly as the first source gave it |
| `title` / `title_normalized` / `title_key` | The raw title; a display title with gender markers and workload removed (`clean_title`); and the folded alphanumeric key used for dedupe |
| `description` | Plain text from the detail page or API. `NULL` if never fetched, which is normal for unpromising postings. |
| `location_raw`, `city`, `canton`, `postal_code`, `remote` | From `resolve_location`. `canton` is a two-letter code. |
| `workload_min`, `workload_max` | Pensum in %, e.g. 80/100 |
| `employment_type` | `internship`, `working_student`, `trainee`, `temporary` or `NULL` |
| `salary_min`, `salary_max`, `salary_period` | CHF, `year` or `month`, only when the posting states a figure |
| `languages_required` | JSON array of ISO 639-1 codes (jobs.ch `languageSkills`) |
| `seniority`, `category`, `relevance_score`, `is_relevant`, `is_borderline`, `matched_terms` | Classifier output ([classification.md](classification.md)) |
| `classifier_version` | The `Classifier.version` that produced the fields above |
| `llm_verdict` | JSON `{relevant, category, seniority, confidence, reason, model}` or `NULL` |
| `posted_at` | The publication date according to the source, when available |
| `first_seen_at`, `last_seen_at` | The first and latest run in which any listing was seen |
| `status`, `closed_at`, `reopen_count` | Lifecycle (§4) |
| `first_run_id` | The run that created the job. "New in this run" means `first_run_id = <run>`. |
| `updated_at` | The last write of any kind |

Indexes: `(status, is_relevant)`, `first_seen_at`, `(company_id, title_key)` for
`find_same_posting`, and `(category, seniority)`.

### `job_sources`: one row per listing

| Column | Meaning |
|---|---|
| `source` | The source name: `jobs.ch`, `jobup.ch` or `company:<key>` |
| `source_job_id` | The source's own ID. `UNIQUE(source, source_job_id)`. |
| `url` | The listing URL. Queries prefer `company:*` URLs, i.e. the employer's own page. |
| `first_seen_at`, `last_seen_at` | Per listing |
| `missed_runs` | Consecutive **healthy** runs of this source in which the listing was absent. Reset to 0 whenever it is seen. |
| `raw` | `{"hints": {...}, "data": {...}}`: adapter hints such as `category_hint` and `listing_kind`, plus a compact subset of the source record |

### `job_observations`: which jobs were open on each run

`(run_id, job_id)` is recorded every time a job is processed in a run. It lets you reconstruct
"how many relevant jobs were open on day X" exactly, without depending on `closed_at` estimates.

### `companies` and `company_aliases`

- **Registry companies** come from `companies.yaml` (`in_registry = 1`, `key` = the YAML key).
  They are upserted at the start of every run by `Repository.sync_companies`.
- **Auto companies** (`key = 'auto:<company_key>'`, `sector = 'other'`, `in_registry = 0`) are
  created on the fly for unknown employer names by `Repository.resolve_company`.
- `company_aliases.alias_key` is `normalize.company_key(name)`: folded, with `&` → `und` and legal
  suffixes such as AG, SA, Ltd, Holding and Schweiz removed. Exact aliases are stored here.
  **Prefix aliases** (YAML aliases ending in `*`) live only in memory (`Repository._prefix_aliases`)
  and are tried longest first. If the last word of a prefix is three characters or fewer, it must
  be followed by a space or the end of the name, so `Swiss Re*` doesn't match "Swiss Retail".
- **Merging:** when a registry alias matches the key of an existing auto company, `sync_companies`
  re-points the alias and moves that company's jobs to the registry company. The orphaned
  `auto:` row stays behind, unused.

### `scrape_runs` and `source_runs`: run history and source health

- `scrape_runs.status`: `running` → `ok`, `partial` or `failed`. A row stuck in `running` means
  the process was killed mid-run. `trigger` is free text, e.g. `manual`, `schedule`, `systemd`
  or `discord`.
- `source_runs` has one row per source per run, with `status`, the counters `fetched`, `swiss`,
  `stored`, `new`, `reopened`, `errors` and `requests`, plus `error` and `duration_s`
  ([data-flow.md §3](data-flow.md#3-per-source-runner_run_source)).
  The `closed` column exists, but nothing writes it, so it is always 0. Closing happens per run,
  not per source.

### `notifications`

`(job_id, channel)` means "this job was delivered to this channel". Channels: `markdown`,
`discord-webhook` (configurable), or whatever a bot uses, e.g. `discord:<channel-id>`.
`JobFilter.not_notified_channel` queries against it.

### `llm_cache`

Verdicts keyed by `(fingerprint, model, prompt_version)`. There is no FK to `jobs`, so verdicts
survive job deletion and are reused if the same posting reappears.

## 4. Job lifecycle

```mermaid
stateDiagram-v2
    [*] --> active: insert_job (first_run_id = run)
    active --> active: touch_job (seen again; listing missed_runs = 0)
    active --> closed: close_job (every listing missed ≥ N healthy runs,<br/>and not verified still open)
    active --> closed: close_stale (last_seen_at older than 60 days)
    closed --> active: touch_job (reappeared; reopen_count += 1, closed_at = NULL)
```

`closed_at` is set to `last_seen_at` rather than the time the closing ran, so
`days_open = closed_at - first_seen_at` measures how long the posting was actually observed.

## 5. Views

| View | Purpose |
|---|---|
| `v_jobs` | `jobs` plus `company`, `sector`, the most recent listing `url`, and `days_open` (closed or last seen, minus first seen) |
| `v_active_relevant` | `v_jobs` filtered to `status = 'active' AND is_relevant = 1` |
| `v_daily_new_by_category` | New relevant jobs per day × category × seniority |
| `v_monthly_by_company_sector` | New relevant jobs per month × sector × company × category, with the average days open of the closed ones |
| `v_source_health` | Every source run, newest first. Use it to find sources that broke. |

Example analysis queries are in the [README](../README.md#data-model-sqlite). A few more:

```sql
-- Which keyword rules fire most often on relevant jobs?
SELECT t.value AS term, COUNT(*) FROM jobs, json_each(jobs.matched_terms) t
WHERE is_relevant GROUP BY 1 ORDER BY 2 DESC LIMIT 30;

-- Jobs listed on more than one source (dedupe working)
SELECT j.id, j.title, group_concat(s.source) FROM jobs j JOIN job_sources s ON s.job_id = j.id
GROUP BY j.id HAVING COUNT(*) > 1;

-- Sources that were unhealthy in the last 14 days
SELECT * FROM v_source_health
WHERE status != 'ok' AND started_at > datetime('now', '-14 days');
```

## 6. Migrations

`db/migrate.py`:

```python
SCHEMA_VERSION = 1
MIGRATIONS = {1: _v1}  # version -> function(conn)
```

`migrate(conn)` runs on **every** connection (`JobService.repository`). It reads
`PRAGMA user_version`, applies each missing version in its own transaction, and then sets
`user_version`. If the DB is *newer* than the code, it raises `RuntimeError`.

To change the schema:

1. Write `_v2(conn)` with the DDL, e.g. `ALTER TABLE jobs ADD COLUMN ...` or `CREATE INDEX ...`.
   Use `executescript` for several statements. Backfill data in the same function if needed.
2. Register it: `MIGRATIONS = {1: _v1, 2: _v2}` and `SCHEMA_VERSION = 2`.
3. **Never edit a released migration**, `schema.sql` included, because `_v1` executes that file.
   For a brand-new install, version 1 creates the original schema and version 2 alters it, the
   same path an existing DB takes.
4. Update `Repository` (and `JobData`/`JobRecord` if the column is exposed) and this document.
5. Add a test that opens a v1 DB and checks that it migrates.

## 7. Backups and inspection

- WAL mode allows a consistent copy while the DB is open:
  `sqlite3 data/jobs.db ".backup data/jobs-$(date +%F).db"`.
- To open it read-only: `sqlite3 "file:data/jobs.db?mode=ro"`. Datasette and DB Browser for
  SQLite also work.
- Exports for pandas, R or Excel: `actjobs export -f csv|jsonl|parquet [--all]`.
