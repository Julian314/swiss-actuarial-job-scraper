# Module reference

This is a map of every module in `src/actjobs/`: what it is for, its main symbols, what it talks
to, and the non-obvious behavior worth knowing before editing it. For the narrative, see
[architecture.md](architecture.md) and [data-flow.md](data-flow.md).

Symbols are written as `module.Symbol`. Run `uv run python -c "import actjobs.X; help(actjobs.X.Symbol)"`
to see a docstring.

---

## Top level

### `actjobs.cli`
**Purpose:** the Typer CLI behind `actjobs` (`pyproject.toml` `[project.scripts]`). It's a thin
layer: it parses options, calls `JobService`, renders with Rich and maps errors to exit codes.

| Symbol | Notes |
|---|---|
| `app`, `sources_app`, `db_app` | The root app and the `sources` / `db` sub-apps |
| `run`, `schedule`, `list_jobs` (`list`), `show`, `stats`, `export`, `reclassify` | Top-level commands ([operations.md §1](operations.md#1-cli-command-map)) |
| `sources_list`, `sources_check`, `db_migrate`, `db_runs` | Sub-commands |
| `_service(config, verbose)` | Loads config (exit 2 if missing) and sets up logging |

**Gotchas:**
- `list` builds its filter with `output_filter(...)` and then **mutates** fields according to
  the flags. `--all-levels` clears `seniorities`, and `--closed` sets `status=None`.
- `schedule` imports APScheduler lazily, so other commands don't pay for it.
- `run --quiet` removes the console notifier only. Markdown and Discord still run.

### `actjobs.service`
**Purpose:** the **public, stable Python API**. Both the CLI and a future Discord bot use it. It
owns the plumbing: config, connection, migration, lock, HTTP client and notifiers.

| Symbol | Notes |
|---|---|
| `JobService(config_path=None, *, cfg=None)` | Loads `AppConfig` and builds the `Classifier` once |
| `JobService.run_scrape(...)` | Runs one full scrape under the lock. Returns `(RunResult, Digest)`. The keyword-only test hooks are `transport`, `sleep`, `adjudicator` and `notifiers`. |
| `JobService.query_jobs(f)` / `new_since(ts)` / `unnotified(channel)` / `mark_notified(ids, channel)` | Bot-facing queries. They default to the `[output]` filter. |
| `JobService.stats()` / `last_run()` / `needs_catch_up(h=20)` | Reporting and scheduling helpers |
| `JobService.reclassify(use_llm=True)` | Re-scores every stored job |
| `JobService.check_sources(only, sample)` | Live smoke test; stores nothing |
| `JobService.repository(dry_run=False)` | Context manager: connect, migrate, yield a `Repository`, close |
| `output_filter(out, **overrides)` | Converts `[output]` settings into a `JobFilter` |
| `RunInProgressError` | Raised when the lock is held |
| `SourceCheck` | The result row of `check_sources` |
| `run_scrape(**kw)`, `query_jobs(f)` | Module-level shortcuts that construct a default `JobService` |

**Gotchas:** every query method opens and closes its own connection, and runs `migrate` each time,
which is a no-op once the DB is current. `_lock` uses `fcntl`, so this module is POSIX-only.

### `actjobs.config`
**Purpose:** load and validate `settings.toml`, `companies.yaml` and `keywords.yaml`.

| Symbol | Notes |
|---|---|
| `load_config(path=None) -> AppConfig` | Resolves the path (`--config` → `$ACTJOBS_CONFIG` → `./config/settings.toml`) and hashes `keywords.yaml` |
| `AppConfig` | `root`, `settings`, `companies`, `keywords` (a raw dict), `keywords_hash`. `path(p)` resolves relative paths against the project root. |
| `Settings` and its sections | `GeneralSettings`, `ScheduleSettings`, `HttpSettings`, `LifecycleSettings`, `OutputSettings`, `DiscordSettings`, `LLMSettings`, `JobCloudSiteSettings`/`JobCloudSearch` |
| `Company`, `CareerSite` | Registry entries. `CareerSite` allows extra adapter-specific keys. |

Reference: [configuration.md](configuration.md).

### `actjobs.models`
**Purpose:** the shared vocabulary. Every other module imports it, and it imports nothing from the project.

| Symbol | Notes |
|---|---|
| `Seniority`, `ENTRY_LEVEL` | The order matters for display. `ENTRY_LEVEL` = intern … junior. |
| `Category` | The eight job families |
| `Sector`, `INSURANCE_SECTORS` | Employer sectors (`INSURANCE_SECTORS` is currently unused) |
| `SourceStatus` (+ `allows_closing`) | Per-source run health |
| `RawLocation`, `RawJob` | A source's view of a posting |
| `ResolvedLocation`, `Classification` | Pipeline outputs |
| `JobRecord` | The public, read-only view of a stored job, returned by every query |

### `actjobs.http`
**Purpose:** the polite HTTP client used by every source. See [sources.md §4](sources.md#4-httpclient-httppy).

| Symbol | Notes |
|---|---|
| `HttpClient(settings, *, transport, sleep, clock)` | A context manager. `request`, `get`, `get_ok`, `post_json`, `allowed`, and `request_count` |
| `FetchError`, `BlockedError(FetchError)` | Permanent failure, and access refused |

**Gotchas:** `get` does **not** raise on 404, which `is_still_open` relies on. `max_retries` counts
total attempts.

### `actjobs.report`
**Purpose:** the `Digest` dataclass, console and Markdown rendering, and the data export.

| Symbol | Notes |
|---|---|
| `Digest` | `generated_at`, `run`, `jobs` (new and filtered), `hidden_new`, `stats`, `warnings` |
| `render_markdown(d, tz)`, `render_console(d, console)` | Group jobs by `CATEGORY_LABELS` order |
| `export_jobs(jobs, path, fmt)` | `csv`, `jsonl`, or `parquet` (needs the `analysis` extra) |
| `CATEGORY_LABELS`, `SENIORITY_LABELS`, `place(j)`, `workload(j)` | Display helpers, also used by the CLI and Discord |

### `actjobs.notify`
**Purpose:** delivering the digest.

| Symbol | Notes |
|---|---|
| `Notifier` (Protocol) | A `channel: str` attribute and `send(digest) -> list[int]`, the IDs actually delivered |
| `ConsoleNotifier` | Returns `[]`. Printing doesn't count as notified. |
| `MarkdownFileNotifier` | `reports/YYYY-MM-DD.md`, or `-run<id>.md` if that file already exists |
| `DiscordWebhookNotifier` | Splits messages at about 1,900 characters (Discord's limit is 2,000) and disables mentions. Sends nothing if there are no jobs and no warnings. |
| `discord_webhook_url(configured)` | The env var wins over the config value |

### `actjobs.logging_setup`
`setup_logging(log_dir, verbose)` configures the root logger once per process, guarded by a flag
on the root logger. The console gets WARNING (DEBUG with `-v`), and the file gets INFO.

---

## `actjobs.pipeline`

### `pipeline.runner`
**Purpose:** orchestrating one run. This is the most important module in the codebase. See
[data-flow.md](data-flow.md).

| Symbol | Notes |
|---|---|
| `Runner(cfg, repo, http, classifier, adjudicator=None)` | Has one `run()` per instance (it collects `_new_ids`) |
| `Runner.run(sources, *, trigger, dry_run, all_source_names)` | Syncs companies, runs each source, then the lifecycle, then the status. Returns `RunResult`. |
| `Runner._run_source` | Isolates one source and assigns `SourceStatus`, including the health check |
| `Runner._process` | Handles one posting. Returns `foreign`, `skipped`, `seen`, `reopened` or `new`. |
| `Runner.classify(fp, title, desc, sector, hint, company)` | Rules, plus the LLM for borderline cases (cached). Also used by `JobService.reclassify`. |
| `Runner._lifecycle` | Increments misses, closes candidates (after verification), closes stale jobs |
| `SourceResult`, `RunResult` | Outcome records. `SourceResult.seen_ids` feeds `increment_missed`. |
| `STALE_AFTER_DAYS = 60` | The safety-net closing threshold |

### `pipeline.normalize`
**Purpose:** pure text helpers. Every function is total: `None` or empty input gives an empty result.

| Function | Example |
|---|---|
| `fold(text)` | `"Zürich – Rückversicherung"` → `"zurich - ruckversicherung"` |
| `clean_title(title)` | `"Aktuar/in (m/w/d) 80-100%"` → `"Aktuar"` |
| `title_key(title)` | Folded, alphanumeric-only `clean_title`, used for the fingerprint |
| `parse_workload(text)` | `"Pensum 80–100 %"` → `(80, 100)`. A single value 10–100 → `(v, v)`. |
| `parse_salary(text)` | `"CHF 95'000 - 110'000"` → `(95000, 110000, "year")`. Monthly amounts are detected from context words. Hourly rates are ignored. |
| `html_to_text(markup)` | Keeps paragraph and list breaks (list items become `• `) and drops scripts and styles |
| `parse_iso_datetime`, `parse_human_date`, `parse_relative_posted` | ISO; "3. Okt. 2026" / "26 Sept 2026" / "26.09.2026"; "Posted 3 Days Ago". All return UTC. |
| `company_key(name)` | `"Swiss Life AG"` → `"swiss life"`. Strips legal suffixes repeatedly; `&` → `und`. |

### `pipeline.location`
**Purpose:** decide whether a posting is Swiss, and find its canton and city. See [location.md](location.md).

| Symbol | Notes |
|---|---|
| `resolve_location(job, *, default_country, include_liechtenstein)` | The main entry point |
| `resolve_segment(text)` | Resolves one free-text location |
| `clean_city(city)` | Strips noise and maps to the official name |
| `gazetteer()` / `Gazetteer` | A lazily loaded, cached index of `ch_localities.csv` |
| `CANTONS`, `EXONYMS`, `BORDER_TOWNS`, `FOREIGN_COUNTRIES`, `LIECHTENSTEIN_TOWNS`, `SWISS_WORDS`, `REMOTE_WORDS` | Tunable word lists |

### `pipeline.dedupe`
`fingerprint(company_key, title_key, canton, city) -> str`: SHA-1 of
`company|title|canton-or-folded-city`, truncated to 20 hex characters. See
[architecture.md D5](architecture.md#d5--a-fingerprint-makes-one-row-per-real-world-job).

### `pipeline.classify`
**Purpose:** the rules engine. See [classification.md](classification.md).

| Symbol | Notes |
|---|---|
| `Classifier(keywords, version_hash)` | Compiles every regex once. `version`, `relevant_threshold`, `borderline_low`. |
| `Classifier.classify(ClassifierInput) -> Classification` | The full scoring |
| `Classifier.classify_title(title) -> float` | The title-only score, passed to sources as `SourceContext.title_score` |
| `Classifier.seniority(...)`, `Classifier.employment_type(...)` | They expect **folded** text |
| `ClassifierInput` | `title`, `description`, `sector`, `category_hint` |

### `pipeline.llm`
**Purpose:** an optional local-LLM second opinion on borderline jobs.

| Symbol | Notes |
|---|---|
| `LLMAdjudicator` (Protocol) | `model_id` and `adjudicate(title, company, description) -> LLMVerdict \| None` |
| `NullAdjudicator` | Used when the LLM is disabled; always returns `None` |
| `LocalLLMAdjudicator(settings, transport=None)` | Ollama or OpenAI-compatible. JSON-schema constrained, temperature 0. Disables itself after the first error. |
| `build_adjudicator(settings)` | The factory |
| `LLMVerdict`, `VERDICT_SCHEMA`, `SYSTEM_PROMPT`, `PROMPT_VERSION` | Bump `PROMPT_VERSION` whenever the prompt or schema changes |
| `_parse_verdict(content)` | Tolerates code fences and surrounding text, and clamps unknown enum values |

---

## `actjobs.sources`

See [sources.md](sources.md) for the contract and per-adapter behavior.

| Module | Symbols | Source name |
|---|---|---|
| `sources/__init__.py` | `build_sources(cfg, only)`, `_COMPANY_ADAPTERS` | |
| `sources/base.py` | `Source`, `SourceContext`, `extract_assigned_json`, `find_json_ld`, `json_ld_description` | |
| `sources/jobcloud.py` | `JobCloudSource` | `jobs.ch`, `jobup.ch` |
| `sources/successfactors.py` | `SuccessFactorsSource` (`parse_listing` is public for tests) | `company:<key>` |
| `sources/workday.py` | `WorkdaySource`, `_find_facet`, `SWITZERLAND` | `company:<key>` |
| `sources/public_apis.py` | `SmartRecruitersSource`, `GreenhouseSource`, `LeverSource` | `company:<key>` |
| `sources/generic_html.py` | `GenericHtmlSource` (`parse` is public for tests) | `company:<key>` |

---

## `actjobs.db`

### `db.migrate`
| Symbol | Notes |
|---|---|
| `connect(path, *, readonly=False)` | `sqlite3.Row` rows, `foreign_keys=ON`, `busy_timeout=30000`. WAL when writable. Read-only uses a `mode=ro` URI. |
| `migrate(conn) -> int` | Applies the pending entries of `MIGRATIONS`. Raises if the DB is newer than the code. |
| `SCHEMA_VERSION`, `MIGRATIONS` | See [data-model.md §6](data-model.md#6-migrations) |

### `db.repository`
**Purpose:** **all SQL**. Methods are grouped by section in the source file.

| Section | Methods |
|---|---|
| Companies | `sync_companies`, `resolve_company` (+ `_load_aliases`, `_company_by_id`) |
| Runs | `start_run`, `finish_run`, `start_source_run`, `finish_source_run`, `recent_fetch_counts`, `last_successful_run`, `latest_run`, `source_runs_for` |
| Jobs | `find_by_source`, `find_by_fingerprint`, `find_same_posting`, `insert_job`, `touch_job`, `update_job`, `fill_missing`, `link_source`, `observe` |
| Lifecycle | `increment_missed`, `close_candidates`, `job_listings`, `reset_missed`, `close_job`, `close_stale` |
| Queries | `query_jobs(JobFilter)`, `get_job`, `iter_jobs_for_reclassify`, `mark_notified` |
| LLM cache | `llm_cache_get`, `llm_cache_put` |
| Stats | `stats(months=12)` |

Data classes: `CompanyRef`, `JobRow`, `JobData`, `JobFilter`. Helper: `utcnow()`.

**Gotchas:**
- Each write method commits its own transaction (`with self.conn:`). A run is **not** one big
  transaction. That's deliberate: a crash keeps the progress made so far.
- `update_job` and `finish_source_run` build column lists from `**fields`. Only pass trusted,
  internal keys.
- `query_jobs` applies the `languages` filter **in Python**, after the SQL. `limit` is applied
  before it, so a language-filtered query can return fewer than `limit` rows.
- `increment_missed` uses a temporary table `_seen` to avoid huge `NOT IN (...)` parameter lists.
- `JobFilter.extra_ids` is declared but not used by `query_jobs`.

### `db/schema.sql`
Schema version 1: tables, indexes and analysis views. See [data-model.md](data-model.md).

---

## Other files

| Path | Purpose |
|---|---|
| `src/actjobs/data/ch_localities.csv` | The gazetteer: swisstopo localities plus Liechtenstein |
| `config/*.toml`, `config/*.yaml` | Configuration ([configuration.md](configuration.md)) |
| `deploy/systemd/actjobs.service`, `.timer` | User service (`oneshot`, `Nice=10`, 2 h timeout) plus a daily timer at 07:00 Europe/Zurich (`Persistent=true`, ±10 min random delay) |
| `Dockerfile` | `python:3.13-slim`. uv installs from `uv.lock`. Runs as a non-root user with UID 1000. `ENTRYPOINT actjobs`, `CMD schedule`. Volumes for data, reports and logs. |
| `.env.example` | A template for `ACTJOBS_CONFIG` and `ACTJOBS_DISCORD_WEBHOOK` |
| `mise.toml` | Pins `uv` for mise users |
