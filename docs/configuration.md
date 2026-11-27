# Configuration reference

Code: `src/actjobs/config.py`, which defines Pydantic models for every section.

## 1. Files and how they are found

```text
<project root>/
└── config/
    ├── settings.toml    general settings, job-board searches, output filters, LLM   (required)
    ├── companies.yaml   company registry and employer career sites                (optional)
    └── keywords.yaml    classification rules                                      (required)
```

`load_config(path)` resolves the settings file in this order:

1. The `--config/-c PATH` CLI option, or `JobService(config_path)`.
2. The `ACTJOBS_CONFIG` environment variable.
3. `./config/settings.toml`, relative to the current working directory.

`companies.yaml` and `keywords.yaml` are always read from the **same directory** as
`settings.toml`. The **project root** is the parent of that directory. Every relative path in
the settings (`db_path`, `log_dir`, `report_dir`, and `exports/` for `actjobs export`) is resolved
against the project root, *not* the working directory (`AppConfig.path`).

**Validation:** every settings section rejects unknown keys (`extra="forbid"`), so a typo such as
`min_delay_second` fails at startup with a clear Pydantic error. Duplicate company keys in
`companies.yaml` raise `ValueError`.

## 2. Environment variables

| Variable | Effect |
|---|---|
| `ACTJOBS_CONFIG` | Path to `settings.toml` |
| `ACTJOBS_DISCORD_WEBHOOK` | Discord webhook URL. **Takes precedence** over `[discord] webhook_url`. |
| `TZ` | Set to `Europe/Zurich` in the Docker image. Doesn't affect logic, which uses `[general] timezone`. |

`.env.example` is a template for systemd's `EnvironmentFile=` or `docker run --env-file`. The
application never reads `.env` itself.

## 3. `settings.toml`

In the tables below, "Default" means the code default used when the key is absent. Where the
shipped `config/settings.toml` sets a different value, it is noted.

### `[general]`: `GeneralSettings`

| Key | Type | Default | Effect |
|---|---|---|---|
| `db_path` | path | `data/jobs.db` | SQLite database. The lock file is the same path with a `.lock` suffix. |
| `log_dir` | path | `logs` | `actjobs.log`, rotated at midnight and kept for 30 days |
| `report_dir` | path | `reports` | Markdown digests `YYYY-MM-DD.md`. A second run on the same day writes `YYYY-MM-DD-run<id>.md`. |
| `timezone` | str | `Europe/Zurich` | Scheduling and digest dates |
| `include_liechtenstein` | bool | `false` | Keep postings in Vaduz, Schaan, etc. ([location.md §5](location.md#5-liechtenstein)) |

### `[schedule]`: `ScheduleSettings`

| Key | Type | Default | Effect |
|---|---|---|---|
| `time` | `"HH:MM"` | `07:00` | Daily run time for `actjobs schedule`. The systemd timer has its own copy in `deploy/systemd/actjobs.timer`. |
| `run_on_start_if_missed` | bool | `true` | When `actjobs schedule` starts, run immediately if the last `ok`/`partial` run is more than 20 h old |

### `[http]`: `HttpSettings`

| Key | Type | Default | Effect |
|---|---|---|---|
| `user_agent` | str | a browser-like string ending in `actjobs/0.1` (the shipped file sets `actjobs/0.1 (personal job-search crawler; low volume)`) | Sent with every request, and matched against robots.txt rules |
| `min_delay_seconds` | float | `2.5` | Minimum gap between requests to the same host |
| `domain_delays` | table domain → float | `{"myworkdayjobs.com" = 5.0}` | Hosts equal to or under one of these domains share **one** rate-limit bucket with the given delay, instead of one bucket per host. Set it as a `[http.domain_delays]` sub-table. Needed for platforms that rate-limit per client IP across all of their customers' subdomains, like Workday. |
| `timeout_seconds` | float | `30` | Per-request timeout |
| `max_retries` | int | `4` | **Total attempts**, including the first, for 408/425/429/5xx and transport errors |
| `respect_robots` | bool | `true` | Check robots.txt. Only turn this off in tests. |

Retry waits are not configurable: `Retry-After` is honoured (max 300 s); an HTTP 429 without it
waits 30, 60, 120 s…; other retryable errors use short exponential backoff (2, 4, 8 s…, max 60 s).
After any 429, the bucket's delay doubles for the rest of the run (max 60 s). See
[sources.md §4](sources.md#4-httpclient-httppy).

### `[lifecycle]`: `LifecycleSettings`

| Key | Type | Default | Effect |
|---|---|---|---|
| `close_after_missed_runs` | int | `3` | Number of consecutive *healthy* runs a listing must be missing before its job may close |
| `verify_before_close` | bool | `true` | Re-check relevant jobs with `Source.is_still_open` before closing them |
| `health_window_runs` | int | `7` | How many past `ok` runs form the "recent average" for the health check |
| `health_min_ratio` | float | `0.3` | A source fetching less than this fraction of its recent average is `unhealthy`. The check only applies once the average is ≥ 5. |

Fixed values that are not configurable: `STALE_AFTER_DAYS = 60` in `pipeline/runner.py`, and the
20 h catch-up window in `JobService.needs_catch_up`.

### `[output]`: `OutputSettings`

These keys control **what appears in the digest** and the default `actjobs list` and
`JobService.query_jobs` / `unnotified` filters. All relevant jobs are stored either way.

| Key | Type | Default | Effect |
|---|---|---|---|
| `seniorities` | list of `Seniority` | all five entry levels plus `unspecified` | Seniorities to show |
| `categories` | list of `Category` | `[]` (all) | Categories to show |
| `cantons` | list of str | `[]` (all) | Two-letter canton codes, e.g. `["ZH", "BS"]` |
| `languages` | list of str | `[]` (no filter) | Languages you speak. A job requiring any other language is hidden. |
| `min_workload` | int | `0` | Hide jobs whose **maximum** workload is below this. Jobs with an unknown workload are kept. |
| `include_borderline` | bool | `false` | Also show borderline jobs |
| `console` | bool | `true` | Print the digest to the terminal |
| `markdown` | bool | `true` | Write `reports/YYYY-MM-DD.md` |

### `[discord]`: `DiscordSettings`

| Key | Type | Default | Effect |
|---|---|---|---|
| `webhook_url` | str | `""` (off) | Channel webhook. `ACTJOBS_DISCORD_WEBHOOK` overrides it. |
| `channel_key` | str | `discord-webhook` | The `notifications.channel` value used for "already posted" bookkeeping |

### `[llm]`: `LLMSettings`

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `false` | Turn on borderline adjudication ([classification.md §6](classification.md#6-optional-local-llm-adjudication)) |
| `backend` | `ollama` \| `openai_compatible` | `ollama` | `ollama` → `POST /api/chat`. `openai_compatible` → `POST /v1/chat/completions` (llama.cpp `llama-server`, LM Studio, vLLM). |
| `base_url` | str | `http://localhost:11434` | Local server address. Keep it local, per the project policy. |
| `model` | str | `qwen2.5:7b-instruct` | Model name as the server knows it. It is part of the cache key. |
| `api_key` | str | `""` | Sent as `Bearer` if set. Some local servers want a dummy value. |
| `timeout_seconds` | float | `90` | Per-call timeout |
| `max_jobs_per_run` | int | `50` | Cap on LLM calls per run |

### `[jobcloud."<name>"]`: job boards (`JobCloudSiteSettings`)

There is one table per JobCloud site. The table key becomes the source name.

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `true` | |
| `base_url` | str | required | e.g. `https://www.jobs.ch` |
| `detail_path` | str | required | Detail URL template with `{id}`, e.g. `/de/stellenangebote/detail/{id}/` |
| `max_pages` | int | `10` (the shipped file sets `5`) | Default page limit per search |
| `searches` | list | required | See below |

Each `[[jobcloud."<name>".searches]]` (`JobCloudSearch`):

| Key | Type | Default | Effect |
|---|---|---|---|
| `path` | str | required | Listing path, e.g. a category page `/de/stellenangebote/banking-versicherungswesen/aktuariat-mathematik/` or the search root `/de/stellenangebote/` |
| `term` | str | none | Search term (`?term=`) |
| `kind` | `keyword` \| `category` | `keyword` | `category`: every posting is kept, which helps industry-wide trend analysis. `keyword`: paging stops at the first page with no promising title. |
| `category_hint` | `Category` | none | Adds `category_hint_bonus` to every posting from this listing and serves as the fallback category |
| `max_pages` | int | the site's `max_pages` | Per-search override |

**Order matters.** Searches run in file order. A posting's hints come from the first search that
found it, so put category listings before keyword searches.

## 4. `companies.yaml`

```yaml
companies:
  - key: swiss-re                 # unique, stable; used as the source name "company:swiss-re"
    name: Swiss Re                # display name
    sector: reinsurance           # Sector enum (default: other)
    aliases: ["Swiss Re*", "Swiss Reinsurance*", "Schweizerische Rückversicherung*"]
    website: https://www.swissre.com   # optional, informational
    careers:                      # optional: also scrape the employer's own site
      type: successfactors        # successfactors | workday | smartrecruiters | greenhouse | lever | html
      enabled: true               # default true
      base_url: https://careers.swissre.com
      params: {optionsFacetsDD_country: CH}
      swiss_only: true
```

- **`sector`** is one of `insurance`, `reinsurance`, `health_insurance`, `pension_fund`, `bank`,
  `consulting`, `regulator` or `other`. It feeds the classifier's sector bonus and the trend views.
- **`aliases`** are matched against the **normalized** company name, with case, accents and legal
  suffixes ignored (`normalize.company_key`). A trailing `*` makes the alias a **prefix**:
  `Swiss Life*` also matches "Swiss Life Asset Managers". A short last word (3 characters or fewer)
  in a prefix alias must be followed by a word boundary. The `name` itself always counts as an
  exact alias.
- **Being in the registry matters even without `careers`.** Postings from registry companies are
  always stored, even when their score is 0 (`Runner._process` keep rule), and they get the correct
  sector. Most insurers are covered only through jobs.ch and jobup.ch this way.
- **`careers`** fields depend on the adapter, and unknown fields are passed through
  (`extra="allow"`). The per-type reference is in [sources.md §3](sources.md#3-the-adapters).

After editing, run `uv run actjobs db migrate`, which syncs the registry and merges matching auto
companies, then `uv run actjobs sources check -s company:<key>`. Every run also syncs the registry automatically at startup.

## 5. `keywords.yaml`

The schema and tuning guide are in [classification.md §4](classification.md#4-keywordsyaml-schema).
Any edit changes `Classifier.version`. Run `actjobs reclassify` afterwards.
