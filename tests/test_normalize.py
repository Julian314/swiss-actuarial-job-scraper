from datetime import UTC, datetime

import pytest

from actjobs.pipeline.normalize import (
    clean_title,
    company_key,
    fold,
    html_to_text,
    parse_human_date,
    parse_relative_posted,
    parse_salary,
    parse_workload,
    title_key,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "Junior Aktuar/in (Actuarial Consultant) – [80–100 %]",
            "Junior Aktuar (Actuarial Consultant)",
        ),
        ("Reinsurance Pricing Actuary, 80-100% (w/m/d)", "Reinsurance Pricing Actuary"),
        ("Aktuar:in (80%-100%)", "Aktuar"),
        ("Werkstudent Aktuariat (m/w/d)", "Werkstudent Aktuariat"),
        (
            "Senior Underwriter / Underwriter Energy (all genders)",
            "Senior Underwriter / Underwriter Energy",
        ),
        ("Actuaire (h/f) 100%", "Actuaire"),
        (
            "Senior Property Treaty Underwriter (Hybrid m/f/x/d)",
            "Senior Property Treaty Underwriter (Hybrid)",
        ),
        ("Risk Manager", "Risk Manager"),
        (
            "Team Member Origination Underwriting - all genders",
            "Team Member Origination Underwriting",
        ),
        ("Medizinischer Codierer (a) 60-80% - befristet", "Medizinischer Codierer - befristet"),
        (
            "Underwriter Facultative Property (Hybrid, m/f/x/d; 80-100%)",
            "Underwriter Facultative Property (Hybrid)",
        ),
        (
            "Intern P&C Underwriting (4-6 months; m/f/x/d; 80-100%)",
            "Intern P&C Underwriting (4-6 months)",
        ),
    ],
)
def test_clean_title(raw: str, expected: str) -> None:
    assert clean_title(raw) == expected


def test_title_key_is_stable_across_spellings() -> None:
    assert title_key("Aktuar/in 80-100% (m/w/d)") == title_key("Aktuar:in (80%–100%)")
    assert title_key("Aktuar/in") == "aktuar"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Junior Aktuar/in – [80–100 %]", (80, 100)),
        ("Aktuar:in (80%-100%)", (80, 100)),
        ("Pensum 60 bis 80%", (60, 80)),
        ("Analyste 100%", (100, 100)),
        ("Werkstudent 40 %", (40, 40)),
        ("taux d'activité 80 à 100%", (80, 100)),
        ("Actuary", (None, None)),
        ("Growth of 5%", (None, None)),
        (None, (None, None)),
    ],
)
def test_parse_workload(text, expected) -> None:
    assert parse_workload(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Salary CHF 95'000 - 110'000 per year", (95000, 110000, "year")),
        ("Lohn: CHF 100k–120k", (100000, 120000, "year")),
        ("Monatslohn CHF 6'500 brutto", (6500, 6500, "month")),
        ("Stundenlohn CHF 35", (None, None, None)),
        ("no salary info", (None, None, None)),
    ],
)
def test_parse_salary(text, expected) -> None:
    assert parse_salary(text) == expected


def test_html_to_text_keeps_structure() -> None:
    html = "<p>Intro &amp; more</p><ul><li>Python</li><li>R</li></ul><script>x()</script>"
    text = html_to_text(html)
    assert "Intro & more" in text
    assert "• Python" in text and "• R" in text
    assert "x()" not in text


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("26 Sept 2026", datetime(2026, 9, 26, tzinfo=UTC)),
        ("3. Okt. 2026", datetime(2026, 10, 3, tzinfo=UTC)),
        ("12 févr. 2026", datetime(2026, 2, 12, tzinfo=UTC)),
        ("Sep 26, 2026", datetime(2026, 9, 26, tzinfo=UTC)),
        ("26.09.2026", datetime(2026, 9, 26, tzinfo=UTC)),
        ("2026-10-03", datetime(2026, 10, 3, tzinfo=UTC)),
        ("gibberish", None),
    ],
)
def test_parse_human_date(value, expected) -> None:
    assert parse_human_date(value) == expected


def test_parse_relative_posted() -> None:
    now = datetime(2026, 10, 12, tzinfo=UTC)
    assert parse_relative_posted("Posted Today", now) == now
    assert parse_relative_posted("Posted Yesterday", now).day == 11
    assert (
        parse_relative_posted("Posted 30+ Days Ago", now).day == 12
        and parse_relative_posted("Posted 30+ Days Ago", now).month == 9
    )


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("Swiss Life AG", "swiss life"),
        ("Zürich Versicherungs-Gesellschaft AG", "zurich versicherungs gesellschaft"),
        ("AXA Versicherungen AG (Schweiz)", "axa versicherungen"),
        ("Allianz Suisse", "allianz"),
        ("EY (Ernst & Young AG)", "ey ernst und young"),
        (None, ""),
    ],
)
def test_company_key(name, key) -> None:
    assert company_key(name) == key


def test_fold() -> None:
    assert fold("  Zürich – Genève ") == "zurich - geneve"
