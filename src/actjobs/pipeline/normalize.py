"""Text normalization helpers: titles, workloads, salaries, HTML, dates, company names."""

from __future__ import annotations

import html
import re
import unicodedata
from datetime import UTC, date, datetime, timedelta

from selectolax.lexbor import LexborHTMLParser as HTMLParser

_DASHES = "‐‑‒–—―−"
_DASH_RE = re.compile(f"[{_DASHES}]")

# Gender / inclusivity markers: (m/w/d), (w/m/d), (h/f), (f/h/x), (m/f/x/d), (a), (all genders) ...
_GENDER_RE = re.compile(
    r"""
    [\(\[]\s*(?:[mwfdhxa*]{1,3}\s*[/|,]\s*){1,4}[mwfdhxa*]{1,3}\s*[\)\]]   # (m/w/d) (h/f)
    | [\(\[]\s*(?:a|all\s+genders?|alle|tous\s+genres|m\s*w\s*d)\s*[\)\]]      # (a) (all genders)
    | \s[-–]\s*all\s+genders?\b
    | \b[mwfhdx](?:\s*/\s*[mwfhdx]){2,3}\b                                     # m/w/d, m/f/x/d bare
    """,
    re.IGNORECASE | re.VERBOSE,
)
# German/French gendered suffixes: Aktuar/in, Aktuar:in, Aktuar*in, Aktuar_in, Analyst(in), actuaire·s
_GENDER_SUFFIX_RE = re.compile(
    r"(?<=\w)(?:/|:|\*|_|·)(?:in|innen|e|ne|rice|euse)\b|\((?:in|e)\)", re.I
)
_WL = r"(?:pensum\s*)?(?:\d{1,3}\s*%?\s*(?:-|–|bis|à|a|to)\s*\d{1,3}\s*%|\d{1,3}\s*%)"
_WORKLOAD_FRAGMENT_RE = re.compile(
    rf"[\[\(]\s*{_WL}\s*[\]\)]"  # (80-100%) [80–100 %]: drop the brackets too
    rf"|[,–-]?\s*{_WL}",  # ", 80-100%" / "- 100%": leave surrounding brackets alone
    re.IGNORECASE,
)
_WS_RE = re.compile(r"\s+")


def strip_accents(text: str) -> str:
    """Remove combining marks: 'Zürich' → 'Zurich', 'Genève' → 'Geneve'."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def fold(text: str) -> str:
    """Lowercase, accent-free, dash-normalized, single-spaced text used for matching."""
    text = _DASH_RE.sub("-", text)
    text = strip_accents(text).casefold()
    return _WS_RE.sub(" ", text).strip()


def clean_title(title: str) -> str:
    """Human-readable title without gender markers or workload percentages."""
    t = html.unescape(title)
    t = _DASH_RE.sub("-", t)
    t = _GENDER_RE.sub(" ", t)
    t = _GENDER_SUFFIX_RE.sub("", t)
    t = _WORKLOAD_FRAGMENT_RE.sub(" ", t)
    # Separators orphaned by the removals: "(Hybrid, ; )" -> "(Hybrid)"
    t = re.sub(r"\s*[,;]\s*(?=[,;\)\]])", "", t)
    t = re.sub(r"([\(\[])\s*[,;]\s*", r"\1", t)
    t = re.sub(r"[\[\(]\s*[\]\)]", " ", t)  # empty brackets left behind
    t = _WS_RE.sub(" ", t)
    t = re.sub(r"([\(\[])\s+|\s+([\)\]])", r"\1\2", t).strip(" -,;|/")
    return t or title.strip()


def title_key(title: str) -> str:
    """Aggressively normalized title used for cross-source deduplication."""
    t = fold(clean_title(title))
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return _WS_RE.sub(" ", t).strip()


_WORKLOAD_RANGE_RE = re.compile(
    r"(\d{1,3})\s*%?\s*(?:-|bis|à|a|to|/)\s*(\d{1,3})\s*%", re.IGNORECASE
)
_WORKLOAD_SINGLE_RE = re.compile(r"(?<![\d.,'])(\d{1,3})\s*%")


def parse_workload(text: str | None) -> tuple[int | None, int | None]:
    """Extract a Swiss-style workload (Pensum) like '80-100%' → (80, 100)."""
    if not text:
        return None, None
    t = _DASH_RE.sub("-", text)
    m = _WORKLOAD_RANGE_RE.search(t)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        if 0 < lo <= hi <= 100:
            return lo, hi
    for m in _WORKLOAD_SINGLE_RE.finditer(t):
        v = int(m.group(1))
        if 10 <= v <= 100:
            return v, v
    return None, None


_SALARY_RE = re.compile(
    r"(?:CHF|Fr\.|SFr\.?)\s*(\d{1,3}(?:['’ .,]?\d{3})*(?:\s*[kK])?)"
    r"(?:\s*(?:-|bis|à|to)\s*(?:CHF\s*)?(\d{1,3}(?:['’ .,]?\d{3})*(?:\s*[kK])?))?",
)


def _money(s: str) -> int:
    """Parse a money amount: 95'000 → 95000, 120k → 120000."""
    s = s.strip()
    mult = 1000 if s[-1:] in "kK" else 1
    digits = re.sub(r"[^\d]", "", s)
    return int(digits) * mult if digits else 0


def parse_salary(text: str | None) -> tuple[int | None, int | None, str | None]:
    """Extract a CHF salary range. Returns (min, max, period) where period is 'year'/'month'."""
    if not text:
        return None, None, None
    t = _DASH_RE.sub("-", text)
    for m in _SALARY_RE.finditer(t):
        lo = _money(m.group(1))
        hi = _money(m.group(2)) if m.group(2) else lo
        if lo <= 0:
            continue
        lo, hi = min(lo, hi), max(lo, hi)
        context = fold(t[max(0, m.start() - 40) : m.end() + 40])
        if lo >= 20_000:
            return lo, hi, "year"
        if 2_000 <= lo < 20_000 and re.search(r"monat|mois|month|mese|/\s*m\b", context):
            return lo, hi, "month"
        if 2_000 <= lo < 20_000 and re.search(r"stunde|heure|hour|ora|/\s*h\b", context):
            continue  # hourly rates are ignored
    return None, None, None


_BLOCK_TAGS = ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "ul")


def html_to_text(markup: str | None) -> str:
    """Convert HTML to readable plain text, keeping paragraph/list breaks."""
    if not markup:
        return ""
    if "<" not in markup:
        return _tidy(html.unescape(markup))
    tree = HTMLParser(markup)
    for tag in ("script", "style", "noscript"):
        for node in tree.css(tag):
            node.decompose()
    for tag in _BLOCK_TAGS:
        for node in tree.css(tag):
            if tag == "li":
                node.insert_before("\n• ")
            else:
                node.insert_before("\n")
    root = tree.body or tree.root
    text = root.text(separator="", deep=True) if root else ""
    return _tidy(html.unescape(text))


def _tidy(text: str) -> str:
    """Collapse whitespace per line and keep at most one blank line between blocks."""
    lines = [_WS_RE.sub(" ", line).strip() for line in text.replace("\r", "").split("\n")]
    out: list[str] = []
    for line in lines:
        if line in ("", "•"):
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(line)
    return "\n".join(out).strip()


def parse_iso_datetime(value: str | None) -> datetime | None:
    """Parse an ISO date or datetime (``Z`` allowed) to aware UTC; naive values are UTC."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = date.fromisoformat(value[:10])
        except ValueError:
            return None
        dt = datetime(d.year, d.month, d.day)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


_MONTHS = {
    # en
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
    "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
    # de
    "januar": 1, "februar": 2, "marz": 3, "mai": 5, "juni": 6, "juli": 7, "okt": 10, "dez": 12,
    # fr
    "janv": 1, "fevr": 2, "fev": 2, "mars": 3, "avr": 4, "juin": 6, "juil": 7, "aout": 8,
    "oct.": 10, "nov.": 11, "dec.": 12,
    # it
    "gen": 1, "mag": 5, "giu": 6, "lug": 7, "ago": 8, "set": 9, "ott": 10, "dic": 12,
}  # fmt: skip


def parse_human_date(value: str | None) -> datetime | None:
    """Parse dates like '26 Sept 2026', '3. Okt. 2026', '12 févr. 2026', '2026-10-03'."""
    if not value:
        return None
    iso = parse_iso_datetime(value.strip())
    if iso and re.match(r"\d{4}-\d{2}-\d{2}", value.strip()):
        return iso
    t = fold(value).replace(",", " ")
    m = re.search(r"(\d{1,2})\.?\s+([a-z]+)\.?\s+(\d{4})", t)
    if m:
        day, mon, year = int(m.group(1)), m.group(2), int(m.group(3))
    else:
        m = re.search(r"([a-z]+)\.?\s+(\d{1,2})\s+(\d{4})", t)  # Sep 26 2026
        if not m:
            m2 = re.search(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", t)  # 26.09.2026
            if not m2:
                return None
            try:
                return datetime(int(m2.group(3)), int(m2.group(2)), int(m2.group(1)), tzinfo=UTC)
            except ValueError:
                return None
        mon, day, year = m.group(1), int(m.group(2)), int(m.group(3))
    month = _MONTHS.get(mon) or _MONTHS.get(mon[:4]) or _MONTHS.get(mon[:3])
    if not month:
        return None
    try:
        return datetime(year, month, day, tzinfo=UTC)
    except ValueError:
        return None


def parse_relative_posted(value: str | None, now: datetime) -> datetime | None:
    """Workday-style 'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' / '30+ Days Ago'."""
    if not value:
        return None
    t = fold(value)
    if "today" in t or "heute" in t:
        return now
    if "yesterday" in t or "gestern" in t:
        return now - timedelta(days=1)
    m = re.search(r"(\d+)\+?\s*(day|tag|jour)", t)
    if m:
        return now - timedelta(days=int(m.group(1)))
    return None


_LEGAL_SUFFIXES = re.compile(
    r"\b(ag|sa|s\.a\.|gmbh|ltd|limited|inc|plc|llc|se|nv|bv|kg|co|cie|"
    r"genossenschaft|cooperative|societe anonyme|holding|group|gruppe|groupe|schweiz|suisse|"
    r"svizzera|switzerland|\(schweiz\)|\(suisse\))\b\.?",
)


def company_key(name: str | None) -> str:
    """Normalized company name for alias lookup and dedupe ('Swiss Life AG' → 'swiss life')."""
    if not name:
        return ""
    t = fold(name)
    t = t.replace("&", " und ").replace("+", " ")
    t = re.sub(r"[()]", " ", t)
    prev = None
    while prev != t:
        prev = t
        t = _LEGAL_SUFFIXES.sub(" ", t)
        t = _WS_RE.sub(" ", t).strip(" ,.-")
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return _WS_RE.sub(" ", t).strip()
