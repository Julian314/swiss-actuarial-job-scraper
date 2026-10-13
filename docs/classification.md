# Classification: relevance, category, seniority

Code: `pipeline/classify.py` (`Classifier`). Rules: `config/keywords.yaml`.
Optional LLM: `pipeline/llm.py`, called from `pipeline/runner.py` `Runner.classify`.

The classifier answers four questions about each posting:

| Question | Output field | Values |
|---|---|---|
| Is it relevant for an actuarial student or graduate? | `relevance_score`, `is_relevant`, `is_borderline` | float; bool; bool |
| What kind of job is it? | `category` | `actuarial`, `underwriting`, `insurance_finance`, `quant_alm`, `risk_management`, `pension`, `data_analytics`, `other` |
| How senior is it? | `seniority` | `intern`, `working_student`, `trainee`, `graduate`, `junior`, `unspecified`, `senior`, `lead` |
| What kind of contract is it? | `employment_type` | `internship`, `working_student`, `trainee`, `temporary`, or `None` |

All of it is deterministic regex matching. Every decision can be explained from `matched_terms`.

## 1. Input and text folding

`ClassifierInput(title, description, sector, category_hint)`:

- `title`: the raw title.
- `description`: plain text, or `None` when the detail page hasn't been fetched yet. Early in
  `_process`, the score is computed from the **title only**.
- `sector`: from the resolved company (`insurance`, `reinsurance`, `consulting`, …) or `None`.
- `category_hint`: set when the posting came from a board listing that is already topical,
  e.g. jobs.ch's "Aktuariat / Mathematik" category (`category_hint = "actuarial"` in `settings.toml`).

The title and description are **folded** before matching (`normalize.fold`): lowercased with
`casefold`, accents removed (ü→u, é→e), Unicode dashes turned into `-`, and whitespace collapsed.
**Write every pattern in accent-free lowercase.** For example, `rueckversicherung|ruckversicherung`
covers both spellings of "Rückversicherung".

## 2. The scoring algorithm

```text
score = title_score + min(desc_score, description_cap) + exclude_penalties
      + category_hint_bonus      (if a hint is present)
      + sector_bonus[sector]     (only if score > 0 at this point)
if vetoed: score = min(score, 0)

is_relevant   = not vetoed and score >= thresholds.relevant          (default 4.0)
is_borderline = not vetoed and borderline_low <= score < relevant    (default 2.0 .. 4.0)
```

Step by step, as `Classifier.classify` implements it:

1. **Title score, computed per category.** Every rule whose `title` weight is greater than 0 is
   matched against the title. Within a category, the **strongest** matching rule counts in full,
   and each additional matching rule in the same category adds `extra_title_match` (0.5). The
   category scores are then summed. A title that matches several weak "risk" rules doesn't add up
   to a high score, but a title that spans two categories (say, underwriting and actuarial) does
   score higher.
2. **Description score.** Every rule whose `desc` weight is greater than 0 and that matches the
   description adds its weight once. The total is capped at `description_cap` (4.0). On its own,
   a description can lift a vague title like "Analyst" into the relevant band, but it can't
   outweigh a clearly irrelevant title.
3. **Exclusions (title only).** Each matching `exclude` rule adds its (negative) `weight`. A rule
   with `veto: true` marks the job as *vetoed*, unless the title also matched a positive rule with
   title weight ≥ `veto_override` (5). That is why "Lernende Aktuariat" survives the
   apprenticeship veto (the actuarial rule has weight 6) while "Kauffrau EFZ" doesn't.
4. **Category-hint bonus.** `category_hint_bonus` (2.0) is added whenever a hint is present.
5. **Sector bonus.** `sector_bonus[sector]` is added only when the score is already positive, so
   an insurer can't make an irrelevant job relevant on its own.
6. **Veto.** A vetoed job's score is clamped to ≤ 0, and it is neither relevant nor borderline.

### Category selection

1. The title category with the highest per-category score.
2. If no title rule matched, the description category with the highest summed weight.
3. If neither matched, the `category_hint`.
4. Otherwise, `other`.

Ties go to the category listed first in `_CAT_PRIORITY`: actuarial, underwriting,
insurance_finance, quant_alm, risk_management, pension, data_analytics, other.

### Seniority (`Classifier.seniority`)

1. Match `seniority.title` patterns against the title. If **any entry level** matches, the first
   one in the order intern → working_student → trainee → graduate → junior wins. That's
   deliberate: a "Junior/Senior Actuary" posting is open to juniors, so it counts as `junior`.
2. Otherwise, if senior or lead matched, the most senior one wins (`lead` beats `senior`).
3. Otherwise, when there is a description: `seniority.description.graduate` patterns
   ("Berufseinsteiger", "0-2 years") are checked first, then `senior` ("mindestens 5 Jahre").
4. Otherwise, `unspecified`.

`unspecified` is treated as potentially entry-level: the default digest filter includes it.

### Employment type (`Classifier.employment_type`)

The first `employment_type` key (in YAML order) with a pattern that matches the title wins.
If none matches, only the `temporary` patterns are checked, and only against the **first 600
characters** of the description, because fixed-term wording far down a posting is usually
boilerplate.

## 3. Worked examples

These numbers are produced by the real `config/keywords.yaml` (version 2):

| Title (+ description) | Sector, hint | Score | Result | Category | Seniority | `matched_terms` |
|---|---|---|---|---|---|---|
| Junior Aktuar (80-100%) | consulting, `actuarial` | 6 + 2 + 0.5 = **8.5** | relevant | actuarial | junior | `title:aktuar`, `hint:actuarial`, `sector:consulting` |
| Pricing Specialist | none | **3.0** | borderline | data_analytics | unspecified | `title:pricing` |
| Pricing Specialist | insurance | 3 + 1 = **4.0** | relevant | data_analytics | unspecified | `title:pricing`, `sector:insurance` |
| Senior Risk Manager Cyber | bank | (4 + 0.5) − 4 = **0.5** | not relevant | risk_management | senior | `title:risk manag`, `title:risk`, `exclude:cyber` |
| Kauffrau EFZ Versicherung | insurance, `actuarial` | vetoed → **0.0** | not relevant | actuarial (from the hint) | unspecified | `exclude:efz`, … |
| Lernende Aktuariat | none | 6 + 0 = **6.0** (the veto is overridden) | relevant | actuarial | unspecified | `title:aktuar`, `exclude:lernende` |
| Analyst + "Solvency (SST) und IFRS 17 mit Python. Berufseinsteiger willkommen." | insurance | 1.5 + 1.5 + 0.5 + 1 = **4.5** | relevant | insurance_finance (from the description) | graduate (from the description) | `desc:solvency`, `desc:ifrs 17`, `desc:python`, `sector:insurance` |

To reproduce a row, or to try a title of your own:

```bash
uv run python -c "
import yaml
from actjobs.pipeline.classify import Classifier, ClassifierInput
c = Classifier(yaml.safe_load(open('config/keywords.yaml')))
print(c.classify(ClassifierInput('Pricing Specialist', None, 'insurance', None)))"
```

## 4. `keywords.yaml` schema

```yaml
version: 2                        # bump on material rule changes
thresholds:
  relevant: 4.0
  borderline_low: 2.0
scoring:
  description_cap: 4.0
  extra_title_match: 0.5
  sector_bonus: {insurance: 1.0, reinsurance: 1.0, health_insurance: 1.0, pension_fund: 1.0, consulting: 0.5}
  category_hint_bonus: 2.0
categories:                       # keys must be Category values
  actuarial:
    - {pattern: '\b(?:aktuar|actuar|attuari)', title: 6, desc: 2}
veto_override: 5
exclude:                          # title only
  - {pattern: '\blehrstelle|\befz\b', veto: true}
  - {pattern: '\bsales\b|\bverkauf', weight: -3}
seniority:
  title: {intern: [...], working_student: [...], trainee: [...], graduate: [...], junior: [...], senior: [...], lead: [...]}
  description: {graduate: [...], senior: [...]}   # only these two levels are consulted
employment_type: {internship: [...], working_student: [...], trainee: [...], temporary: [...]}
```

Notes:

- Patterns are Python `re` syntax, compiled **without flags** and matched with `search`, against
  text that is already folded to lowercase. In YAML, use single quotes so backslashes survive.
- A rule with `title: 0` applies only to descriptions, and one with `desc: 0` only to titles.
- The key of a category, seniority level or employment type must be a valid enum value, or
  `Category(...)` / `Seniority(...)` raises at startup.

## 5. Versioning and reclassification

`Classifier.version` is `v<version>-<first 8 hex chars of the SHA-1 of keywords.yaml>`
(`config.load_config` computes the hash). Each job stores it in `classifier_version`, and each
run records it in `scrape_runs.classifier_version`.

So **any edit** to `keywords.yaml`, even whitespace, changes the version, and that has two effects:

- **Automatically:** during the next run, every *existing* job that is seen again has an outdated
  `classifier_version`, so `_process` re-classifies it.
- **Explicitly:** `actjobs reclassify` re-scores **all** stored jobs immediately, including closed
  ones and jobs no source lists anymore. It reports how many changed. Add `--no-llm` to skip the
  local LLM.

### Tuning workflow

1. Find a misclassified job: `actjobs list --all-levels --borderline`, then `actjobs show <id>`
   (which prints `matched_terms` and the score).
2. Add or adjust a rule in `keywords.yaml`.
3. Add a parametrized case to `tests/test_classify.py` (`RELEVANT` or `NOT_RELEVANT` lists).
4. Run `uv run pytest tests/test_classify.py`, then `uv run actjobs reclassify`.
5. Bump `version:` if the change is material, so the version string stays readable.

## 6. Optional local LLM adjudication

Configured under `[llm]` ([configuration.md](configuration.md#llm-llmsettings)). The flow:

```mermaid
flowchart LR
    A[Rules result] --> B{is_borderline?}
    B -- no --> Z[keep rules result]
    B -- yes --> C{adjudicator configured?}
    C -- no --> Z
    C -- yes --> D{"llm_cache hit?<br/>(fingerprint, model, PROMPT_VERSION)"}
    D -- yes --> F
    D -- no --> E["LocalLLMAdjudicator.adjudicate<br/>(Ollama /api/chat or /v1/chat/completions,<br/>JSON-schema constrained, temperature 0)"]
    E -- "None (error / limit)" --> Z
    E -- verdict --> G[llm_cache_put] --> F
    F{confidence ≥ 0.5?} -- yes --> H["is_relevant = verdict.relevant<br/>category from LLM if rules said other"]
    F -- no --> I[store verdict only]
```

- **Only borderline jobs** are sent, with title, company and the first 4,000 characters of the
  description.
- **Robustness:** the first transport or HTTP error sets `available = False`, so the adjudicator
  stops for the rest of the run. `max_jobs_per_run` (50) caps the calls per run. Output that can't
  be parsed is ignored. Unknown category or seniority values are clamped to `other` and
  `unspecified`.
- **What the LLM changes:** `is_relevant` and, only when the rules said `other`, `category`. The
  seniority in the verdict is stored but **not applied**. A job the LLM rejects stays
  `is_borderline = 1`, so `--borderline` still shows it.
- **Cache invalidation:** changing the model, or `PROMPT_VERSION` in `llm.py`, gives you fresh
  verdicts. Bump `PROMPT_VERSION` whenever you edit `SYSTEM_PROMPT` or `VERDICT_SCHEMA`.
- **Privacy:** the default `base_url` is `localhost`. The project policy is to use local models only.
