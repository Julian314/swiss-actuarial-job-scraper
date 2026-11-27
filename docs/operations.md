# Operations: running, monitoring, troubleshooting

Installation and the three scheduling options (systemd timer, `actjobs schedule`, Docker) are
covered in the [README](../README.md#daily-scheduling). This guide covers day-to-day operation.

## 1. CLI command map

All commands accept `--config/-c PATH` (see [configuration.md](configuration.md#1-files-and-how-they-are-found)).

| Command | What it does | Writes to DB? | Network? |
|---|---|---|---|
| `actjobs run [-s SOURCE]… [--dry-run] [--quiet] [--trigger T] [-v]` | Runs one scrape and prints the digest and a per-source table | yes (not with `--dry-run`) | yes |
| `actjobs schedule [-v]` | Long-running daemon; scrapes daily at `[schedule].time` | yes | yes |
| `actjobs list [--new] [--days N] [--category C]… [--seniority S]… [--canton XX]… [--lang xx]… [--search TEXT] [--all-levels] [--closed] [--borderline] [--limit N] [--json]` | Queries stored jobs. Defaults to the `[output]` filters, open jobs and relevant jobs only. | no | no |
| `actjobs show ID` | Shows one job with every field, `matched_terms`, the LLM verdict, all listings and the description | no | no |
| `actjobs stats [--json]` | Trend summary: by category, seniority, canton, company and month | no | no |
| `actjobs export [-f csv\|jsonl\|parquet] [-o PATH] [--all]` | Exports jobs (relevant ones incl. closed, or everything with `--all`) to `exports/jobs-YYYYMMDD.<fmt>` | no | no |
| `actjobs reclassify [--no-llm]` | Re-applies `keywords.yaml` to every stored job | yes | only to the local LLM |
| `actjobs sources list` | Prints the configured sources | no | no |
| `actjobs sources check [-s SOURCE]… [--sample N] [-v]` | Live smoke test: samples N postings per source and counts how many are Swiss | no | yes |
| `actjobs db migrate` | Creates or upgrades the schema and syncs the company registry | yes | no |
| `actjobs db runs` | Shows the latest run and per-source health | no | no |

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success. For `run`, the run status was `ok` or `partial`. |
| 1 | `run` status `failed` (every source blocked or failed); `sources check` found a broken source; `show` was given an unknown ID; or an unhandled error such as "schema newer than code" |
| 2 | Configuration problem: settings file not found, unknown `--source`, bad export format |
| 3 | Another scrape holds the lock (`RunInProgressError`) |

The systemd unit is `Type=oneshot`, so a non-zero exit shows up as a failed unit in
`systemctl --user status actjobs.service`.

## 2. Files the application writes

All paths are relative to the project root.

| Path | Content | Safe to delete? |
|---|---|---|
| `data/jobs.db` (+ `-wal`, `-shm`) | All data | **No**; it holds the history. Back it up instead. |
| `data/jobs.lock` | `flock` target. The file persists, but the lock is released when the process exits. | yes |
| `logs/actjobs.log`, `logs/actjobs.log.YYYY-MM-DD` | INFO+ logs, rotated at midnight, 30 kept | yes |
| `reports/YYYY-MM-DD[-runN].md` | Daily Markdown digests | yes |
| `exports/jobs-YYYYMMDD.*` | `actjobs export` output | yes |

## 3. Monitoring a healthy installation

Each day:

- The digest (console, Markdown or Discord) ends with **Source health** warnings whenever any
  source was not `ok`. No warnings means every source was healthy.
- `actjobs db runs` shows the last run with each source's status and counts.
- The trend over time: `SELECT * FROM v_source_health LIMIT 50;`

Typical numbers for a daily run: a few dozen requests, a handful of new jobs, and a duration of a
few minutes, mostly spent in the 2.5 s per-host delay (5 s shared by all Workday tenants).

## 4. Troubleshooting runbook

### A source is `unhealthy`
**Meaning:** the source returned 0 postings, or fewer than 30% of its recent average. Usually the
site changed its layout or URL structure, but sometimes it's a genuine dip, e.g. around
holidays for a small employer.
1. Run `actjobs sources check -s <source> -v`. Are there 0 postings, or just fewer?
2. Open the listing URL in a browser and compare it with what the adapter expects
   ([sources.md §3](sources.md#3-the-adapters)).
3. If the layout changed: fix the adapter, record a new fixture, add or adjust a test, then run
   `actjobs run -s <source> --dry-run`.
4. **No data is lost** in the meantime. Unhealthy runs never count as misses, so no jobs close.

### A source is `blocked`
**Meaning:** robots.txt disallows the URL, or the site returned 401/403 or a bot challenge.
1. The error text says which: `robots.txt disallows …`, `HTTP 403 for …` or `bot challenge served for …`.
2. If robots.txt changed to disallow the path, **stop using that path**. Look for an allowed
   alternative, or disable the source (`enabled = false` or `careers.enabled: false`).
3. Don't work around 403s or challenges by impersonating a browser. That conflicts with the
   project's source policy.

### A source is `failed`
**Meaning:** the adapter raised an exception, either a layout-change `FetchError` or a bug.
Check `logs/actjobs.log` for the traceback (`source <name> crashed`). Then proceed as for
"unhealthy".

### A source failed with `HTTP 429 for …`
**Meaning:** the site rate-limited us ("Too Many Requests") and every retry was refused too. A
daily run makes only a few requests per site, so this is about request *bursts* within one run,
not about how often the scraper runs.
1. Look for the retry lines in `logs/actjobs.log` (or the bot's log), e.g.
   `rate limited by marsh.wd1.myworkdayjobs.com: spacing requests to myworkdayjobs.com by 10 s`
   and `HTTP 429 for …; attempt 1/4 failed, retrying in 30 s`. If the **first** request of the
   source is already refused, the IP is blocked rather than throttled: test one request by hand
   from the same machine (`curl -X POST …`) and wait a day before changing anything.
2. If the 429s start after a few successful requests, the site wants more spacing. Several
   employers on the same platform often share one limit. Add or raise the platform's entry in
   `[http.domain_delays]` (e.g. `"myworkdayjobs.com" = 8.0`), then run
   `actjobs sources check -s <source> -v`.
3. **No data is lost** in the meantime: a failed source never closes jobs.

History: in November 2026, Julius Bär and Marsh McLennan failed with 429 while AIG worked. All
three are Workday tenants behind Cloudflare and run back to back, and the throttle was per host,
so Workday saw a burst from one IP. The response was the shared `myworkdayjobs.com` bucket, a
longer 429 backoff and the retry log lines. That did not help: every Workday request was refused,
even the first one after minutes of waiting. A test on the NAS showed the cause: `curl` got 200 and
Python (`httpx`) got 429 from the same machine, so Cloudflare filters Python clients. The Workday
adapters were disabled (`careers.enabled: false`). Lesson: if a 429 comes back on the *first*
request, compare `curl` with a one-line Python request from the same machine before tuning delays.

### A source is `degraded`
**Meaning:** the run finished, but some requests failed, such as a single page or a detail page.
It is often transient. Investigate only if it persists for several days. `source_runs.error` holds
the first error message.

### "another scrape is running (lock: …)", exit code 3
Another `actjobs run`, the scheduler or the bot is mid-run. Wait for it to finish. If no actjobs
process exists (`pgrep -af actjobs`), the lock is already free: `flock` locks die with their
process, so a stale `jobs.lock` file is harmless.

### "database schema vN is newer than this code"
You ran an older checkout or image against a DB that a newer version migrated. Update the code.
Never downgrade the DB file by hand.

### `scrape_runs` row stuck in `running`
The process was killed (OOM, reboot, Ctrl+C during the run). This is harmless: the next run starts
a new row. Writes made before the kill are kept. Each repository call commits on its own, so the
worst case is a job left without its `job_sources` row, and the fingerprint lookup repairs that the
next time the job is seen.

### A job is wrongly relevant or wrongly ignored
1. Run `actjobs show <id>` and look at `relevance_score` and `matched_terms`.
2. Adjust `config/keywords.yaml`, add a test case, and run `actjobs reclassify`
   ([classification.md §5](classification.md#5-versioning-and-reclassification)).

### A job that should be open was closed, or a dead job stays open
- Run `SELECT * FROM job_sources WHERE job_id = <id>;` and check `missed_runs`, and which sources
  list the job.
- If a job closes too early, the source probably dropped it from its listing while the job was
  still online. Raise `close_after_missed_runs`, and make sure `verify_before_close = true` and that
  the adapter implements `is_still_open`.
- If a job stays open, one of its listings is on a source that keeps listing it, or one that isn't
  healthy. Jobs not seen at all for 60 days are closed regardless.

### The local LLM is unreachable
The log shows `local LLM unavailable (…); continuing with rule-based verdicts`. The run continues
on rules alone. Check `ollama serve` or your server, and `[llm] base_url`/`model`. Verdicts already
cached keep working.

### A posting is attributed to the wrong company
`actjobs show <id>` prints the resolved `company`. Make the alias more specific in `companies.yaml`. A trailing `*` means prefix matching, so remove
it for an exact match. Then run `actjobs db migrate`. Jobs that are already stored keep their
`company_id`. Fix them by hand with SQL if needed.

## 5. Dry runs and safe experimentation

- `actjobs run --dry-run` copies the DB into memory, runs everything (including dedupe against the
  existing data and closing logic), prints the digest, and throws the copy away. Markdown and
  Discord notifiers are skipped.
- To experiment more heavily, point a copied settings file at a scratch DB:
  `cp -r config /tmp/actjobs-test/config`, edit `db_path` there, then run
  `actjobs run -c /tmp/actjobs-test/config/settings.toml`.

## 6. Upgrading

1. `git pull && uv sync`. For Docker, rebuild the image.
2. Migrations run automatically on the next command.
3. If `keywords.yaml` changed upstream, run `actjobs reclassify`. Otherwise jobs are re-scored
   lazily as they are seen again.
