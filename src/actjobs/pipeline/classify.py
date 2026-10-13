"""Rule-based relevance, category and seniority classification (rules live in keywords.yaml)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from actjobs.models import ENTRY_LEVEL, Category, Classification, Seniority
from actjobs.pipeline.normalize import fold

_SENIORITY_ORDER = [
    Seniority.INTERN,
    Seniority.WORKING_STUDENT,
    Seniority.TRAINEE,
    Seniority.GRADUATE,
    Seniority.JUNIOR,
    Seniority.SENIOR,
    Seniority.LEAD,
]


@dataclass(frozen=True, slots=True)
class _Rule:
    """A positive rule from ``keywords.yaml`` ``categories``."""

    category: Category
    pattern: re.Pattern[str]
    title_weight: float
    desc_weight: float
    source: str


@dataclass(frozen=True, slots=True)
class _Exclude:
    """A negative (title-only) rule from ``keywords.yaml`` ``exclude``."""

    pattern: re.Pattern[str]
    weight: float
    veto: bool
    source: str


@dataclass(frozen=True, slots=True)
class ClassifierInput:
    """What the classifier looks at. ``description`` is None before the detail fetch."""

    title: str
    description: str | None = None
    sector: str | None = None
    category_hint: str | None = None


class Classifier:
    """Rule-based relevance, category, seniority and employment-type classifier.

    All regexes are compiled once from the parsed ``keywords.yaml`` and matched against folded
    text (lowercase, accent-free). See ``docs/classification.md`` for the algorithm.

    Args:
        keywords: Parsed ``keywords.yaml``.
        version_hash: Hash of the rules file, appended to the version so any edit is detected.

    Attributes:
        version: ``v<keywords version>-<hash>``, stored on every classified job.
        relevant_threshold: Score from which a job is relevant.
        borderline_low: Score from which a job is borderline (and a title counts as promising).
    """

    def __init__(self, keywords: dict[str, Any], version_hash: str = "") -> None:
        self.version = (
            f"v{keywords.get('version', 0)}-{version_hash}"
            if version_hash
            else str(keywords.get("version", 0))
        )
        th = keywords.get("thresholds", {})
        self.relevant_threshold = float(th.get("relevant", 4.0))
        self.borderline_low = float(th.get("borderline_low", 2.0))
        sc = keywords.get("scoring", {})
        self.description_cap = float(sc.get("description_cap", 4.0))
        self.extra_title_match = float(sc.get("extra_title_match", 0.5))
        self.sector_bonus: dict[str, float] = {
            k: float(v) for k, v in (sc.get("sector_bonus") or {}).items()
        }
        self.category_hint_bonus = float(sc.get("category_hint_bonus", 2.0))
        self.veto_override = float(keywords.get("veto_override", 5))

        self.rules: list[_Rule] = []
        for cat, rules in (keywords.get("categories") or {}).items():
            category = Category(cat)
            for r in rules:
                self.rules.append(
                    _Rule(
                        category=category,
                        pattern=re.compile(r["pattern"]),
                        title_weight=float(r.get("title", 0)),
                        desc_weight=float(r.get("desc", 0)),
                        source=r["pattern"],
                    )
                )
        self.excludes = [
            _Exclude(
                pattern=re.compile(e["pattern"]),
                weight=float(e.get("weight", 0)),
                veto=bool(e.get("veto", False)),
                source=e["pattern"],
            )
            for e in keywords.get("exclude") or []
        ]
        sen = keywords.get("seniority") or {}
        self.seniority_title = {
            Seniority(k): [re.compile(p) for p in v] for k, v in (sen.get("title") or {}).items()
        }
        self.seniority_desc = {
            Seniority(k): [re.compile(p) for p in v]
            for k, v in (sen.get("description") or {}).items()
        }
        self.employment_types = {
            k: [re.compile(p) for p in v]
            for k, v in (keywords.get("employment_type") or {}).items()
        }

    # ------------------------------------------------------------------ scoring
    def classify(self, job: ClassifierInput) -> Classification:
        """Score a posting and determine its category, seniority and employment type.

        score = title score (strongest rule per category + ``extra_title_match`` per extra
        rule) + description score (capped) + exclude penalties + hint bonus + sector bonus
        (only if already positive). A veto clamps the score to <= 0.
        """
        title = fold(job.title)
        desc = fold(job.description or "")
        matched: list[str] = []

        # Title: per category, the strongest rule counts fully, extra rules add a small bonus.
        per_cat: dict[Category, list[float]] = {}
        for rule in self.rules:
            if rule.title_weight > 0:
                m = rule.pattern.search(title)
                if m:
                    per_cat.setdefault(rule.category, []).append(rule.title_weight)
                    matched.append(f"title:{m.group(0).strip()}")
        cat_scores: dict[Category, float] = {}
        for cat, weights in per_cat.items():
            weights.sort(reverse=True)
            cat_scores[cat] = weights[0] + self.extra_title_match * (len(weights) - 1)
        title_score = sum(cat_scores.values())
        max_title_weight = max((w for ws in per_cat.values() for w in ws), default=0.0)

        # Description: distinct rules, capped.
        desc_score = 0.0
        desc_cats: dict[Category, float] = {}
        if desc:
            for rule in self.rules:
                if rule.desc_weight > 0:
                    m = rule.pattern.search(desc)
                    if m:
                        desc_score += rule.desc_weight
                        desc_cats[rule.category] = (
                            desc_cats.get(rule.category, 0) + rule.desc_weight
                        )
                        matched.append(f"desc:{m.group(0).strip()}")
            desc_score = min(desc_score, self.description_cap)

        # Exclusions (title only).
        penalty = 0.0
        vetoed = False
        for ex in self.excludes:
            m = ex.pattern.search(title)
            if m:
                matched.append(f"exclude:{m.group(0).strip()}")
                penalty += ex.weight
                if ex.veto and max_title_weight < self.veto_override:
                    vetoed = True

        score = title_score + desc_score + penalty
        if job.category_hint:
            score += self.category_hint_bonus
            matched.append(f"hint:{job.category_hint}")
        if score > 0 and job.sector and job.sector in self.sector_bonus:
            score += self.sector_bonus[job.sector]
            matched.append(f"sector:{job.sector}")
        if vetoed:
            score = min(score, 0.0)
        score = round(score, 2)

        # Category: strongest title category, else strongest description category, else hint.
        if cat_scores:
            category = max(cat_scores.items(), key=lambda kv: (kv[1], -_cat_rank(kv[0])))[0]
        elif desc_cats:
            category = max(desc_cats.items(), key=lambda kv: (kv[1], -_cat_rank(kv[0])))[0]
        elif job.category_hint:
            category = Category(job.category_hint)
        else:
            category = Category.OTHER

        seniority = self.seniority(title, desc)
        is_relevant = not vetoed and score >= self.relevant_threshold
        is_borderline = not vetoed and self.borderline_low <= score < self.relevant_threshold
        return Classification(
            relevance_score=score,
            is_relevant=is_relevant,
            is_borderline=is_borderline,
            category=category,
            seniority=seniority,
            employment_type=self.employment_type(title, desc),
            matched_terms=list(dict.fromkeys(matched)),
            vetoed=vetoed,
        )

    def classify_title(self, title: str) -> float:
        """Title-only relevance score (used to decide whether a listing is worth a closer look)."""
        return self.classify(ClassifierInput(title)).relevance_score

    def seniority(self, folded_title: str, folded_desc: str = "") -> Seniority:
        """Entry-level title hits win, then the most senior title hit, then description hints.

        Both arguments must already be folded.
        """
        hits = [
            level
            for level in _SENIORITY_ORDER
            if any(p.search(folded_title) for p in self.seniority_title.get(level, []))
        ]
        entry = [h for h in hits if h in ENTRY_LEVEL]
        if entry:
            return entry[0]
        if hits:
            return hits[-1]  # the most senior of senior/lead
        if folded_desc:
            for level in (Seniority.GRADUATE, Seniority.SENIOR):
                if any(p.search(folded_desc) for p in self.seniority_desc.get(level, [])):
                    return level
        return Seniority.UNSPECIFIED

    def employment_type(self, folded_title: str, folded_desc: str = "") -> str | None:
        """First matching type in the title; else ``temporary`` from the description's start."""
        for kind, patterns in self.employment_types.items():
            if any(p.search(folded_title) for p in patterns):
                return kind
        if folded_desc:
            temp = self.employment_types.get("temporary", [])
            # Only trust the description for fixed-term contracts mentioned near the top.
            head = folded_desc[:600]
            if any(p.search(head) for p in temp):
                return "temporary"
        return None


# Tie-break order when two categories score the same.
_CAT_PRIORITY = [
    Category.ACTUARIAL,
    Category.UNDERWRITING,
    Category.INSURANCE_FINANCE,
    Category.QUANT_ALM,
    Category.RISK_MANAGEMENT,
    Category.PENSION,
    Category.DATA_ANALYTICS,
    Category.OTHER,
]


def _cat_rank(c: Category) -> int:
    return _CAT_PRIORITY.index(c)
