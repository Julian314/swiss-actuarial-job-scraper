"""Decide whether a posting is located in Switzerland and map it to a canton.

Resolution order:
1. Structured locations with a country code (most reliable). Any CH location wins.
2. Free-text location, split into segments ("Zurich, Switzerland; London, UK").
   A segment is Swiss if it names Switzerland, a Swiss postal code + locality,
   a Swiss locality/exonym, or a canton; it is foreign if it names another country,
   a known border town, or a US-state suffix.
3. Otherwise unknown (None); the caller applies the source's default country.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

from actjobs.models import RawJob, RawLocation, ResolvedLocation
from actjobs.pipeline.normalize import fold

CANTONS: dict[str, list[str]] = {
    "AG": ["aargau", "argovie", "argovia"],
    "AI": ["appenzell innerrhoden", "appenzell rhodes-interieures", "appenzello interno"],
    "AR": ["appenzell ausserrhoden", "appenzell rhodes-exterieures", "appenzello esterno"],
    "BE": ["bern", "berne", "berna"],
    "BL": ["basel-landschaft", "basel-land", "baselland", "bale-campagne", "basilea campagna"],
    "BS": ["basel-stadt", "bale-ville", "basilea citta"],
    "FR": ["freiburg", "fribourg", "friburgo"],
    "GE": ["genf", "geneve", "geneva", "ginevra"],
    "GL": ["glarus", "glaris", "glarona"],
    "GR": ["graubunden", "graubuenden", "grisons", "grigioni"],
    "JU": ["jura", "giura"],
    "LU": ["luzern", "lucerne", "lucerna"],
    "NE": ["neuenburg", "neuchatel"],
    "NW": ["nidwalden", "nidwald", "nidvaldo"],
    "OW": ["obwalden", "obwald", "obvaldo"],
    "SG": ["st. gallen", "st gallen", "sankt gallen", "saint-gall", "san gallo"],
    "SH": ["schaffhausen", "schaffhouse", "sciaffusa"],
    "SO": ["solothurn", "soleure", "soletta"],
    "SZ": ["schwyz", "schwytz", "svitto"],
    "TG": ["thurgau", "thurgovie", "turgovia"],
    "TI": ["tessin", "ticino"],
    "UR": ["uri"],
    "VD": ["waadt", "vaud"],
    "VS": ["wallis", "valais", "vallese"],
    "ZG": ["zug", "zoug", "zugo"],
    "ZH": ["zurich", "zuerich", "zurigo"],
}

# Exonyms / spellings of Swiss cities that the official locality list (local names only) lacks.
EXONYMS: dict[str, tuple[str, str]] = {
    "zurich": ("Zürich", "ZH"), "zuerich": ("Zürich", "ZH"), "zurigo": ("Zürich", "ZH"),
    "geneva": ("Genève", "GE"), "genf": ("Genève", "GE"), "ginevra": ("Genève", "GE"),
    "geneve": ("Genève", "GE"),
    "berne": ("Bern", "BE"), "berna": ("Bern", "BE"),
    "basle": ("Basel", "BS"), "bale": ("Basel", "BS"), "basilea": ("Basel", "BS"),
    "lucerne": ("Luzern", "LU"), "lucerna": ("Luzern", "LU"),
    "neuenburg": ("Neuchâtel", "NE"),
    "freiburg im uechtland": ("Fribourg", "FR"),
    "sitten": ("Sion", "VS"),
    "bienne": ("Biel/Bienne", "BE"), "biel": ("Biel/Bienne", "BE"), "biel/bienne": ("Biel/Bienne", "BE"),
    "st. gallen": ("St. Gallen", "SG"), "st gallen": ("St. Gallen", "SG"),
    "saint-gall": ("St. Gallen", "SG"), "san gallo": ("St. Gallen", "SG"),
    "coire": ("Chur", "GR"), "coira": ("Chur", "GR"),
    "soleure": ("Solothurn", "SO"), "schaffhouse": ("Schaffhausen", "SH"),
    "zoug": ("Zug", "ZG"), "zugo": ("Zug", "ZG"),
    "losanna": ("Lausanne", "VD"),
    "lugano": ("Lugano", "TI"), "bellinzone": ("Bellinzona", "TI"),
    "winterthour": ("Winterthur", "ZH"),
    "glattbrugg": ("Glattbrugg", "ZH"), "wallisellen": ("Wallisellen", "ZH"),
    # Pin big cities whose name also appears as a locality in other cantons.
    "basel": ("Basel", "BS"), "bern": ("Bern", "BE"), "lausanne": ("Lausanne", "VD"),
    "luzern": ("Luzern", "LU"), "winterthur": ("Winterthur", "ZH"), "zug": ("Zug", "ZG"),
    "aarau": ("Aarau", "AG"), "baden": ("Baden", "AG"), "olten": ("Olten", "SO"),
    "fribourg": ("Fribourg", "FR"), "neuchatel": ("Neuchâtel", "NE"), "sion": ("Sion", "VS"),
    "chur": ("Chur", "GR"), "solothurn": ("Solothurn", "SO"), "thun": ("Thun", "BE"),
    "schaffhausen": ("Schaffhausen", "SH"), "nyon": ("Nyon", "VD"), "vevey": ("Vevey", "VD"),
    "bellinzona": ("Bellinzona", "TI"), "locarno": ("Locarno", "TI"),
}  # fmt: skip

SWISS_WORDS = ("switzerland", "schweiz", "suisse", "svizzera", "svizra", "swiss", "helvetia")
FOREIGN_COUNTRIES = (
    "germany", "deutschland", "allemagne", "germania", "france", "frankreich", "francia",
    "italy", "italien", "italie", "italia", "austria", "osterreich", "oesterreich", "autriche",
    "liechtenstein", "united kingdom", "england", "london", "uk", "great britain",
    "united states", "usa", "u.s.", "canada", "ireland", "spain", "spanien", "espagne",
    "netherlands", "niederlande", "belgium", "luxembourg", "luxemburg", "poland", "polen",
    "portugal", "czech", "slovakia", "hungary", "romania", "india", "singapore", "hong kong",
    "china", "japan", "australia", "brazil", "mexico", "south africa", "bermuda",
    "munich", "munchen", "frankfurt", "paris", "milan", "milano", "vienna", "wien",
    "madrid", "dublin", "amsterdam", "new york", "toronto", "krakow", "bratislava",
)  # fmt: skip
# Towns just across the border that commonly show up in Basel/Geneva/Constance job ads.
BORDER_TOWNS = (
    "weil am rhein", "lorrach", "loerrach", "saint-louis", "st-louis", "st. louis", "huningue",
    "konstanz", "constance", "annemasse", "ferney-voltaire", "saint-genis-pouilly",
    "thonon", "evian", "como", "varese", "campione", "bregenz", "feldkirch",
    "waldshut", "jestetten", "grenzach", "bad sackingen",
)  # fmt: skip
LIECHTENSTEIN_TOWNS = (
    "vaduz", "schaan", "balzers", "triesen", "triesenberg", "eschen", "mauren", "ruggell",
    "gamprin", "schellenberg", "planken", "bendern", "nendeln", "schaanwald",
)  # fmt: skip
US_STATE_SUFFIX = re.compile(
    r",\s*(?:al|ak|az|ar|ca|co|ct|de|fl|ga|hi|id|il|in|ia|ks|ky|la|me|md|ma|mi|mn|ms|mo|mt|ne|"
    r"nv|nh|nj|nm|ny|nc|nd|oh|ok|or|pa|ri|sc|sd|tn|tx|ut|vt|va|wa|wv|wi|wy)\b(?:\s*,\s*(?:us|usa))?$"
)
REMOTE_WORDS = ("remote", "home office", "homeoffice", "teletravail", "telelavoro", "hybrid")
_SEGMENT_SPLIT = re.compile(r"\s*(?:;|\||\n|/(?!bienne)|\bund\b|\bet\b|\band\b)\s*")


@dataclass(frozen=True, slots=True)
class _Locality:
    """One row of the gazetteer CSV."""

    name: str
    canton: str
    country: str


class Gazetteer:
    """In-memory index of ``data/ch_localities.csv`` (Swiss + Liechtenstein localities).

    Attributes:
        by_postal: Postal code → localities with that code.
        by_name: Folded locality/municipality name (plus ``ae/oe/ue`` variants) →
            {(canton, country)}.
        display: Folded name → official spelling.
        canton_names: Folded canton name in any national language → canton code.
    """

    def __init__(self) -> None:
        self.by_postal: dict[str, list[_Locality]] = {}
        self.by_name: dict[str, set[tuple[str, str]]] = {}  # folded name -> {(canton, country)}
        self.display: dict[str, str] = {}
        with (
            resources.files("actjobs.data")
            .joinpath("ch_localities.csv")
            .open(encoding="utf-8") as f
        ):
            for row in csv.DictReader(f):
                loc = _Locality(row["locality"], row["canton"], row["country"])
                self.by_postal.setdefault(row["postal_code"], []).append(loc)
                for name in {row["locality"], row["municipality"]}:
                    key = fold(name)
                    self.by_name.setdefault(key, set()).add((row["canton"], row["country"]))
                    self.display.setdefault(key, name)
                    # "Zürich" → also "zuerich" spelling
                    alt = fold(name.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue"))
                    if alt != key:
                        self.by_name.setdefault(alt, set()).add((row["canton"], row["country"]))
                        self.display.setdefault(alt, name)
        self.canton_names: dict[str, str] = {}
        for code, names in CANTONS.items():
            for n in names:
                self.canton_names[n] = code

    def lookup_name(self, folded: str) -> tuple[str | None, str | None, str | None]:
        """Return (display_name, canton, country) for a folded locality name, or Nones."""
        if folded in EXONYMS:
            name, canton = EXONYMS[folded]
            return name, canton, "CH"
        hits = self.by_name.get(folded)
        if not hits:
            return None, None, None
        countries = {c for _, c in hits}
        country = countries.pop() if len(countries) == 1 else "CH"
        cantons = {k for k, c in hits if c == "CH" and k}
        canton = cantons.pop() if len(cantons) == 1 else None
        return self.display.get(folded, folded), canton, country


@lru_cache(maxsize=1)
def gazetteer() -> Gazetteer:
    """The process-wide gazetteer, loaded on first use."""
    return Gazetteer()


def _umlaut_key(name: str) -> str:
    t = fold(name)
    for a, b in (("ae", "a"), ("oe", "o"), ("ue", "u")):
        t = t.replace(a, b)
    return re.sub(r"[^a-z]", "", t)


def _same_place(official: str, mentioned: str) -> bool:
    """Loose name match: the first 3-5 letters agree, ignoring umlaut spelling."""
    a, b = _umlaut_key(official), _umlaut_key(mentioned)
    n = min(len(a), len(b), 5)
    return n >= 3 and a[:n] == b[:n]


def _contains_word(text: str, words: tuple[str, ...]) -> str | None:
    for w in words:
        if re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", text):
            return w
    return None


def resolve_segment(segment: str) -> ResolvedLocation:
    """Resolve one free-text location fragment like 'Zurich, ZH, CH' or '8002 Zürich'."""
    g = gazetteer()
    raw = segment.strip()
    t = fold(raw)
    if not t:
        return ResolvedLocation(is_swiss=None)
    remote = _contains_word(t, REMOTE_WORDS) is not None

    # Explicit country code at the end: "Zurich, Zurich, CH" / "Zürich, CHE"
    m = re.search(r"(?:^|[,\s])(ch|che|li|de|fr|it|at|us|gb|uk)$", t)
    trailing_cc = m.group(1) if m else None

    if _contains_word(t, LIECHTENSTEIN_TOWNS) or trailing_cc == "li" or "liechtenstein" in t:
        return ResolvedLocation(is_swiss=False, country="LI", remote=remote)
    if _contains_word(t, BORDER_TOWNS):
        return ResolvedLocation(is_swiss=False, remote=remote)
    if US_STATE_SUFFIX.search(t):
        return ResolvedLocation(is_swiss=False, country="US", remote=remote)

    # Postal code + locality: "8002 Zürich", "CH-1003 Lausanne"
    pm = re.search(r"(?:ch-?\s*)?\b([1-9]\d{3})\b\s+([a-z][a-z .'-]+)", t)
    if pm and pm.group(1) in g.by_postal:
        locs = g.by_postal[pm.group(1)]
        loc_name = pm.group(2).strip()
        best = next((lc for lc in locs if _same_place(lc.name, loc_name)), None)
        if best:
            return ResolvedLocation(
                is_swiss=best.country == "CH",
                country=best.country,
                canton=best.canton or None,
                city=best.name,
                postal_code=pm.group(1),
                remote=remote,
            )

    explicit_swiss = _contains_word(t, SWISS_WORDS) is not None or trailing_cc in ("ch", "che")
    foreign = _contains_word(t, FOREIGN_COUNTRIES) or (
        trailing_cc if trailing_cc not in (None, "ch", "che") else None
    )
    if foreign and not explicit_swiss:
        return ResolvedLocation(is_swiss=False, remote=remote)

    # Try comma-separated parts and progressively shorter prefixes of each part.
    parts = [re.sub(r"(?:\bch-?\s*)?\b\d{4,5}\b", " ", p) for p in re.split(r"[,(]", t)]
    parts = [" ".join(p.split()).strip(" .-()") for p in parts]
    parts = [p for p in parts if p]
    for part in parts:
        candidates = [part]
        words = part.split()
        candidates += [" ".join(words[:n]) for n in range(len(words) - 1, 0, -1)]
        for cand in candidates:
            if cand in SWISS_WORDS or cand in ("ch", "che"):
                continue
            name, canton, country = g.lookup_name(cand)
            if name:
                if country == "LI":
                    return ResolvedLocation(is_swiss=False, country="LI", remote=remote)
                return ResolvedLocation(
                    is_swiss=True, country="CH", canton=canton, city=name, remote=remote
                )
            if cand in g.canton_names:
                return ResolvedLocation(
                    is_swiss=True, country="CH", canton=g.canton_names[cand], remote=remote
                )
            if cand.upper() in CANTONS and len(parts) > 1:
                return ResolvedLocation(
                    is_swiss=True, country="CH", canton=cand.upper(), remote=remote
                )

    if explicit_swiss:
        return ResolvedLocation(is_swiss=True, country="CH", remote=remote)
    return ResolvedLocation(is_swiss=None, remote=remote)


_CITY_NOISE = re.compile(r"^\s*ch\s*-\s*|,?\s*\bch(?:-[a-z]{2})?\s*$|\s+\d{1,2}\s*$", re.I)


def clean_city(city: str | None) -> str | None:
    """'CH - Zürich' / 'Zurich, CH-ZH' / 'Buchs 1' -> official locality name when known."""
    if not city:
        return None
    raw = _CITY_NOISE.sub("", city.strip()).strip(" ,-") or city.strip()
    name, _, _ = gazetteer().lookup_name(fold(raw))
    return name or raw


def _from_structured(loc: RawLocation) -> ResolvedLocation | None:
    """Resolve a source's structured location; None if it carries nothing usable."""
    country = (loc.country or "").upper() or None
    if country in ("CHE", "SWITZERLAND"):
        country = "CH"
    city = clean_city(loc.city)
    canton = (loc.canton or "").upper() or None
    if canton and canton not in CANTONS:
        canton = gazetteer().canton_names.get(fold(canton))
    if country and country != "CH":
        return ResolvedLocation(is_swiss=False, country=country, city=city)
    if not country:
        if canton in CANTONS:
            if city:
                name, _, _ = gazetteer().lookup_name(fold(city))
                city = name or city
            return ResolvedLocation(
                is_swiss=True, country="CH", canton=canton, city=city, postal_code=loc.postal_code
            )
        if loc.postal_code or city:
            text = f"{loc.postal_code or ''} {city or ''}".strip()
            r = resolve_segment(text)
            if r.is_swiss is not None:
                if canton and not r.canton:
                    r.canton = canton
                return r
        return None
    if city and not canton:
        _, canton, _ = gazetteer().lookup_name(fold(city))
    return ResolvedLocation(
        is_swiss=True, country="CH", canton=canton, city=city, postal_code=loc.postal_code
    )


def resolve_location(
    job: RawJob, *, default_country: str | None = None, include_liechtenstein: bool = False
) -> ResolvedLocation:
    """Resolve a job's location from its structured locations and location text.

    Args:
        job: The posting.
        default_country: ``"CH"`` for Swiss-only sources: if nothing is known, assume Swiss.
        include_liechtenstein: Count Liechtenstein locations as Swiss.

    Returns:
        The most specific Swiss location if any location is Swiss; else a foreign result if
        any is explicitly foreign; else Swiss (with ``default_country="CH"``) or unknown
        (``is_swiss=None``), which the runner treats as foreign.
    """
    results: list[ResolvedLocation] = []
    for loc in job.locations:
        r = _from_structured(loc)
        if r:
            results.append(r)
    if job.location_text:
        segments = [s for s in _SEGMENT_SPLIT.split(job.location_text) if s and s.strip()]
        results.extend(resolve_segment(s) for s in segments)
        if not segments:
            results.append(resolve_segment(job.location_text))

    swiss = [r for r in results if r.is_swiss]
    if swiss:
        # Prefer the most specific Swiss hit.
        swiss.sort(key=lambda r: (r.city is None, r.canton is None))
        best = swiss[0]
        best.remote = best.remote or any(r.remote for r in results)
        return best
    li = [r for r in results if r.country == "LI"]
    if li and include_liechtenstein:
        r = li[0]
        r.is_swiss = True
        return r
    if any(r.is_swiss is False for r in results):
        return next(r for r in results if r.is_swiss is False)
    remote = any(r.remote for r in results)
    if default_country == "CH":
        return ResolvedLocation(is_swiss=True, country="CH", remote=remote)
    return ResolvedLocation(is_swiss=None, remote=remote)
