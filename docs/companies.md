# Scraped companies and how

This page lists every source the scraper reads and every company it knows by name, with how each
one is scraped. It is the human-readable view of two config files:

- [`config/settings.toml`](../config/settings.toml): the job boards (`[jobcloud.*]` sections)
- [`config/companies.yaml`](../config/companies.yaml): the company registry and career sites

`tests/test_docs.py` fails if a company in `companies.yaml` is missing here, so update this page
whenever you add a company (see [§5](#5-adding-a-company)).

## 1. Two ways a company gets covered

1. **Its own career site.** Three employers (Swiss Re, Zurich, PartnerRe) have an active
   adapter that reads their career portal directly
   ([§3](#3-companies-with-their-own-career-site-adapter)). This finds postings that never
   appear on job boards. Three more Workday adapters are configured but switched off.
2. **Job boards: jobs.ch and jobup.ch.** Every posting found there is stored, from *any*
   employer, including employers not listed on this page ([§2](#2-job-boards)). The registry in
   [§4](#4-all-companies-in-the-registry) only *recognizes* employers: a job-board posting
   from "Bank Julius Bär & Co. AG" is attributed to Julius Bär through its aliases. That gives
   consistent company names, merges duplicates across sources, and gives insurers a small
   relevance bonus in the classifier.

Alias matching ignores case, accents and legal suffixes (AG, SA, Ltd, Holding, Schweiz, …). A
trailing `*` means "any name starting with this", so `Swiss Life*` also matches
"Swiss Life Asset Managers".

**Not scraped on purpose:** LinkedIn and Indeed (their terms forbid scraping and they block bots),
and career portals that only work with JavaScript (AXA, Swiss Life, Helvetia Baloise, Mobiliar,
Allianz, Generali, the health insurers, …). Those employers post on jobs.ch/jobup.ch, so they are
still covered.

## 2. Job boards

Both boards run on the JobCloud platform and are read by the same adapter
([`sources/jobcloud.py`](../src/actjobs/sources/jobcloud.py)). It parses the public search pages,
because their robots.txt forbids `/api/`. *Category* listings store every posting (useful for
trend analysis). *Keyword* searches are fuzzy, so paging stops at the first page with nothing
promising.

### jobs.ch (German-speaking Switzerland), up to 5 pages per keyword search

| Kind | What | Max pages |
|---|---|---|
| Category | Banking & Versicherungswesen › Aktuariat / Mathematik (hint: actuarial) | 10 |
| Category | Banking & Versicherungswesen › Underwriting / Product Mgmt | 10 |
| Category | Banking & Versicherungswesen › Risk Mgmt / Compliance | 10 |
| Keywords | `aktuar`, `actuary`, `versicherungsmathematik`, `underwriter`, `risk manager`, `risk analyst`, `quantitative analyst`, `ALM`, `solvency`, `IFRS 17`, `rückversicherung`, `pricing versicherung`, `praktikum versicherung`, `graduate insurance` | 5 |

### jobup.ch (French-speaking Switzerland), up to 5 pages per keyword search

| Kind | What | Max pages |
|---|---|---|
| Category | Assurances | 30 |
| Keywords | `actuaire`, `actuariat`, `souscripteur`, `gestion des risques`, `risk manager`, `analyste quantitatif`, `réassurance` | 5 |

## 3. Companies with their own career-site adapter

| Company | Platform and method | Endpoint | How it filters to Switzerland |
|---|---|---|---|
| Swiss Re | SAP SuccessFactors, HTML search pages | `https://careers.swissre.com/search/` | Site facet `optionsFacetsDD_country=CH` |
| Zurich Insurance | SAP SuccessFactors, HTML search pages | `https://www.careers.zurich.com/search/` | Site facet `optionsFacetsDD_country=CH` |
| PartnerRe | SAP SuccessFactors, HTML search pages | `https://careers.partnerre.com/search/` | The facet is ignored by this site, so postings are filtered by location text |
| AIG *(disabled)* | Workday, JSON API | `POST https://aig.wd1.myworkdayjobs.com/wday/cxs/aig/aig/jobs` | Country facet "Switzerland", found automatically |
| Marsh McLennan (incl. Mercer, Oliver Wyman, Guy Carpenter) *(disabled)* | Workday, JSON API | `POST https://marsh.wd1.myworkdayjobs.com/wday/cxs/mmc/MMC/jobs` | Country facet "Switzerland", found automatically |
| Julius Bär *(disabled)* | Workday, JSON API | `POST https://juliusbaer.wd3.myworkdayjobs.com/wday/cxs/juliusbaer/External/jobs` | Country facet "Switzerland", found automatically |

Details of each adapter (pagination, detail pages, how a closed posting is detected) are in
[sources.md §3](sources.md#3-the-adapters).

**Why the Workday adapters are disabled (since 2026-11-27):** Workday's Cloudflare front answers
HTTP 429 to the scraper's Python HTTP client, while `curl` from the same server at the same moment
gets 200. That is a bot filter, not a rate limit, so waiting or spacing requests does not help, and
the project doesn't disguise its client to get past bot protection. AIG, Marsh McLennan and
Julius Bär are still covered through jobs.ch/jobup.ch, but postings that exist only on their
career sites are missed (about 7 relevant jobs in October 2026, mostly Julius Bär). To try again,
set `enabled: true` (or delete the line) in `config/companies.yaml` and run
`actjobs sources check -s company:julius-baer -v`.

## 4. All companies in the registry

All of these are covered through jobs.ch / jobup.ch. Rows marked **Own career site** also have
their own adapter (§3).

### Insurers and reinsurers (24)

| Company | How it is scraped | Names matched on job boards |
|---|---|---|
| Swiss Re *(reinsurer)* | **Own career site (SuccessFactors)** + jobs.ch / jobup.ch | `Swiss Re*`, `Swiss Reinsurance*`, `Schweizerische Rückversicherung*` |
| Zurich Insurance | **Own career site (SuccessFactors)** + jobs.ch / jobup.ch | `Zurich Versicherung*`, `Zürich Versicherung*`, `Zurich Insurance*`, `Zurich Life*`, `Zürich Lebensversicherung*`, `Zurich Invest*`, `Zurich Schweiz`, `Zürich Schweiz` |
| PartnerRe *(reinsurer)* | **Own career site (SuccessFactors)** + jobs.ch / jobup.ch | `PartnerRe*`, `Partner Reinsurance*` |
| AIG | jobs.ch / jobup.ch (Workday adapter disabled) | `AIG*`, `American International Group*` |
| Swiss Life | jobs.ch / jobup.ch | `Swiss Life*`, `Schweizerische Lebensversicherungs- und Rentenanstalt*` |
| AXA Switzerland | jobs.ch / jobup.ch | `AXA*` |
| Allianz Suisse | jobs.ch / jobup.ch | `Allianz*` |
| Helvetia Baloise | jobs.ch / jobup.ch | `Helvetia*`, `Baloise*`, `Basler Versicherung*`, `Bâloise*` |
| Die Mobiliar | jobs.ch / jobup.ch | `Die Mobiliar*`, `Mobiliar*`, `Schweizerische Mobiliar*`, `La Mobilière*`, `La Mobiliare*` |
| Generali Switzerland | jobs.ch / jobup.ch | `Generali*` |
| Vaudoise | jobs.ch / jobup.ch | `Vaudoise*` |
| Pax Versicherungen | jobs.ch / jobup.ch | `Pax, Schweizerische*`, `Pax Versicherung*`, `Pax Schweizerische*` |
| Emmental Versicherung | jobs.ch / jobup.ch | `Emmental Versicherung*` |
| Suva | jobs.ch / jobup.ch | `Suva*`, `Schweizerische Unfallversicherungsanstalt*` |
| Gebäudeversicherung Kanton Zürich | jobs.ch / jobup.ch | `GVZ*`, `Gebäudeversicherung Kanton Zürich*` |
| GVB Gebäudeversicherung Bern | jobs.ch / jobup.ch | `GVB*`, `Gebäudeversicherung Bern*` |
| elipsLife | jobs.ch / jobup.ch | `Elips Life*`, `elipsLife*` |
| SCOR *(reinsurer)* | jobs.ch / jobup.ch | `SCOR*` |
| New Re (Munich Re) *(reinsurer)* | jobs.ch / jobup.ch | `New Reinsurance*`, `New Re*`, `Munich Re*`, `Münchener Rück*` |
| Chubb | jobs.ch / jobup.ch | `Chubb*` |
| Liberty Specialty Markets | jobs.ch / jobup.ch | `Liberty Mutual*`, `Liberty Specialty*` |
| Tokio Marine | jobs.ch / jobup.ch | `Tokio Marine*`, `HCC International*` |
| HDI Global | jobs.ch / jobup.ch | `HDI*` |
| Gen Re *(reinsurer)* | jobs.ch / jobup.ch | `Gen Re*`, `General Reinsurance*` |

### Health insurers (13)

| Company | How it is scraped | Names matched on job boards |
|---|---|---|
| CSS | jobs.ch / jobup.ch | `CSS*` |
| Helsana | jobs.ch / jobup.ch | `Helsana*` |
| SWICA | jobs.ch / jobup.ch | `SWICA*` |
| Sanitas | jobs.ch / jobup.ch | `Sanitas*` |
| Visana | jobs.ch / jobup.ch | `Visana*` |
| Groupe Mutuel | jobs.ch / jobup.ch | `Groupe Mutuel*` |
| CONCORDIA | jobs.ch / jobup.ch | `Concordia Kranken*`, `CONCORDIA Schweizerische*`, `Concordia` |
| Sympany | jobs.ch / jobup.ch | `Sympany*` |
| ÖKK | jobs.ch / jobup.ch | `ÖKK*`, `OKK*`, `OEKK*` |
| KPT | jobs.ch / jobup.ch | `KPT*` |
| Atupri | jobs.ch / jobup.ch | `Atupri*` |
| Assura | jobs.ch / jobup.ch | `Assura*` |
| EGK | jobs.ch / jobup.ch | `EGK*` |

### Pension funds (6)

| Company | How it is scraped | Names matched on job boards |
|---|---|---|
| PUBLICA | jobs.ch / jobup.ch | `PUBLICA*`, `Pensionskasse des Bundes*` |
| BVK | jobs.ch / jobup.ch | `BVK*`, `BVK Personalvorsorge*` |
| Pensionskasse Stadt Zürich | jobs.ch / jobup.ch | `Pensionskasse Stadt Zürich*` |
| Swisscanto Vorsorge | jobs.ch / jobup.ch | `Swisscanto Vorsorge*`, `Swisscanto Sammelstiftung*` |
| ASGA Pensionskasse | jobs.ch / jobup.ch | `ASGA*` |
| Ativa Pensionskassen Management | jobs.ch / jobup.ch | `Ativa*` |

### Actuarial consulting, brokers and audit (15)

| Company | How it is scraped | Names matched on job boards |
|---|---|---|
| Valucor | jobs.ch / jobup.ch | `Valucor*` |
| Libera | jobs.ch / jobup.ch | `Libera AG`, `Libera*` |
| PPCmetrics | jobs.ch / jobup.ch | `PPCmetrics*` |
| Prevanto | jobs.ch / jobup.ch | `Prevanto*` |
| Dr. Wechsler & Partner | jobs.ch / jobup.ch | `Dr. Wechsler*`, `Wechsler & Partner*` |
| c-alm | jobs.ch / jobup.ch | `c-alm*` |
| Allvisa | jobs.ch / jobup.ch | `Allvisa*` |
| Milliman | jobs.ch / jobup.ch | `Milliman*` |
| WTW | jobs.ch / jobup.ch | `WTW*`, `Willis Towers Watson*`, `Towers Watson*` |
| Aon | jobs.ch / jobup.ch | `Aon*` |
| Marsh McLennan | jobs.ch / jobup.ch (Workday adapter disabled) | `Marsh McLennan*`, `Marsh*`, `Mercer*`, `Oliver Wyman*`, `Guy Carpenter*` |
| Deloitte | jobs.ch / jobup.ch | `Deloitte*` |
| PwC | jobs.ch / jobup.ch | `PwC*`, `PricewaterhouseCoopers*` |
| EY | jobs.ch / jobup.ch | `EY*`, `Ernst & Young*` |
| KPMG | jobs.ch / jobup.ch | `KPMG*` |

### Banks (12)

| Company | How it is scraped | Names matched on job boards |
|---|---|---|
| UBS | jobs.ch / jobup.ch | `UBS*` |
| Zürcher Kantonalbank | jobs.ch / jobup.ch | `Zürcher Kantonalbank*`, `ZKB*` |
| Raiffeisen | jobs.ch / jobup.ch | `Raiffeisen*` |
| Julius Bär | jobs.ch / jobup.ch (Workday adapter disabled) | `Julius Bär*`, `Bank Julius Bär*`, `Julius Baer*`, `Bank Julius Baer*` |
| Vontobel | jobs.ch / jobup.ch | `Vontobel*`, `Bank Vontobel*` |
| PostFinance | jobs.ch / jobup.ch | `PostFinance*` |
| Pictet | jobs.ch / jobup.ch | `Pictet*`, `Banque Pictet*` |
| Lombard Odier | jobs.ch / jobup.ch | `Lombard Odier*`, `Banque Lombard Odier*` |
| LGT | jobs.ch / jobup.ch | `LGT*` |
| Basler Kantonalbank | jobs.ch / jobup.ch | `Basler Kantonalbank*` |
| Banque Cantonale Vaudoise | jobs.ch / jobup.ch | `Banque Cantonale Vaudoise*`, `BCV*` |
| Cembra Money Bank | jobs.ch / jobup.ch | `Cembra*` |

### Regulators and public bodies (2)

| Company | How it is scraped | Names matched on job boards |
|---|---|---|
| FINMA | jobs.ch / jobup.ch | `FINMA*`, `Eidgenössische Finanzmarktaufsicht*` |
| Swiss National Bank | jobs.ch / jobup.ch | `Schweizerische Nationalbank*`, `Swiss National Bank*`, `SNB*`, `BNS*` |

## 5. Adding a company

- **Job boards only:** add an entry with `key`, `name`, `sector` and `aliases` to
  `config/companies.yaml`, then add a row to the right table in §4.
- **Its own career site:** if it runs on a supported platform (SuccessFactors, Workday,
  SmartRecruiters, Greenhouse, Lever, or a simple HTML page), add a `careers:` block. Follow
  [sources.md §5](sources.md#5-recipe-adding-an-employer), then add a row to §3 and mark the
  company as "Own career site" in §4.

Run `uv run pytest tests/test_docs.py` to check that this page still lists every company.
