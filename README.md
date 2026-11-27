# Swiss Actuarial Job Scraper (`actjobs`)

Every morning, `actjobs` collects job postings **in Switzerland** that fit an actuarial
science student or graduate. That covers actuarial, underwriting, risk management,
quant/ALM, solvency/IFRS 17, pension and insurance-pricing roles across insurers,
reinsurers, health insurers, pension funds, consultancies, banks and regulators. It stores
every posting in SQLite so you can analyse hiring trends later. A small Python API
(`actjobs.service`) is the integration point for a future Discord bot.

```
jobs.ch ┐                                                 ┌─> SQLite (data/jobs.db)
jobup.ch├─> normalize -> Swiss? -> dedupe -> classify ----┼─> daily digest (console, reports/*.md)
Swiss Re, Zurich, AIG, Julius Bär, Marsh McLennan, ...    └─> Discord webhook (optional)
```

Developer documentation (architecture, data flow, module reference, data model,
classification, sources, configuration, operations, testing) lives in [`docs/`](docs/README.md).

## Quick start

```bash
mise use uv            # or install uv any other way
uv sync                # creates .venv with all dependencies
uv run actjobs sources check     # live smoke test, stores nothing
uv run actjobs run               # first scrape (takes a few minutes, it is polite)
uv run actjobs list              # open, relevant, entry-level + unspecified seniority
uv run actjobs list --all-levels --category underwriting --canton ZH
uv run actjobs show 42           # one job incl. description and why it matched
uv run actjobs stats             # trend summary
uv run actjobs export -f csv     # exports/jobs-YYYYMMDD.csv
```

## Daily scheduling

Pick one of these three options.

**1. systemd user timer (Linux desktop/laptop/server).** The timer catches up on a missed
run after the machine was off.

```bash
mkdir -p ~/.config/systemd/user
cp deploy/systemd/actjobs.{service,timer} ~/.config/systemd/user/
# edit WorkingDirectory/ExecStart in actjobs.service if the repo is not in ~/Projects
systemctl --user daemon-reload
systemctl --user enable --now actjobs.timer
systemctl --user list-timers actjobs.timer
loginctl enable-linger "$USER"        # optional: run even when you are not logged in
journalctl --user -u actjobs.service  # logs (also in logs/actjobs.log)
```

**2. Built-in scheduler (Linux/macOS/WSL, or inside the future bot process).**
`actjobs schedule` runs daily at `[schedule].time` in Europe/Zurich time. It also runs
immediately if the last successful run is older than 20 hours.

**3. Docker (always-on server, VPS, Raspberry Pi).**

```bash
docker build -t actjobs .
docker run -d --name actjobs --restart unless-stopped \
  -v "$PWD/config:/app/config" -v "$PWD/data:/app/data" \
  -v "$PWD/reports:/app/reports" -v "$PWD/logs:/app/logs" actjobs
```

## How it works

### Sources

The full list of companies and how each one is scraped is in
[docs/companies.md](docs/companies.md). In short:

| Source | How | Notes |
|---|---|---|
| jobs.ch | Public search and category pages, parsing the embedded `__INIT__` JSON | `robots.txt` forbids `/api/`, so it is not used |
| jobup.ch | Same platform (JobCloud), French-speaking Switzerland | |
| Swiss Re, Zurich, PartnerRe | SAP SuccessFactors Career Site Builder HTML | Filtered to Switzerland |
| AIG, Julius Bär, Marsh McLennan (Mercer, Guy Carpenter, Oliver Wyman) | Workday JSON endpoints | **Disabled:** Workday's Cloudflare refuses Python clients with HTTP 429 (see [docs/companies.md](docs/companies.md#3-companies-with-their-own-career-site-adapter)); covered via jobs.ch/jobup.ch |
| Any employer | `smartrecruiters`, `greenhouse`, `lever` public APIs or a CSS-selector `html` adapter | Configured in `config/companies.yaml` |

LinkedIn and Indeed are deliberately excluded: their terms forbid scraping and they block
bots. Most insurers whose portals are JS-only (AXA, Swiss Life, Helvetia Baloise, Mobiliar,
Allianz, Generali, the health insurers, and others) post on jobs.ch/jobup.ch. They are covered
there and recognized through the company registry.

### Politeness

- The scraper honours `robots.txt` (RFC 9309) and sends an honest user agent.
- Requests to the same host are at least 2.5 s apart. All Workday career sites share one
  5 s spacing, because Workday rate-limits per client IP across employers.
- It retries with exponential backoff and respects `Retry-After`. After an HTTP 429 it waits at
  least 30 s and slows down for the rest of the run.
- It detects 403s and bot challenges and reports them as `blocked` instead of retrying.
- Keyword searches on jobs.ch are fuzzy ("aktuar" also finds "Architekt"), so the scraper stops
  paging once a whole page has nothing promising.
- Detail pages are fetched only for **new, promising** postings. A normal daily run makes a few
  dozen requests.

### Switzerland only

`pipeline/location.py` checks locations in this order:

1. Structured country codes from the source.
2. Postal codes and localities from the official swisstopo directory, about 5,700 entries
   (`src/actjobs/data/ch_localities.csv`).
3. Multilingual exonyms (Genf/Genève/Geneva/Ginevra, Bâle, Zurigo, …) and canton names.

It handles these edge cases:

- **US look-alikes:** "Geneva, IL" and "New Bern, NC" are rejected.
- **Border towns:** Weil am Rhein, Saint-Louis, Konstanz and Annemasse are rejected.
- **Liechtenstein:** Vaduz and Schaan are excluded by default (`include_liechtenstein`).
- **Multi-location postings:** a posting counts as Swiss if any location is Swiss.
- **Remote:** "Remote – Switzerland" counts as Swiss.

On Swiss-only boards, a posting with no readable location is assumed to be Swiss. On global
career sites it is not.

### Relevance, category and seniority

The rules live in `config/keywords.yaml`. They are multilingual regexes (DE/FR/IT/EN) matched
against accent-folded text.

- **Score:** positive rules per category (title weights plus capped description weights), with
  bonuses for insurance-sector employers and for postings from jobs.ch's "Aktuariat /
  Mathematik" category. Negative rules cover sales/advisory, customer service, claims handling,
  IT security, HR, accounting and unrelated professions. Apprenticeships (Lehrstelle/EFZ/CFC) are
  vetoed outright.
- **Outcome:** `relevant` (score ≥ 4), `borderline` (2–4), or not relevant.
- **Category:** actuarial, underwriting, insurance_finance, quant_alm, risk_management, pension,
  data_analytics or other.
- **Seniority:** intern, working_student, trainee, graduate, junior, unspecified, senior or lead.
  It comes from the title first. If the title says nothing, description signals are used
  ("Berufseinsteiger", "mindestens 5 Jahre Erfahrung").
- **Employment type and other fields:** internship, working_student, trainee or temporary. The
  workload ("80–100 %"), CHF salary when given, and required languages are also extracted.

After editing `keywords.yaml`, run `actjobs reclassify` to re-score every stored job. No network
is needed.

**Optional local LLM.** Off by default. Set `[llm] enabled = true` to let a model running on your
machine settle *borderline* jobs only. It works with Ollama, or `openai_compatible` for
llama.cpp, LM Studio or vLLM. Verdicts are cached per job and model. If the server is
unreachable, the run continues on rules alone. Nothing is sent to a cloud service.

### Deduplication and lifecycle

- **One job, many listings:** the same job often appears on jobs.ch, jobup.ch and the employer
  site, sometimes twice on one board. Postings are merged by
  `fingerprint(company, cleaned title, canton)`. When one side lacks a canton, they are merged by
  company and title. Each listing is kept in `job_sources`.
- **Company names:** variants ("Zürich Versicherungs-Gesellschaft AG", "Zurich Insurance
  Company Ltd") resolve through the alias registry. Prefix aliases end in `*`.
- **Closing:** a job is **closed** only after it has been missing for
  `close_after_missed_runs` *healthy* runs of every source that listed it. For relevant jobs, the
  detail page is re-checked first, and a job that is still online stays open. `closed_at` is the
  last time the posting was seen.
- **Reopening:** a closed posting that reappears is reopened (`reopen_count`) instead of being
  counted as new.
- **Source health:** every run records per-source status: `ok`, `degraded`, `unhealthy`,
  `blocked` or `failed`. A source is `unhealthy` when it returns nothing or less than 30% of its
  recent average, which usually means the site changed. Only `ok` runs can close jobs, so a
  broken scraper never wipes your data. Problems appear in the digest.
- **Safety net:** jobs not seen by any source for 60 days are closed.
- **Runs:** runs are idempotent and guarded by a lock file. `--dry-run` scrapes into an
  in-memory copy of the database and writes nothing.

## Configuration

- `config/settings.toml` — DB path, schedule, politeness, lifecycle thresholds, digest filters
  (`seniorities`, `categories`, `cantons`, `languages` you speak, `min_workload`), the Discord
  webhook, the local LLM, and the jobs.ch/jobup.ch searches.
- `config/companies.yaml` — the company registry (sector, aliases, optional career site).
- `config/keywords.yaml` — the classification rules.

Adding an employer's career site needs only a YAML entry:

```yaml
  - key: acme-re
    name: Acme Re
    sector: reinsurance
    aliases: ["Acme Re*", "Acme Reinsurance*"]
    careers:
      type: workday            # successfactors | workday | smartrecruiters | greenhouse | lever | html
      base_url: https://acme.wd3.myworkdayjobs.com
      tenant: acme
      site: External
```

The other adapter types take these fields:

- **`successfactors`:** `base_url`, `params` (e.g. `{optionsFacetsDD_country: CH}`) and
  `swiss_only`.
- **`smartrecruiters`:** `company_id`.
- **`greenhouse`:** `board`.
- **`lever`:** `site` and `region: eu`.
- **`html`:** `list_url`, `item`, `title`, `link`, `location`, `date`, `detail`,
  `default_location` and `swiss_only`.

Then check it with `actjobs sources check -s company:acme-re`.

## Data model (SQLite)

| Table | Contents |
|---|---|
| `jobs` | One row per real-world posting. Covers title, company, location/canton, workload, salary, languages, category, seniority, score, matched terms, description, status, `first_seen_at`, `last_seen_at`, `closed_at` and `reopen_count` |
| `job_sources` | Every listing of a job (source, source ID, URL, raw JSON) |
| `job_observations` | (run, job) pairs: exactly which jobs were open on each run day |
| `companies`, `company_aliases` | Registry plus companies discovered automatically (`auto:*`) |
| `scrape_runs`, `source_runs` | Run history and per-source health |
| `notifications` | Which jobs were already sent to which channel (for the bot) |
| `llm_cache` | Local-LLM verdicts |

The database also has these views: `v_jobs`, `v_active_relevant`, `v_daily_new_by_category`,
`v_monthly_by_company_sector` and `v_source_health`.

Some example trend queries:

```sql
-- New relevant postings per month and category
SELECT strftime('%Y-%m', first_seen_at) AS month, category, COUNT(*)
FROM jobs WHERE is_relevant GROUP BY 1, 2 ORDER BY 1;

-- Median-ish time on market by sector (closed jobs)
SELECT sector, COUNT(*), ROUND(AVG(days_open), 1) FROM v_jobs
WHERE status = 'closed' AND is_relevant GROUP BY 1 ORDER BY 3;

-- Which employers hire the most entry-level actuarial people?
SELECT company, COUNT(*) FROM v_jobs
WHERE is_relevant AND category = 'actuarial'
  AND seniority IN ('intern','working_student','trainee','graduate','junior')
GROUP BY 1 ORDER BY 2 DESC LIMIT 20;

-- Open relevant jobs on any given day (from observations)
SELECT date(r.started_at) AS day, COUNT(*) FROM job_observations o
JOIN scrape_runs r ON r.id = o.run_id JOIN jobs j ON j.id = o.job_id
WHERE j.is_relevant GROUP BY 1;
```

With the `analysis` extra (`uv sync --extra analysis`) you also get pandas, and
`actjobs export -f parquet`.

## Discord integration (later)

The simplest option is to set `ACTJOBS_DISCORD_WEBHOOK` and the digest is posted every day.

For a real bot, import the service API. It handles locking, WAL mode (safe concurrent reads),
and per-channel "already posted" bookkeeping:

```python
from actjobs.service import JobService
from actjobs.db.repository import JobFilter

svc = JobService()  # ./config/settings.toml or $ACTJOBS_CONFIG
result, digest = svc.run_scrape(trigger="discord", notify=False)
jobs = svc.unnotified("discord:<channel-id>")  # applies [output] filters
svc.mark_notified([j.id for j in jobs], "discord:<channel-id>")
svc.query_jobs(JobFilter(categories=["underwriting"], cantons=["ZH"], seniorities=["junior"]))
svc.stats()
```

Per-user subscriptions map naturally onto `JobFilter` plus their own notification channel key.

## Development

```bash
uv run pytest          # offline tests with recorded fixtures (respx)
uv run ruff check . && uv run ruff format .
```

Layout:

- `src/actjobs/sources/` — one adapter per site type.
- `src/actjobs/pipeline/` — normalize, location, classify, dedupe, llm and the runner.
- `src/actjobs/db/` — schema, migrations and the repository (all SQL lives here).
- `src/actjobs/service.py` — the public API.
- `src/actjobs/cli.py` — the CLI.

Schema changes are made by appending a migration to `db/migrate.py`, keyed on
`PRAGMA user_version`.

If a site changes its layout, its source shows `unhealthy` or `failed` in the digest and in
`actjobs db runs`. No data is lost. Fix the adapter, add a fixture and a test, and the next run
recovers.
