# Data flow: one scrape run, end to end

This guide follows `actjobs run` from the command line to the digest. Every step names the
function that implements it, so you can read along in the code. For the static structure,
see [architecture.md](architecture.md).

## 1. The big picture

```mermaid
sequenceDiagram
    autonumber
    participant CLI as cli.run
    participant SVC as JobService.run_scrape
    participant RUN as Runner
    participant SRC as Source (adapter)
    participant HTTP as HttpClient
    participant REPO as Repository
    participant N as Notifiers

    CLI->>SVC: run_scrape(dry_run, only, trigger, notifiers)
    SVC->>SVC: build_sources(cfg) / build_adjudicator(llm)
    SVC->>SVC: _lock() (flock data/jobs.lock)
    SVC->>REPO: repository(dry_run) → connect + migrate
    SVC->>RUN: Runner(cfg, repo, http, classifier, adjudicator).run(sources)
    RUN->>REPO: sync_companies(registry)
    RUN->>REPO: start_run(trigger, classifier.version)
    loop each source, sequentially
        RUN->>REPO: start_source_run
        RUN->>SRC: fetch(ctx)
        loop each RawJob yielded
            SRC->>HTTP: get / post (throttled, robots-checked)
            RUN->>RUN: _process(raw) → foreign | skipped | seen | reopened | new
            RUN-->>SRC: fetch_detail(raw) only when promising
            RUN->>REPO: insert_job / touch_job / link_source / observe
        end
        RUN->>RUN: health check (unhealthy if far below recent average)
        RUN->>REPO: finish_source_run(status, counters)
    end
    RUN->>RUN: _lifecycle(): count misses, verify, close
    RUN->>REPO: finish_run(status, warnings)
    RUN-->>SVC: RunResult
    SVC->>REPO: _digest(): query new jobs through the output filter
    SVC->>N: send(digest) for each notifier
    N-->>SVC: delivered job ids
    SVC->>REPO: mark_notified(ids, channel) (skipped on dry run)
    SVC-->>CLI: (RunResult, Digest)
    CLI->>CLI: print source table, exit 0/1/3
```

## 2. Setup (`JobService.run_scrape`)

1. `build_sources(cfg)` builds **every enabled** source. When `--source` is given, it builds the
   restricted list too. The full list of names is still passed to the runner as
   `all_source_names`, which matters for closing (§5).
2. `build_adjudicator(cfg.settings.llm)` returns a `NullAdjudicator` unless `[llm] enabled = true`.
3. Three context managers are entered in order: the **lock**, the **repository** (a real DB, or an
   in-memory copy for `--dry-run`), and the **HTTP client**. All three are released even if the
   run crashes.
4. `Runner.run` executes. Afterwards, the adjudicator's HTTP client is closed.

## 3. Per source (`Runner._run_source`)

Each source runs in isolation. A crash in one source never affects the others.

```text
srun = start_source_run()
try:
    for raw in source.fetch(ctx):           # generator: pages are fetched lazily
        fetched += 1; seen_ids.add(raw.source_job_id)
        try:   outcome = _process(raw)      # one bad posting is logged and skipped
        except Exception: ctx.error(...)
    status = DEGRADED if ctx.errors else OK
except BlockedError:  status = BLOCKED
except FetchError:    status = FAILED
except Exception:     status = FAILED       # adapter bug
if status == OK: apply health check (below)
finish_source_run(status, fetched, swiss, stored, new, reopened, errors, requests, error, duration_s)
```

### Source status

| Status | Set when | May close jobs? |
|---|---|---|
| `ok` | Finished without recorded errors and passed the health check | **yes** |
| `degraded` | Finished, but `ctx.error()` was called at least once (a page or detail fetch failed, unexpected JSON) | no |
| `unhealthy` | Would have been `ok`, but it returned 0 postings (and `expect_results` is set), **or** the recent average of `ok` runs is ≥ 5 and this run fetched fewer than `health_min_ratio` (default 0.3) × that average. The average covers the last `health_window_runs` (default 7) runs. | no |
| `blocked` | A `BlockedError` escaped: robots.txt disallow, HTTP 401/403, or a bot challenge | no |
| `failed` | Any other exception escaped `fetch()` | no |

The history used by the health check comes from `Repository.recent_fetch_counts` and only
includes earlier runs with status `ok`.

### Counters per source

| Counter | Meaning |
|---|---|
| `fetched` | Postings yielded by `fetch()` (before any filtering) |
| `swiss` | Postings whose outcome was not `foreign`. This includes `skipped`. |
| `stored` | Outcome `new`, `seen` or `reopened` |
| `new` / `reopened` | As named |
| `errors` | `len(ctx.errors)` |
| `requests` | HTTP requests made by this source, including robots.txt and detail pages |

## 4. Per posting (`Runner._process`)

This is the core decision logic. Read it alongside the code.

```mermaid
flowchart TD
    A[RawJob] --> B{"resolve_location:<br/>is_swiss?"}
    B -- "False or None" --> F1([foreign])
    B -- True --> C["resolve_company(raw.company)<br/>registry alias / prefix alias / new auto: company"]
    C --> D["title_key, fingerprint(company, title, canton|city)"]
    D --> E{"Existing job?<br/>1 find_by_source<br/>2 find_by_fingerprint<br/>3 find_same_posting"}

    E -- yes --> G["touch_job (reopen if closed)<br/>link_source (missed_runs = 0)<br/>observe(run, job)"]
    G --> H{"no description anywhere<br/>and title score ≥ borderline_low<br/>and supports_detail?"}
    H -- yes --> I[fetch_detail]
    H -- no --> J
    I --> J["fill_missing (NULL columns only)"]
    J --> K{"description just arrived<br/>or classifier_version changed?"}
    K -- yes --> L[update classification fields]
    K -- no --> M
    L --> M([seen / reopened])

    E -- no --> N["classify(title, description, sector, hint)"]
    N --> O{"promising?<br/>score ≥ borderline_low<br/>or category_hint set"}
    O -- "yes, no description, supports_detail" --> P[fetch_detail]
    P --> Q{"detail revealed a<br/>non-Swiss location?"}
    Q -- yes --> F2([foreign])
    Q -- no --> R
    O -- otherwise --> R["_job_data: re-classify with description,<br/>parse workload and salary"]
    R --> S{"keep?<br/>promising or score > 0<br/>or registry company<br/>or listing_kind = category"}
    S -- no --> T([skipped: not stored at all])
    S -- yes --> U["insert_job, link_source, observe"]
    U --> V([new])
```

Details worth knowing:

- **Unknown location counts as foreign.** `if not loc.is_swiss` treats `None` like `False`. Swiss-only
  boards avoid this by setting `default_country = "CH"`, so a posting without a readable location
  resolves to Swiss. See [location.md](location.md).
- **Every non-empty company name resolves to a company row.** Unknown names create an
  `auto:<company_key>` company with sector `other`. Later, when the registry learns the alias,
  `sync_companies` merges the auto company's jobs into the registry company.
- **Order of the dedupe lookups.** An exact listing match comes first, because it is cheapest and
  never wrong. Next comes the fingerprint (cross-source). `find_same_posting` is the fallback: same
  company and title key, where the canton matches or is missing on one side. It only returns a
  match when exactly **one** candidate exists, which avoids merging the wrong pair.
- **Existing jobs are never re-fetched without a reason.** A detail page is requested only when the
  job still has no description and its title looks promising. Classification is recomputed only
  when new information arrived or the rules changed.
- **`skipped` postings leave no trace** in `jobs` or `job_sources`. A posting is skipped only when
  everything is unpromising: score ≤ 0, an unknown (auto) employer, and it came from a keyword
  search rather than a category listing.
- **Workload** comes from the source's structured fields first, then the title, then the first
  800 characters of the description. **Salary** is parsed from the description only
  (`normalize.parse_salary`).

### Classification inside `_process`

`Runner.classify` wraps `Classifier.classify`:

1. Run the rules ([classification.md](classification.md)).
2. If the result is **borderline** and an LLM is configured, look up `llm_cache` by
   `(fingerprint, model_id, PROMPT_VERSION)`. On a cache miss, call the model and store the verdict.
3. If the verdict's `confidence` is ≥ 0.5, the LLM's `relevant` overrides the rules. If the LLM
   says relevant and the rules said category `other`, the LLM's category is used. The verdict is
   stored in `jobs.llm_verdict` either way.

## 5. Closing vanished jobs (`Runner._lifecycle`)

Closing runs once, after all sources have finished.

```mermaid
flowchart TD
    A["For each source with status ok:<br/>increment_missed(source, seen_ids)"] --> B
    B["close_candidates(all_source_names, close_after_missed_runs)<br/>active jobs where every listing on an enabled source<br/>has missed_runs ≥ threshold"] --> C{"verify_before_close<br/>and job is relevant?"}
    C -- no --> CLOSE[close_job: status = closed, closed_at = last_seen_at]
    C -- yes --> D{"any listing's source (run this time)<br/>says is_still_open = True?"}
    D -- yes --> KEEP["reset_missed(job): keep open"]
    D -- "no (False or None for all)" --> CLOSE
    CLOSE --> E["close_stale: active jobs with<br/>last_seen_at older than 60 days"]
    KEEP --> E
```

Invariants and subtleties:

- **`missed_runs` is per listing** (`job_sources.missed_runs`). It goes up only after a *healthy*
  run of that listing's source, and `link_source` resets it to 0 whenever the listing is seen.
- **Every enabled source has to agree.** A job listed on both jobs.ch and Swiss Re's site stays open
  while either listing is still fresh. That holds even when you run `--source jobs.ch` alone,
  because candidates are evaluated against `all_source_names`, not just the sources run this time.
- **Listings on sources that are no longer configured are ignored** when choosing candidates. A job
  known only from a removed source is closed by the 60-day stale rule (`STALE_AFTER_DAYS` in
  `runner.py`).
- **Verification only consults sources that ran this time.** `is_still_open` returning `None`
  ("can't tell") doesn't keep a job open; only an explicit `True` does.
- **`closed_at = last_seen_at`**, not "now". The posting disappeared some time after it was last
  seen, so the last sighting is the best estimate of its end date for time-on-market analysis.
- **Reopening.** If a closed job reappears later, `touch_job` sets it back to `active`, clears
  `closed_at` and increments `reopen_count`. It is **not** new: its `first_run_id` doesn't change,
  so it won't reappear in the digest.

## 6. Run status

Computed at the end of `Runner.run`:

| Run status | Condition | CLI exit code |
|---|---|---|
| `ok` | Every source is `ok` | 0 |
| `partial` | At least one source is `ok`, `degraded` or `unhealthy` | 0 |
| `failed` | Every source is `blocked` or `failed`, or no sources are enabled | 1 |

`notes` in `scrape_runs` stores the joined warnings (`"<source>: <status> (<error>)"`). The digest
shows the same text.

## 7. Digest and delivery (`JobService._digest`, `notify.py`)

1. `all_new`: relevant jobs (plus borderline ones if `include_borderline`) whose `first_run_id`
   is this run and that are still active.
2. `jobs`: the same set, passed through the `[output]` filter
   (`service.output_filter`: seniorities, categories, cantons, languages, min workload).
3. `hidden_new = len(all_new) - len(jobs)` is reported as "+N hidden by filters".
4. Each notifier's `send(digest)` returns the job IDs it actually delivered. Those IDs are recorded
   in `notifications` under the notifier's `channel`, which is what later makes
   `JobService.unnotified(channel)` work.

| Notifier | Channel | Enabled by | Counts as "notified"? |
|---|---|---|---|
| `ConsoleNotifier` | `console` | `[output] console` (suppressed by `--quiet`) | no (returns `[]`) |
| `MarkdownFileNotifier` | `markdown` | `[output] markdown`, never on dry runs | yes |
| `DiscordWebhookNotifier` | `[discord] channel_key` | a webhook URL in settings or `ACTJOBS_DISCORD_WEBHOOK`, never on dry runs | yes |

A failing notifier is logged and skipped, and the run still succeeds.

## 8. Other flows

| Flow | Entry point | What it does |
|---|---|---|
| **Reclassify** | `JobService.reclassify` | For every stored job, re-runs `Runner.classify` (rules, plus the LLM if enabled) and updates the classification columns. No network access is needed beyond the optional local LLM. The category hint is recovered from `job_sources.raw` via `json_extract`. |
| **Source check** | `JobService.check_sources` | For each source, calls `fetch()` until `sample` postings have arrived, counts how many are Swiss, and records the first error. Nothing is stored, and no DB or lock is used. |
| **Scheduled run** | `cli.schedule` | An APScheduler `BlockingScheduler` with a daily `CronTrigger` (6 h misfire grace, coalesced). It catches up at startup if the last `ok`/`partial` run is older than 20 hours (`JobService.needs_catch_up`). |
| **Queries** | `JobService.query_jobs`, `new_since`, `unnotified`, `stats` | Read-only. Each call opens its own short-lived connection. |
