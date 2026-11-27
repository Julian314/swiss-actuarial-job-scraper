# Architecture

This guide explains how `actjobs` is put together and why. It's meant to be read before
you change anything structural. For a step-by-step trace of a single scrape, see
[data-flow.md](data-flow.md).

## 1. What the system does

Once a day, `actjobs` does five things:

1. Fetches job postings from Swiss job boards (jobs.ch, jobup.ch) and employer career sites.
2. Keeps only postings located in **Switzerland**.
3. **Deduplicates** them, because one real-world job often appears on several sites.
4. **Classifies** each job by relevance, category and seniority for an actuarial
   student or graduate.
5. **Stores** everything in SQLite for trend analysis, and sends a **digest** of the new, matching
   jobs to the console, a Markdown file and optionally Discord.

It is a batch pipeline with a small query API on top. There is no web server and no message
queue, and nothing runs concurrently: a run processes sources one after another, and a file
lock prevents two runs from overlapping.

## 2. Layers

```mermaid
flowchart TD
    subgraph Entry["Entry points"]
        CLI["cli.py<br/>(Typer commands)"]
        BOT["Future Discord bot<br/>(imports the service)"]
        SCHED["systemd timer / Docker /<br/>actjobs schedule"]
    end

    SVC["service.py · JobService<br/>public API: run_scrape, query_jobs, unnotified, stats, reclassify, check_sources"]

    subgraph Pipeline["pipeline/"]
        RUN["runner.py · Runner<br/>orchestrates one run"]
        NORM["normalize.py<br/>text helpers"]
        LOC["location.py<br/>Swiss? canton?"]
        DED["dedupe.py<br/>fingerprint"]
        CLS["classify.py<br/>rules engine"]
        LLM["llm.py<br/>optional local LLM"]
    end

    subgraph Sources["sources/"]
        REG["__init__.py · build_sources"]
        BASE["base.py · Source, SourceContext"]
        ADP["jobcloud · successfactors · workday<br/>public_apis · generic_html"]
    end

    HTTP["http.py · HttpClient<br/>robots.txt, throttle, retries"]
    REPO["db/repository.py · Repository<br/>all SQL"]
    DB[("SQLite<br/>data/jobs.db")]
    OUT["report.py + notify.py<br/>Digest, notifiers, export"]
    CFG["config.py<br/>settings.toml · companies.yaml · keywords.yaml"]

    SCHED --> CLI
    CLI --> SVC
    BOT --> SVC
    SVC --> RUN
    SVC --> OUT
    SVC --> REPO
    RUN --> REG --> ADP
    ADP --> BASE
    ADP --> HTTP
    RUN --> LOC & DED & CLS & LLM & NORM
    RUN --> REPO
    REPO --> DB
    CFG -.-> SVC
```

| Layer | Modules | Responsibility |
|---|---|---|
| **Entry** | `cli.py` | Parse arguments, print tables, map errors to exit codes. Holds no business logic. |
| **Service (public API)** | `service.py` | Wire up config, DB connection, HTTP client, classifier and notifiers. Hold the run lock. This is the one entry point the CLI and the bot share. |
| **Orchestration** | `pipeline/runner.py` | Run every source, process each posting, record source health, close vanished jobs. |
| **Domain logic** (pure) | `pipeline/normalize.py`, `location.py`, `dedupe.py`, `classify.py` | Deterministic functions of their input. They never touch the network or the DB, so they are the easiest parts to unit-test. |
| **Optional AI** | `pipeline/llm.py` | Second opinion on *borderline* jobs from a **local** model. Disabled by default. |
| **Acquisition** | `sources/*`, `http.py` | Turn a website into `RawJob` objects, politely. |
| **Persistence** | `db/repository.py`, `db/migrate.py`, `db/schema.sql` | Schema, migrations and every SQL statement. |
| **Presentation** | `report.py`, `notify.py` | Render and deliver the digest; export CSV/JSONL/Parquet. |
| **Shared types** | `models.py`, `config.py` | Enums, dataclasses and Pydantic config models used everywhere. |

### Dependency rules

These are conventions. Nothing enforces them, so keep to them by hand.

1. **All SQL lives in `db/repository.py`.** The pipeline and service only call `Repository`
   methods. The one exception is `JobService.repository()`, which creates the connection.
2. **All outbound scraping HTTP goes through `HttpClient`.** That is where robots.txt, rate limiting
   and retries happen. The exceptions are deliberate: `LocalLLMAdjudicator` talks to a local
   server and `DiscordWebhookNotifier` posts to Discord, and both use plain `httpx`.
3. **Sources know nothing about the database or the classifier.** They receive a `SourceContext`,
   which exposes only the HTTP client, a title-score callback and an error collector.
4. **Domain modules are pure.** `normalize`, `location`, `dedupe` and `classify` import only
   `models` and each other.
5. **`service.JobService` is the stable public API.** The CLI and any future bot depend on it, not
   on `Runner` or `Repository` directly. The types it accepts and returns (`JobFilter`,
   `JobRecord`, `RunResult` and `Digest`) are defined in other modules, but they are part of the same contract.

## 3. Core data types

The pipeline converts data in stages. Each stage has its own type, defined in `models.py`
unless noted otherwise:

```mermaid
flowchart LR
    A["RawJob<br/>(one listing as a source sees it)"] -->|resolve_location| B["ResolvedLocation"]
    A -->|Classifier.classify| C["Classification"]
    A & B & C -->|Runner._job_data| D["JobData<br/>(db/repository.py)"]
    D -->|Repository.insert_job| E[("jobs row")]
    E -->|Repository.query_jobs| F["JobRecord<br/>(what the API returns)"]
    F --> G["Digest<br/>(report.py)"]
```

| Type | Where | Mutable? | Purpose |
|---|---|---|---|
| `RawJob`, `RawLocation` | `models.py` | yes | A posting as it comes from a source. `fetch_detail` fills in `description` later. |
| `ResolvedLocation` | `models.py` | yes | Output of location resolution: `is_swiss` can be `True`, `False` or `None`, plus canton and city. |
| `Classification` | `models.py` | yes | Score, `is_relevant`, `is_borderline`, category, seniority, matched terms and the LLM verdict. |
| `JobData` | `db/repository.py` | yes | The full column set for inserting or updating a `jobs` row. |
| `JobRow` | `db/repository.py` | yes | The few stored columns the pipeline needs for dedupe decisions. |
| `CompanyRef` | `db/repository.py` | yes | A resolved company: id, key, sector, and whether it is in the registry. |
| `JobRecord` | `models.py` | yes | The public, display-ready view of a job, returned by every query. |
| `JobFilter` | `db/repository.py` | yes | Query criteria for `Repository.query_jobs`. |
| `SourceResult`, `RunResult` | `pipeline/runner.py` | yes | Per-source and per-run outcome. |
| `Digest` | `report.py` | yes | What the notifiers receive. |

Enums (`StrEnum`, so they compare equal to their string values): `Seniority`, `Category`,
`Sector` and `SourceStatus`. The DB stores the string values.

## 4. Key design decisions

Each entry gives the decision, why it was made, and what it costs.

### D1 — SQLite in WAL mode as the only datastore
- **Why:** it's a single-user tool, the data is small (tens of thousands of rows at most), and
  you can query it with any SQL tool or pandas. WAL mode lets a bot read while a scrape writes
  (`db/migrate.py` `connect`).
- **Cost:** only one writer at a time, so the run lock is required (D7). You can't scale
  horizontally, and that isn't needed.

### D2 — Read public HTML, not private APIs
- **Why:** robots.txt on jobs.ch and jobup.ch disallows `/api/`. The server-rendered search pages
  embed the same result list as JSON (`window.__INIT__ = {...}`), which `extract_assigned_json`
  parses. Detail pages carry a schema.org `JobPosting` in JSON-LD.
- **Cost:** layout changes break adapters. That is expected and handled by source health (D6).

### D3 — Politeness is built in, not optional
- `HttpClient` checks robots.txt and handles its fetch failures as RFC 9309 specifies: 4xx means
  "allow all", 5xx or a network error means "disallow all". It spaces requests to each host at
  least `min_delay_seconds` apart (hosts of a platform listed in `domain_delays`, like Workday,
  share one spacing), retries transient failures with exponential backoff and `Retry-After`,
  waits longer and slows down after an HTTP 429, and turns 401/403 and bot-challenge pages into `BlockedError` instead of retrying.
- A posting's detail page is fetched only when its title already looks promising
  (`Runner._process`), and fuzzy keyword searches stop paging at the first page with nothing
  promising (`JobCloudSource.fetch`). A normal daily run makes a few dozen requests.
- LinkedIn and Indeed are deliberately excluded because their terms forbid scraping.

### D4 — Rules first, local LLM only for borderline cases
- **Why:** regex rules in `config/keywords.yaml` are transparent, fast, free and reproducible.
  `matched_terms` explains every decision, and `reclassify` replays new rules over the whole DB
  offline.
- The LLM is consulted only for scores in the borderline band. It must be **local** (Ollama or
  an OpenAI-compatible server), and its verdicts are cached per (fingerprint, model,
  prompt version). If it fails, the rest of the run uses rules only.
- **Cost:** the rules need occasional tuning when new job-title patterns appear. See
  [classification.md](classification.md).

### D5 — A fingerprint makes one row per real-world job
- `fingerprint(company_key, title_key, canton | city)` in `pipeline/dedupe.py` merges the same job
  across jobs.ch, jobup.ch and the employer's own site. Each listing is kept in `job_sources`.
- Two extra lookups catch what the fingerprint misses: an exact `(source, source_job_id)` match,
  and `find_same_posting` (same company and title, canton unknown on one side).
- **Cost:** two genuinely separate openings with the same title, employer and canton collapse
  into one row. That is accepted, because it also merges reposts, which is what trend analysis
  wants.

### D6 — Only healthy runs may close jobs
- Each source run gets a `SourceStatus`. Only `ok` permits closing (`SourceStatus.allows_closing`).
  A source that fails, is blocked, or suddenly returns less than 30% of its recent average is
  `unhealthy`, and its absent postings are **not** counted as missed.
- A job is closed only after it has been missing from **every** enabled source that listed it for
  `close_after_missed_runs` healthy runs. Relevant jobs also get a live re-check
  (`Source.is_still_open`) first.
- **Why:** a broken scraper should show up as a warning in the digest. It must never be able to
  mark hundreds of jobs as closed and corrupt the time-on-market statistics.

### D7 — A process-level file lock
- `JobService._lock` takes an exclusive, non-blocking `fcntl.flock` on `data/jobs.lock` for the
  whole run. A second run fails immediately with `RunInProgressError`, and the CLI exits with code 3.
- **Cost:** `fcntl` is POSIX-only, so the scrape path doesn't run on native Windows.
  (WSL or Docker work.)

### D8 — Dry runs work on an in-memory copy
- `JobService.repository(dry_run=True)` uses the SQLite backup API to copy the real DB into
  `:memory:`, so a dry run sees the existing state (dedupe, closing) without writing any of it
  back. Markdown and Discord notifiers are also skipped.

### D9 — Configuration is data, validated at load time
- Three files in `config/`: TOML for settings, and YAML for companies and keywords, because those
  are long lists that people edit by hand. Pydantic models with `extra="forbid"` reject typos in
  `settings.toml`.
- Adding an employer site is a YAML entry. You don't write code unless the site uses a platform
  that no existing adapter supports ([sources.md](sources.md)).

### D10 — Forward-only migrations keyed on `PRAGMA user_version`
- `db/migrate.py` keeps `MIGRATIONS: {version: fn}`. On every connect, all versions above the DB's
  current `user_version` are applied. Code that is older than the DB refuses to run.
  See [data-model.md](data-model.md#6-migrations).

## 5. Cross-cutting concerns

| Concern | Where | Notes |
|---|---|---|
| **Logging** | `logging_setup.py` | Rich console handler (WARNING, or DEBUG with `-v`) plus a daily-rotated `logs/actjobs.log` at INFO, kept for 30 days. `httpx`, `httpcore` and `apscheduler` are quieted to WARNING. |
| **Time** | `db/repository.py` `utcnow()` | Every stored timestamp is an ISO-8601 UTC string with second precision. Local time (Europe/Zurich) is used only for display and scheduling. |
| **Text matching** | `normalize.fold` | Lowercases, strips accents, normalizes dashes and collapses whitespace. All regex rules and lookups run on folded text. |
| **Errors** | `http.FetchError` / `BlockedError`, `SourceContext.error` | Adapters *raise* for fatal problems (the source fails or is blocked) and *record* recoverable ones (the source is degraded). One bad posting never stops a source (`Runner._run_source`). |
| **Testability** | `JobService.run_scrape(transport=, sleep=, adjudicator=)` | httpx transports, the sleep function and the LLM can all be injected, so the whole test suite runs offline with no waiting. |
| **Versioning** | `Classifier.version`, `PROMPT_VERSION`, `SCHEMA_VERSION` | Stored with data so stale results can be detected. |

## 6. Where to start reading the code

1. `models.py` (5 min): the vocabulary.
2. `service.py` `JobService.run_scrape`: how one run is wired together.
3. `pipeline/runner.py` `Runner.run` → `_run_source` → `_process` → `_lifecycle`: the core.
4. `sources/base.py` and then `sources/jobcloud.py`: what an adapter looks like.
5. `pipeline/classify.py` together with `config/keywords.yaml`.
6. `db/schema.sql`, then `db/repository.py` as needed.
