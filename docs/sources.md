# Sources: adapters and the polite HTTP client

Code: `sources/` (adapters), `http.py` (`HttpClient`). Tests: `tests/test_sources_ats.py`,
`tests/test_http.py`, `tests/test_pipeline.py` (jobs.ch end to end).

A **source** is a single website that the scraper reads. It is either a job board (jobs.ch,
jobup.ch), or one employer's career site described in `config/companies.yaml`. Each source is an
instance of a `Source` subclass, called an *adapter*.

## 1. How sources are built

`sources/__init__.py` `build_sources(cfg, only=None)` returns the enabled sources in this order:

1. One `JobCloudSource` per `[jobcloud."<name>"]` table in `settings.toml` with `enabled = true`.
   The source is named after the table key, e.g. `jobs.ch`.
2. One adapter per company in `companies.yaml` that has an enabled `careers:` block. The adapter
   class comes from `_COMPANY_ADAPTERS[careers.type]`, and the source is named `company:<key>`.
   All `careers` fields except `type` and `enabled` are passed to the adapter as a `dict`.

`only=[...]` restricts the list. An unknown name raises `ValueError`, which the CLI turns into
exit code 2. `actjobs sources list` prints the result.

Sources run **sequentially**, in this order, within a run. Job boards come first, which also means
a posting found both on jobs.ch and on an employer site is created with the jobs.ch data and the
category hint.

## 2. The `Source` contract (`sources/base.py`)

```python
class Source:
    name: str  # unique; used in job_sources.source and source_runs.source
    default_country: str | None = None  # "CH" → postings without a readable location are Swiss
    supports_detail: bool = False  # True → the runner may call fetch_detail()
    expect_results: bool = True  # True → 0 postings marks the run unhealthy

    def fetch(self, ctx: SourceContext) -> Iterator[RawJob]: ...
    def fetch_detail(self, ctx: SourceContext, job: RawJob) -> None: ...
    def is_still_open(self, ctx: SourceContext, source_job_id: str, url: str) -> bool | None: ...
```

| Method | Called by | Must | Must not |
|---|---|---|---|
| `fetch` | `Runner._run_source`, `JobService.check_sources` | Yield one `RawJob` per posting, lazily, page by page. Fill in `source`, `source_job_id` (**stable** across runs), `url` and `title`. Deduplicate within the run (a `seen` set). | Touch the DB. Filter by relevance or location; the pipeline does that. |
| `fetch_detail` | `Runner._process`, only for promising postings without a description | Fill in `job.description` (plain text, via `html_to_text`), and possibly `locations`, `location_text` or `posted_at`. | Raise for "nothing found"; just leave the fields empty. |
| `is_still_open` | `Runner._lifecycle`, for relevant close candidates | Return `True` when the posting is clearly still online, `False` when it is clearly gone (404/410, a "no longer available" page), and `None` when you can't tell. | Return `True` on doubt, because that keeps dead jobs open forever. |

### `SourceContext`

Adapters only get this object, never the repository or the full classifier:

| Field | Purpose |
|---|---|
| `http` | The shared `HttpClient`. Use it for every request. |
| `title_score(title) -> float` | A rough title-only relevance score from the classifier. JobCloud uses it to stop paginating fuzzy searches. |
| `borderline_score` | The score threshold for "promising" (`thresholds.borderline_low`). |
| `error(msg)` | Records a *recoverable* problem. It is logged as a warning, and the source finishes as `degraded`. |

### Error semantics

What happens to the source run depends on how the adapter reports a problem:

| Adapter does | Source status | Typical use |
|---|---|---|
| `ctx.error("...")` and continues or returns | `degraded` | One page or detail fetch failed, or unexpected JSON on one page |
| Lets a `BlockedError` propagate | `blocked` | Always re-raise it: `except BlockedError: raise` comes before `except FetchError` |
| Raises `FetchError` (e.g. "selector matched nothing; layout may have changed") | `failed` | The first page can't be parsed, so the whole source is broken |
| Raises any other exception | `failed` (logged with traceback) | A bug |

None of these statuses allow jobs to be closed, so an adapter failure can never wipe data
([data-flow.md §5](data-flow.md#5-closing-vanished-jobs-runner_lifecycle)).

### Shared helpers in `base.py`

- `extract_assigned_json(html, "__INIT__")` parses `window.__INIT__ = {...}` from an inline script
  using `json.JSONDecoder.raw_decode`, so no closing-brace regex is needed. If the variable is missing
  and the page mentions a captcha or challenge, it raises `BlockedError`; otherwise `FetchError`.
- `find_json_ld(html, "JobPosting")` returns the first schema.org object of that `@type`,
  including inside lists and `@graph`.
- `json_ld_description(html)` returns the JSON-LD `description` converted to plain text.

## 3. The adapters

### JobCloud: jobs.ch and jobup.ch (`sources/jobcloud.py`)

- **Config:** `[jobcloud."jobs.ch"]` in `settings.toml`, with `base_url`, `detail_path` (with `{id}`),
  `max_pages` and a list of `searches` ([configuration.md](configuration.md#jobcloudname-job-boards-jobcloudsitesettings)).
- **Listing:** `GET {base_url}{path}?term=...&page=N`. Results come from
  `__INIT__.vacancy.results.main.results` and the page count from `...main.meta.numPages`.
- **Stopping:**
  - Stop at `numPages`, `max_pages` or an empty page.
  - For `kind = "keyword"` searches, also stop after the first page on which **no title** reaches
    the borderline score. The search is fuzzy ("aktuar" also finds "Architekt") and results are
    ranked, so after that page the rest is noise.
- **Hints:** every `RawJob` carries `hints.listing_kind` (`category` or `keyword`), plus
  `hints.category_hint` when the search defines one. Searches run in config order, and the first
  search to find a posting determines its hints, so category listings are listed first.
- **Structured data:** `locations[]` (city, `cantonCode`, `postalCode`, `countryCode`),
  `employmentGrades` (workload min/max) and `languageSkills` (→ `languages`).
- **Detail:** the JSON-LD `JobPosting.description` and `datePosted`.
- **Still open?** 404/410 → `False`. `__INIT__.server.gone` or `notFound` → `False`. JSON-LD
  present → `True`.
- `default_country = "CH"`. robots.txt disallows `/api/`, so the API is not used.

### SAP SuccessFactors Career Site Builder (`sources/successfactors.py`)

Used for Swiss Re, Zurich and PartnerRe.

```yaml
careers:
  type: successfactors
  base_url: https://careers.swissre.com
  params: {optionsFacetsDD_country: CH}   # site-specific facet that limits results to Switzerland
  swiss_only: true                        # → default_country = "CH"
  # optional: search_path (default /search/), max_pages (default 40)
```

- **Listing:** `GET {base_url}{search_path}?q=&startrow=N&<params>`. Rows are `tr.data-row` with
  `a.jobTitle-link`, `span.jobLocation` and `span.jobDate`. The total comes from
  `.paginationLabel` ("1 – 25 of 112"). The ID is the 5+ digit number in the job URL.
- **Layout check:** no rows, no total, and no `data-row`/`searchResults` markers in the HTML raise
  `FetchError`, so the source is `failed`.
- **Detail:** `[itemprop="description"]` or `.jobdescription`, falling back to JSON-LD.
- **Still open?** A 404/410 or a redirect to `/errorpage` → `False`. A page that looks like a
  search results page (`jobTitle-link`) or says "no longer available" / "nicht mehr" → `False`.
  A description present → `True`.

### Workday (`sources/workday.py`)

Configured for AIG, Julius Bär and Marsh McLennan, but **disabled** since 2026-11-27: Workday's
Cloudflare front answers HTTP 429 to Python clients (a bot filter, not a rate limit). See
[companies.md §3](companies.md#3-companies-with-their-own-career-site-adapter).

```yaml
careers:
  type: workday
  base_url: https://acme.wd3.myworkdayjobs.com
  tenant: acme
  site: External
  # optional: country (facet descriptor, default: Switzerland/Schweiz/Suisse/Svizzera/Suiza),
  #           search_text, max_pages (default 50)
```

- **API:** `POST {base_url}/wday/cxs/{tenant}/{site}/jobs` with
  `{appliedFacets, limit: 20, offset, searchText}`.
- **Country facet discovery:** the first request has no facets. `_find_facet` searches the returned
  (possibly nested) facets for a value whose descriptor is "Switzerland" in any of several
  languages, because Workday localizes descriptors. If found, the request is repeated with that
  facet and `default_country` is set to `"CH"`. If not, `ctx.error` is called (the source is
  `degraded`) and filtering falls back to location text.
- **Multi-location postings:** "3 Locations" says nothing about the country. Without a facet,
  such postings get a detail fetch to read `country`, `location` and `additionalLocations`.
- **Fields:** the ID is `bulletFields[0]` (the requisition ID), falling back to `externalPath`.
  `posted_at` is parsed from "Posted 3 Days Ago" (`parse_relative_posted`). `total` is read from
  the first page only, because later pages report 0.
- **Detail / still open:** `GET {api}{externalPath}` returns `jobPostingInfo`; a 404/410 means gone.

### SmartRecruiters, Greenhouse, Lever (`sources/public_apis.py`)

These are documented public job-board APIs that return JSON.

| Type | Config | Listing | Detail | Still open? | Default country |
|---|---|---|---|---|---|
| `smartrecruiters` | `company_id` | `api.smartrecruiters.com/v1/companies/{id}/postings?country=ch`, pages of 100 | Joins the `jobAd.sections` texts | 404 → `False`, 200 → `True` | `CH` (the API is asked for CH only) |
| `greenhouse` | `board` | `boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true` (one call, descriptions included) | not needed | not implemented (`None`) | none |
| `lever` | `site`, optional `region: eu` | `api[.eu].lever.co/v0/postings/{site}?mode=json` | not needed (plain-text description is included) | not implemented (`None`) | none |

### Generic HTML (`sources/generic_html.py`)

Use it for simple server-rendered pages, such as a pension fund with a static jobs list.

```yaml
careers:
  type: html
  list_url: https://www.example-pk.ch/jobs   # or list_urls: [...]
  item: "li.job"                # required: CSS selector for one posting
  title: "a"                    # selector inside the item (default "a")
  link: "a"                     # selector whose href is the posting URL (default: title)
  location: ".location"         # optional
  date: ".date"                 # optional, parsed by parse_human_date
  detail: ".job-description"    # optional, selector on the detail page (else JSON-LD)
  default_location: "Zürich"    # used when the item shows no location
  swiss_only: true
```

- The ID is `sha1(href or title)[:16]`, because these pages rarely expose IDs. If the employer
  changes a URL, the posting therefore looks like a new one.
- If `item` matches nothing, `FetchError` is raised and the source is `failed`. That is the layout-change signal.
- `is_still_open` is not implemented.

## 4. `HttpClient` (`http.py`)

There is one instance per run, shared by all sources. Every request goes through
`HttpClient.request`:

```mermaid
flowchart TD
    A["request(method, url)"] --> B{"allowed(url)?<br/>robots.txt for this origin, cached"}
    B -- no --> X1[raise BlockedError]
    B -- yes --> C["_throttle(host)<br/>sleep until the bucket's delay has passed since its last request<br/>(bucket = host, or a shared domain from domain_delays)"]
    C --> D[send]
    D --> E{"status in 408/425/429/5xx<br/>or a transport error?"}
    E -- yes --> F{"attempts < max_retries?"}
    F -- yes --> G["wait: Retry-After (≤ 300 s)<br/>else 429: 30, 60, 120 s…<br/>else exponential with jitter (×2, ≤ 60 s)"] --> C
    F -- no --> X2[raise FetchError]
    E -- no --> H{"401 / 403?"}
    H -- yes --> X1
    H -- no --> I{"202 with a bot-challenge marker?<br/>(AWS WAF, Cloudflare, PerimeterX)"}
    I -- yes --> X1
    I -- no --> J[return the response, including 404]
```

- **robots.txt (RFC 9309):** fetched once per origin, throttled, and counted as a request. A 2xx
  response is parsed. Any **4xx** means "no restrictions". A **5xx or network error** means
  "disallow everything", which is conservative. The rules are matched against the configured
  `user_agent`. `respect_robots = false` turns the check off; it exists for tests.
- **Rate-limit buckets:** requests are spaced per *bucket*. A bucket is normally one host, with
  `min_delay_seconds` between requests. Hosts equal to or under a domain in
  `[http.domain_delays]` share one bucket with that domain's delay. The default puts every
  `*.myworkdayjobs.com` tenant (AIG, Marsh McLennan, Julius Bär) in one 5 s bucket, because
  Workday (behind Cloudflare) limits requests per client IP across tenants. With per-host
  buckets, the three Workday sources running back to back made a burst from one IP.
- **Retries:** `max_retries` is the **total number of attempts**, including the first.
  `request_count` counts every attempt. Each retry is logged at WARNING level with the error,
  the attempt number and the wait.
- **429 handling:** a `Retry-After` header is honoured (capped at 300 s). Without it, a 429
  waits 30 s, then 60 s, 120 s…, because rate-limit windows are usually about a minute and the
  short 5xx backoff would retry into the same window. Every 429 also doubles the bucket's
  delay for the rest of the run (`_slow_down`, max 60 s), so later pages, detail fetches and
  close verifications stay under the limit. The client lives for one run, so the next day
  starts at normal speed again.
- **Helpers:** `get` returns any response, which `is_still_open` needs because it inspects 404s.
  `get_ok` and `post_json` raise `FetchError` for status ≥ 400.
- **Headers:** the `User-Agent` comes from settings. `Accept-Language: de-CH,de;q=0.9,fr-CH;q=0.8,en;q=0.7`.
  Redirects are followed.
- **Testing hooks:** the constructor accepts `transport` (an httpx/respx mock), `sleep` and
  `clock`. Tests pass a no-op sleep and a fake clock.

> **User agent default.** The shipped `config/settings.toml` sets an honest
> `user_agent = "actjobs/0.1 (personal job-search crawler; low volume)"`. If you delete that line,
> the code default in `HttpSettings` takes over, and it is a browser-like string ending in
> `actjobs/0.1`. Keep the explicit value.

## 5. Recipe: adding an employer

### A. The employer uses a platform that's already supported

Most employers fall into this case. You only edit YAML.

1. Find the platform. `*.myworkdayjobs.com` means Workday. `/search/?q=` with `tr.data-row`
   means SuccessFactors. `jobs.smartrecruiters.com/<Id>`, `boards.greenhouse.io/<board>` and
   `jobs.lever.co/<site>` are the public APIs.
2. Check `https://<host>/robots.txt` and the site's terms.
3. Add or extend the company in `config/companies.yaml` with a `careers:` block (see §3).
4. Run `uv run actjobs sources check -s company:<key>`. It should show ✔, a Swiss count above 0,
   and sample titles.
5. Run `uv run actjobs run -s company:<key> --dry-run` to see the whole pipeline without writing anything.

### B. The employer uses a new platform

1. Create `src/actjobs/sources/<platform>.py`:

   ```python
   """<Platform> career sites via <endpoint>.

   Config::

       careers:
         type: <platform>
         base_url: https://...
   """

   from __future__ import annotations

   from collections.abc import Iterator
   from typing import Any

   from actjobs.config import Company
   from actjobs.http import BlockedError, FetchError
   from actjobs.models import RawJob
   from actjobs.sources.base import Source, SourceContext


   class MyPlatformSource(Source):
       supports_detail = True

       def __init__(self, company: Company, cfg: dict[str, Any]) -> None:
           self.company = company
           self.name = f"company:{company.key}"
           self.base_url = str(cfg["base_url"]).rstrip("/")
           self.default_country = "CH" if cfg.get("swiss_only") else None

       def fetch(self, ctx: SourceContext) -> Iterator[RawJob]:
           seen: set[str] = set()
           for page in range(1, 50):
               try:
                   data = ctx.http.get_ok(f"{self.base_url}/jobs?page={page}").json()
               except BlockedError:
                   raise
               except (FetchError, ValueError) as e:
                   ctx.error(f"{self.name}: {e}")
                   return
               items = data.get("jobs") or []
               for item in items:
                   job_id = str(item["id"])
                   if job_id in seen:
                       continue
                   seen.add(job_id)
                   yield RawJob(
                       source=self.name,
                       source_job_id=job_id,
                       url=item["url"],
                       title=str(item["title"]).strip(),
                       company=self.company.name,
                       location_text=item.get("location"),
                       raw={"id": job_id},
                   )
               if not items:
                   return

       def fetch_detail(self, ctx: SourceContext, job: RawJob) -> None: ...

       def is_still_open(self, ctx: SourceContext, source_job_id: str, url: str) -> bool | None: ...
   ```

2. Register it in two places:
   - `sources/__init__.py`: `_COMPANY_ADAPTERS["<platform>"] = MyPlatformSource`.
   - `config.py`: add `"<platform>"` to the `Literal[...]` of `CareerSite.type`. Without this,
     `companies.yaml` fails validation.
3. **Record a fixture.** Fetch one real listing page and one detail page with the project's user
   agent, trim them to a few postings, and save them as `tests/fixtures/<platform>_*.html` or
   `.json`.
4. **Write a test** in `tests/test_sources_ats.py`, following the existing pattern: `@respx.mock`,
   route the URLs to the fixtures, iterate `source.fetch(ctx)`, and assert IDs, titles and
   locations (`resolve_location`). Also test the layout-change error path.
5. Add the platform to the type lists in `README.md` and in this file.
6. Run `uv run pytest` and `uv run actjobs sources check -s company:<key>`.
