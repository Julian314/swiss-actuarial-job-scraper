# Development guide

## 1. Setup

```bash
mise use uv                 # or install uv any other way
uv sync                     # .venv with runtime + dev dependencies (pytest, respx, ruff)
uv sync --extra analysis    # optional: pandas + pyarrow for parquet export
```

Python ≥ 3.12 is required (`StrEnum`, `X | Y` unions, `datetime.UTC`). The Docker image uses 3.13.

## 2. Everyday commands

```bash
uv run pytest                          # the full offline suite, ~3 s
uv run pytest tests/test_classify.py   # one file
uv run pytest -k reopen                # by name
uv run ruff check .                    # lint (E, F, W, I, B, UP, SIM, RUF)
uv run ruff format .                   # format; line length 100. This also formats Python blocks in Markdown.
uv run actjobs sources check           # live smoke test against the real sites (stores nothing)
uv run actjobs run --dry-run           # full live run against an in-memory copy of the DB
```

The ruff configuration is in `pyproject.toml`. `E501` is ignored because the formatter handles
line length. `RUF001`–`RUF003` (ambiguous Unicode) are ignored because the text is
multilingual on purpose. `# fmt: skip` marks hand-aligned tables, such as `_MONTHS` and `EXONYMS`.

## 3. Repository layout

```text
src/actjobs/
├── cli.py               Typer CLI (thin; delegates to service)
├── service.py           JobService: the public API used by the CLI and a future bot
├── config.py            Pydantic settings models + load_config
├── models.py            enums and dataclasses shared by every layer
├── http.py              polite HttpClient (robots.txt, throttle, retries)
├── report.py            Digest, console/Markdown rendering, export
├── notify.py            Notifier protocol + console/Markdown/Discord notifiers
├── logging_setup.py     Rich console + rotating file logging
├── pipeline/
│   ├── runner.py        Runner: one scrape run (orchestration, lifecycle, health)
│   ├── normalize.py     folding, titles, workload, salary, HTML→text, dates, company keys
│   ├── location.py      Swiss? which canton? (gazetteer)
│   ├── dedupe.py        fingerprint()
│   ├── classify.py      rule-based Classifier
│   └── llm.py           optional local-LLM adjudicator
├── sources/
│   ├── __init__.py      build_sources() registry
│   ├── base.py          Source, SourceContext, JSON/JSON-LD helpers
│   ├── jobcloud.py      jobs.ch / jobup.ch
│   ├── successfactors.py, workday.py, public_apis.py, generic_html.py
├── db/
│   ├── schema.sql       schema v1 (tables, indexes, views)
│   ├── migrate.py       connect() + forward-only migrations
│   └── repository.py    Repository: all SQL; JobFilter, JobData
└── data/ch_localities.csv   swisstopo locality directory (gazetteer)
config/                  settings.toml, companies.yaml, keywords.yaml
deploy/systemd/          user service + timer
tests/                   offline tests + recorded fixtures
docs/                    this documentation
```

For what each module does, see [module-reference.md](module-reference.md).

## 4. Tests

Every test runs **offline**. HTTP is intercepted with [respx](https://lundberg.github.io/respx/),
sleeping is replaced by a no-op, and every DB lives in `tmp_path`.

| File | Covers | Style |
|---|---|---|
| `test_normalize.py` | `clean_title`, `title_key`, workload, salary, HTML→text, dates, `company_key`, `fold` | parametrized pure functions |
| `test_location.py` | `resolve_segment`, `resolve_location`, `clean_city`, Liechtenstein, default country | parametrized pure functions |
| `test_classify.py` | Relevant and not-relevant title lists, veto, description lift, hint bonus, borderline band, version | parametrized against the **real** `config/keywords.yaml` |
| `test_http.py` | robots.txt semantics, per-host and shared-domain rate limits (fake clock), retries, 429 backoff and slow-down, 403 → blocked | `@respx.mock` + `FakeClock` |
| `test_sources_ats.py` | SuccessFactors, Workday, SmartRecruiters, Greenhouse, Lever, generic HTML adapters | `@respx.mock` with recorded or representative payloads |
| `test_repository.py` | Company alias and prefix resolution (incl. "Swiss Retail" ≠ Swiss Re), auto-company merging | temporary SQLite file |
| `test_pipeline.py` | End-to-end runs against a fake jobs.ch: dedupe, idempotency, closing and reopening, verification, failure safety, health, robots block, dry run, bot queries, reclassify, lock | `JobService` + `jobsch` fixture |
| `test_llm.py` | Ollama and OpenAI-compatible request shapes, failure disabling, per-run cap, verdict parsing, runner caching | `@respx.mock` |
| `test_cli.py` | `run`/`list`/`show`/`stats`/`export` through Typer's `CliRunner`, unknown source, missing config | CLI + `jobsch` fixture |

### Fixtures (`tests/conftest.py`)

| Fixture | Provides |
|---|---|
| `project` | A temporary project directory with the **real** `keywords.yaml` and `companies.yaml` and a small `settings.toml` (`TEST_SETTINGS`): jobs.ch only, no delay, 2 retries, `close_after_missed_runs = 2`, console off |
| `app_config` | `load_config(project)` with every company's `careers` removed, so only jobs.ch runs |
| `keywords` | The parsed real `keywords.yaml` |
| `jobsch` | A `FakeJobsCh` instance mounted with respx on `www.jobs.ch`. It serves the recorded category page, two keyword-search pages and the detail pages. **Tests mutate it between runs:** `removed_ids` (drop postings from listings), `gone_ids` (detail returns 404), `fail_category` (500 on the category page), `robots` (replace robots.txt). `requests` records every URL. |

`tests/test_pipeline.py` also defines `svc` (a `JobService(cfg=app_config)`) and `run(svc)`, which
injects `sleep=no_sleep`.

Recorded fixtures live in `tests/fixtures/` and are real pages, trimmed:
`jobsch_category_aktuariat.html`, `jobsch_search_aktuar_p1.html`/`_p2.html`,
`jobsch_detail_valucor.html`, `jobsch_detail_notfound.html`, `jobup_category_assurances_p1.html`,
and `sf_swissre_search.html`/`sf_swissre_detail.html`.

### Recording a new fixture

```bash
UA="actjobs/0.1 (personal job-search crawler; low volume)"
curl -sSL -A "$UA" "https://www.jobs.ch/de/stellenangebote/?term=aktuar" \
  -o tests/fixtures/jobsch_search_aktuar_p1.html
```

Then trim it. Keep only what the adapter parses: the `__INIT__` script, a few result rows, the
pagination label. Remove tracking scripts and personal data, such as recruiter names and email
addresses. Load it in tests with `fixture_text("<name>")`. Check robots.txt before fetching
anything.

### Test-writing patterns

```python
# Inject the transport and a no-op sleep into a full run
result, digest = svc.run_scrape(sleep=lambda _s: None)

# Simulate a posting disappearing for two healthy runs
jobsch.removed_ids.add(job_id)
run(svc)
run(svc)

# Unit-test an adapter without robots.txt or delays
http = HttpClient(
    HttpSettings(min_delay_seconds=0, max_retries=1, respect_robots=False),
    sleep=lambda _s: None,
)
ctx = SourceContext(http=http)
jobs = list(source.fetch(ctx))
```

## 5. Code conventions

- **Layering:** SQL appears only in `db/repository.py`. Scraping HTTP goes only through `HttpClient`.
  Sources never import the repository or the classifier. See
  [architecture.md §2](architecture.md#dependency-rules).
- **Types:** `from __future__ import annotations` in every module, plus full type hints.
  - Use **dataclasses** (often `slots=True`) for internal records: `RawJob`, `JobData`,
    `RunResult`, ….
  - Use **Pydantic** only for configuration, where validation of user input matters.
  - Use **`StrEnum`** for closed vocabularies stored in the DB.
- **Time:** store `repository.utcnow()` strings. Never store local time. Convert to
  `[general] timezone` only for display.
- **Text matching:** `fold()` both the text and the patterns' mental model. Patterns are lowercase
  and accent-free.
- **Errors in adapters:** follow the table in
  [sources.md §2](sources.md#error-semantics). Always `except BlockedError: raise` before
  `except FetchError`.
- **Logging:** `log = logging.getLogger(__name__)` per module. Use `log.warning` for recoverable
  problems, `log.exception` inside `except` for unexpected ones. Never `print` outside `cli.py`
  and the console notifier.
- **Versions to bump:**
  - `keywords.yaml` `version`, for material rule changes.
  - `llm.PROMPT_VERSION`, when the prompt or schema changes.
  - `migrate.SCHEMA_VERSION`, together with a new migration.
  - `__version__` / `pyproject.toml`, for releases.
- **Docstrings:** short and imperative. Public and extension APIs (`JobService`, `Source`,
  `Repository`, `Classifier`, `HttpClient`) use Google-style `Args`/`Returns`/`Raises` sections.

## 6. Common change recipes

| Change | Steps |
|---|---|
| Add an employer on a supported platform | [sources.md §5A](sources.md#a-the-employer-uses-a-platform-thats-already-supported) |
| Support a new career-site platform | [sources.md §5B](sources.md#b-the-employer-uses-a-new-platform) |
| Tune relevance or categories | [classification.md §5](classification.md#tuning-workflow) |
| Add a job-board search | Add a `[[jobcloud."jobs.ch".searches]]` entry ([configuration.md](configuration.md#jobcloudname-job-boards-jobcloudsitesettings)) |
| Add a DB column or table | [data-model.md §6](data-model.md#6-migrations) |
| Add a `JobFilter` criterion | Add the field to `JobFilter`, then a `WHERE` clause in `Repository.query_jobs`, then a CLI option in `cli.list_jobs` if useful, then a test |
| Add a notifier, e.g. email | Implement the `Notifier` protocol (`channel` attribute, `send(digest) -> delivered ids`) in `notify.py` and append it in `JobService.default_notifiers` |
| Add a CLI command | Add an `@app.command()` function in `cli.py` that calls a `JobService` method. Put the logic in the service, not the CLI. Add a `CliRunner` test. |
| Recognize a new Swiss place name | [location.md §6](location.md#6-extending) |
