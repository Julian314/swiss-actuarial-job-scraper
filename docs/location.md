# Location resolution: is this posting in Switzerland?

Code: `pipeline/location.py`. Data: `src/actjobs/data/ch_localities.csv`.
Tests: `tests/test_location.py`. The parametrized case list there is the best quick reference.

The scraper should only store Swiss jobs, but the sources disagree on how to say where a job is.
Some give ISO country codes, some give "Zurich, Zurich, CH", "8002 Zürich", "Genève" or
"Remote – Switzerland", and some give nothing at all. US towns called Geneva and German towns
next to Basel make naive matching fail. This module turns all of those into a `ResolvedLocation`:

```python
@dataclass
class ResolvedLocation:
    is_swiss: bool | None  # None = could not tell
    country: str | None = None  # ISO alpha-2, when known
    canton: str | None = None  # two-letter code, e.g. "ZH"
    city: str | None = None  # official locality name, e.g. "Zürich"
    postal_code: str | None = None
    remote: bool = False
```

## 1. Entry point: `resolve_location(job, default_country=None, include_liechtenstein=False)`

```mermaid
flowchart TD
    A[RawJob] --> B["structured locations<br/>job.locations → _from_structured each"]
    A --> C["free text<br/>job.location_text split into segments → resolve_segment each"]
    B & C --> R[list of results]
    R --> D{any is_swiss = True?}
    D -- yes --> E["return the most specific Swiss hit<br/>(has city, then has canton); remote = any(remote)"]
    D -- no --> F{"any country = LI<br/>and include_liechtenstein?"}
    F -- yes --> G[return it with is_swiss = True]
    F -- no --> H{any is_swiss = False?}
    H -- yes --> I[return the first foreign result]
    H -- no --> J{default_country == CH?}
    J -- yes --> K["is_swiss = True, canton unknown"]
    J -- no --> L[is_swiss = None]
```

Key rules:

- **Any Swiss location wins.** "Zurich; London; New York" is Swiss. Multi-location postings
  count if Switzerland is one of the locations.
- **`default_country="CH"` applies only when nothing is known.** Swiss-only boards (jobs.ch, jobup.ch,
  SmartRecruiters filtered to `country=ch`, and any company source with `swiss_only: true`) set it
  on the `Source` class. A posting with no readable location is then assumed to be Swiss. A
  posting that resolves to an explicitly foreign place is still rejected.
- The runner treats `is_swiss = None` the **same as foreign** (`Runner._process`). On a global
  career site with no default country, a posting whose location can't be read is dropped.

Free text is split into segments on `;`, `|`, newlines, `/` (except in "Biel/Bienne"), and the
words `und`, `et`, `and`.

## 2. Structured locations: `_from_structured(RawLocation)`

1. Normalize the country: `CHE` and `SWITZERLAND` become `CH`.
2. Clean the city with `clean_city`, which strips noise such as `CH - Zürich`, `Zurich, CH-ZH` or
   `Buchs 1` and maps the result to the official locality name when the gazetteer knows it.
3. Normalize the canton: a code like `ZH` is kept as is, and a name like `Zürich` or `Vaud` is
   mapped through `CANTONS`.
4. Decide:
   - Country present and not `CH`: **foreign**, with that country.
   - Country `CH`: **Swiss**. If the canton is missing, it is looked up from the city.
   - No country, but a valid canton code: **Swiss**.
   - No country, but a postal code or city: delegate to `resolve_segment("<postal> <city>")`.
   - Nothing usable: no result.

## 3. Free-text segments: `resolve_segment(text)`

The checks run **in this order**, and the first one that matches decides. The order matters:
foreign look-alikes are rejected *before* the gazetteer has a chance to match them.

| # | Check | Example → result |
|---|---|---|
| 0 | Fold the text, and note whether it contains a remote word (`remote`, `home office`, `teletravail`, `hybrid`, …) | |
| 1 | Liechtenstein town, trailing `LI`, or the word "liechtenstein" | `Schaan` → foreign, `LI` |
| 2 | A known **border town** (`BORDER_TOWNS`) | `Weil am Rhein`, `Saint-Louis`, `Konstanz` → foreign |
| 3 | A **US state suffix** (`, IL`, `, NC`, optionally followed by `, USA`) | `Geneva, IL` → foreign, `US` |
| 4 | A **postal code plus locality** that agree in the gazetteer (`_same_place` compares the first 3–5 letters, treating umlauts loosely) | `8002 Zürich` → ZH, `CH-1003 Lausanne` → VD |
| 5 | A foreign country or city word (`FOREIGN_COUNTRIES`) or a trailing non-CH country code, **and** no explicit Swiss word | `Munich, Germany`, `1010 Wien` → foreign |
| 6 | Comma-separated parts, each tried in full and then by shorter word prefixes, against: (a) the gazetteer and exonyms, (b) canton names, (c) a canton code, when there are several parts | `Genève` → GE, `Aesch BL` → BL, `Zurich, Zurich, CH` → ZH |
| 7 | An explicit Swiss word (`switzerland`, `schweiz`, `suisse`, …) or a trailing `CH`/`CHE` | `Remote - Switzerland` → Swiss, canton unknown |
| 8 | Otherwise unknown | `Region Zentralschweiz` → `None` |

Note on step 4: `1010 Wien` does not match, because 1010 is a Lausanne postal code and "Wien"
is not Lausanne. Step 5 then rejects it.

## 4. The gazetteer

`Gazetteer` is built once per process, lazily (`gazetteer()` is wrapped in `lru_cache`), from
`ch_localities.csv`:

| Column | Example | Use |
|---|---|---|
| `postal_code` | `8002` | `by_postal` index for step 4 |
| `locality` | `Zürich` | name index and display name |
| `municipality` | `Zürich` | also indexed, so a municipality name matches its localities |
| `canton` | `ZH` | result canton |
| `country` | `CH` (5,694 rows) / `LI` (20 rows) | Liechtenstein localities are in the file so they can be recognized and rejected |
| `language` | `de`/`fr`/`it`/`rm`/`multiple` | not used at present |

The source is the swisstopo official directory of localities and postal codes. To refresh it,
download the current CSV from swisstopo, map it to these six columns, and run
`tests/test_location.py`.

Name lookup (`Gazetteer.lookup_name`) works like this:

1. `EXONYMS` comes first. It holds foreign-language names (Genf/Geneva/Ginevra → Genève, Bâle → Basel,
   Zurigo → Zürich), plus **pins** for big cities whose name also exists as a small locality in
   another canton (e.g. `basel` → BS, `bern` → BE).
2. Then the `by_name` index, which holds folded names plus an `ae`/`oe`/`ue` spelling variant. A
   canton is returned only when every Swiss locality with that name lies in the same canton.
   Otherwise the canton is `None` and the city is still returned.

## 5. Liechtenstein

Liechtenstein postings are **excluded by default**. Liechtenstein uses Swiss postal codes and
appears on Swiss boards, but it is a different labour market. Set
`[general] include_liechtenstein = true` to keep them. They are then stored with `is_swiss = True`,
`country = "LI"` and no canton.

## 6. Extending

| You see | Fix |
|---|---|
| A Swiss city spelled in a way that isn't recognized ("Zuerich-Oerlikon") | Add it to `EXONYMS` as `(display name, canton)`. |
| A big city getting the wrong canton | Pin it in `EXONYMS`. |
| A cross-border town being accepted as Swiss | Add it to `BORDER_TOWNS`. |
| A foreign country or city leaking through | Add it to `FOREIGN_COUNTRIES`. |
| A new remote or hybrid phrase | Add it to `REMOTE_WORDS`. |

Always add a case to the `test_resolve_segment` parametrization at the same time.
