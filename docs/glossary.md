# Glossary

## Code and data terms

| Term | Meaning | Where |
|---|---|---|
| **Adapter** | A `Source` subclass that knows how to read one kind of website | `sources/` |
| **Auto company** | A company row created on the fly for an employer name not in the registry. Its key is `auto:<company_key>`, its sector `other`, and `in_registry = 0`. | `Repository.resolve_company` |
| **Borderline** | A job whose score lies in `[borderline_low, relevant)`, by default [2, 4). It is hidden from the digest by default, and the local LLM may settle it. | `Classifier.classify` |
| **Category hint** | A category implied by the listing a posting came from, e.g. jobs.ch "Aktuariat / Mathematik" implies `actuarial`. It adds a score bonus and serves as the fallback category. | `JobCloudSearch.category_hint`, `RawJob.hints` |
| **Channel** | A notification destination key (`markdown`, `discord-webhook`, `discord:<id>`). It records which jobs were already delivered there. | `notifications` table |
| **Classifier version** | `v<keywords version>-<hash of keywords.yaml>`, stored on each job to detect stale classifications | `Classifier.version` |
| **Close candidate** | An active job whose listings on enabled sources have **all** been missing for at least `close_after_missed_runs` healthy runs | `Repository.close_candidates` |
| **Company key** | A normalized company name: folded, with legal suffixes removed (`"Swiss Life AG"` → `swiss life`) | `normalize.company_key` |
| **Digest** | The summary of *new* jobs from one run that pass the output filter, sent to the notifiers | `report.Digest` |
| **Dry run** | A run against an in-memory copy of the DB. Nothing is persisted, and nothing is sent anywhere except the console. | `JobService.repository(dry_run=True)` |
| **Fingerprint** | The cross-source identity of a job: a hash of company key, title key and canton (or city) | `dedupe.fingerprint` |
| **Folding** | Lowercasing, stripping accents, normalizing dashes and collapsing whitespace before any matching | `normalize.fold` |
| **Gazetteer** | The in-memory index of Swiss and Liechtenstein localities and postal codes | `location.Gazetteer` |
| **Healthy run** | A source run with status `ok`. Only these count toward closing jobs. | `SourceStatus.allows_closing` |
| **Job** | One real-world opening, stored as one `jobs` row, possibly listed on several sources | `jobs` table |
| **Listing** | One appearance of a job on one source, identified by `(source, source_job_id)` | `job_sources` table |
| **Listing kind** | `category` (a topical board listing: everything is kept) or `keyword` (a fuzzy search: paging stops early, and unpromising postings are skipped) | `RawJob.hints["listing_kind"]` |
| **Missed run** | A healthy run of a source in which one of its known listings did not appear | `job_sources.missed_runs` |
| **Observation** | The record that a job was seen in a given run | `job_observations` |
| **Output filter** | The `[output]` settings that decide what the digest and default queries show. Storage is unaffected. | `service.output_filter` |
| **Posting** | One item as a source returns it (`RawJob`), before dedupe | `models.RawJob` |
| **Promising** | A new posting whose title score is ≥ `borderline_low`, or that has a category hint. Only promising postings get a detail-page fetch. | `Runner._process` |
| **Registry** | The curated company list in `companies.yaml` | `config.Company` |
| **Reopen** | A closed job that reappears is set back to `active`, and `reopen_count` is incremented. It does not count as a new job. | `Repository.touch_job` |
| **Run** | One execution of the pipeline over all (or selected) sources | `scrape_runs` |
| **Source** | One website being read: `jobs.ch`, `jobup.ch` or `company:<key>` | `sources.base.Source` |
| **Source run** | One source's part of a run, with its own status and counters | `source_runs` |
| **Stale job** | An active job no source has seen for 60 days. It is closed as a safety net. | `Repository.close_stale` |
| **Title key** | A folded, alphanumeric-only title without gender or workload markers | `normalize.title_key` |
| **Veto** | An exclude rule that forces "not relevant" (apprenticeships), unless a strong positive title rule overrides it | `keywords.yaml` `exclude[].veto` |

## Domain terms (Swiss actuarial job market)

| Term | Meaning |
|---|---|
| **Aktuar / Actuaire / Attuario** | Actuary (German / French / Italian) |
| **Aktuar SAV / Actuaire ASA** | A fully qualified actuary of the Swiss Association of Actuaries (SAV/ASA) |
| **ALM** | Asset-liability management |
| **BVG / LPP** | The Swiss occupational pension law (2nd pillar); "berufliche Vorsorge" / "prévoyance professionnelle" |
| **Pensionskasse / caisse de pension** | Pension fund |
| **Pensionsversicherungsexperte** | A certified pension actuary (an expert for occupational pensions) |
| **Pensum / workload** | The employment percentage, e.g. 80–100 % |
| **SST** | Swiss Solvency Test, FINMA's risk-based capital regime |
| **IFRS 17** | The international accounting standard for insurance contracts |
| **MCEV** | Market-consistent embedded value |
| **IBNR, chain ladder, Bornhuetter-Ferguson** | Reserving terms and methods |
| **Underwriting / Souscription** | Risk selection and pricing of insurance contracts. *Treaty* and *facultative* are reinsurance forms. |
| **Nat Cat** | Natural-catastrophe modelling |
| **Lehrstelle / EFZ / CFC** | An apprenticeship and its federal certificate. These are vetoed because they target school leavers. |
| **Werkstudent / étudiant** | A working student, part-time during studies |
| **Berufseinsteiger / jeune diplômé** | A career starter or recent graduate |
| **Kanton** | One of the 26 Swiss cantons, stored as a two-letter code (ZH, GE, BS, …) |
| **FINMA** | The Swiss Financial Market Supervisory Authority, the regulator |
