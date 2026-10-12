import pytest

from actjobs.models import Category, Seniority
from actjobs.pipeline.classify import Classifier, ClassifierInput


@pytest.fixture(scope="module")
def clf():
    import yaml

    from tests.conftest import ROOT

    return Classifier(yaml.safe_load((ROOT / "config" / "keywords.yaml").read_text()), "test")


RELEVANT = [
    # (title, sector, expected category, expected seniority)
    (
        "Junior Aktuar/in (Actuarial Consultant) – [80–100 %]",
        "consulting",
        Category.ACTUARIAL,
        Seniority.JUNIOR,
    ),
    (
        "Reinsurance Pricing Actuary, 80-100% (w/m/d)",
        "insurance",
        Category.ACTUARIAL,
        Seniority.UNSPECIFIED,
    ),
    (
        "Senior Aktuar Reserving & Reporting (m/w/d)",
        "health_insurance",
        Category.ACTUARIAL,
        Seniority.SENIOR,
    ),
    ("Werkstudent Aktuariat (m/w/d)", None, Category.ACTUARIAL, Seniority.WORKING_STUDENT),
    ("Stage en actuariat (6 mois)", "insurance", Category.ACTUARIAL, Seniority.INTERN),
    ("Stagista attuariale", "insurance", Category.ACTUARIAL, Seniority.INTERN),
    (
        "Ökonomie / Versicherungsmathematik / Naturwissenschaft (80 % - 100 %)",
        "consulting",
        Category.ACTUARIAL,
        Seniority.UNSPECIFIED,
    ),
    ("Assistant Actuary", "reinsurance", Category.ACTUARIAL, Seniority.UNSPECIFIED),
    (
        "Gruppenleiter/in Underwriting Sach- und Technische Versicherungen",
        "insurance",
        Category.UNDERWRITING,
        Seniority.LEAD,
    ),
    ("Souscripteur/trice Entreprises", "insurance", Category.UNDERWRITING, Seniority.UNSPECIFIED),
    (
        "Team Member Origination Underwriting - all genders",
        "bank",
        Category.UNDERWRITING,
        Seniority.UNSPECIFIED,
    ),
    ("Risk Manager", "health_insurance", Category.RISK_MANAGEMENT, Seniority.UNSPECIFIED),
    ("Praktikum Market Risk Management", "bank", Category.RISK_MANAGEMENT, Seniority.INTERN),
    ("Credit Risk Officer", "bank", Category.RISK_MANAGEMENT, Seniority.UNSPECIFIED),
    ("Model Validation Analyst", "bank", Category.RISK_MANAGEMENT, Seniority.UNSPECIFIED),
    ("Quantitative Analyst ALM", "insurance", Category.QUANT_ALM, Seniority.UNSPECIFIED),
    (
        "SST Reporting Analyst - Graduate",
        "reinsurance",
        Category.INSURANCE_FINANCE,
        Seniority.GRADUATE,
    ),
    (
        "Graduate Programme Nat Cat Modelling",
        "reinsurance",
        Category.INSURANCE_FINANCE,
        Seniority.TRAINEE,
    ),
    ("Data Scientist Pricing", "insurance", Category.DATA_ANALYTICS, Seniority.UNSPECIFIED),
]

NOT_RELEVANT = [
    ("Conseiller Assurances Entreprises FR / ENG 100% (m / f)", "insurance"),
    ("Kundenberater Krankenversicherung Aussendienst", "health_insurance"),
    ("Privatkundenberater (m/w) 60 - 100 % Glarus", "bank"),
    ("Compliance Officer", "bank"),
    ("Lehrstelle Mediamatiker:in EFZ 2027", "reinsurance"),
    ("KV Lehrstelle EFZ 2027 Generalagentur Reinach", "insurance"),
    ("Medizinischer Codierer (a) 60-80% - befristet bis März 2027", None),
    ("Kalkulator/in in der Akquisition 80–100 %", None),
    ("Architekt", None),
    ("IT Security Risk Analyst", "bank"),
    ("Gestionnaire Sinistres (allemand-français)", "insurance"),
    ("Software Engineer Python", "insurance"),
    ("HR Business Partner", "insurance"),
    ("Senior Consultant - Assurance - Technology Risk", "consulting"),
    ("Risk Manager / Safety Officer (m/f/d) 80-100%", None),
    ("Risk Manager*in / Sicherheitsbeauftragte*r (m/w/d)", None),
    ("Fachspezialist/in Tarifkontrolle und Wirtschaftlichkeitsprüfung", "health_insurance"),
    ("Praktikum - Risk Consulting - Forensic", "consulting"),
]


@pytest.mark.parametrize(("title", "sector", "category", "seniority"), RELEVANT)
def test_relevant(clf, title, sector, category, seniority) -> None:
    r = clf.classify(ClassifierInput(title, None, sector))
    assert r.is_relevant, (title, r.relevance_score, r.matched_terms)
    assert r.category == category
    assert r.seniority == seniority


@pytest.mark.parametrize(("title", "sector"), NOT_RELEVANT)
def test_not_relevant(clf, title, sector) -> None:
    r = clf.classify(ClassifierInput(title, None, sector))
    assert not r.is_relevant, (title, r.relevance_score, r.matched_terms)


def test_apprenticeship_veto_even_with_hint(clf) -> None:
    r = clf.classify(
        ClassifierInput("Lehrstelle Kauffrau EFZ Versicherung", None, "insurance", "actuarial")
    )
    assert r.vetoed and not r.is_relevant


def test_description_lifts_ambiguous_title(clf) -> None:
    title = "Financial Reporting Analyst - Graduate"
    no_desc = clf.classify(ClassifierInput(title, None, "reinsurance"))
    desc = "You support IFRS 17 and SST reporting. Recent graduates welcome."
    with_desc = clf.classify(ClassifierInput(title, desc, "reinsurance"))
    assert with_desc.relevance_score > no_desc.relevance_score
    assert with_desc.is_relevant
    assert with_desc.category == Category.INSURANCE_FINANCE


def test_description_seniority_fallback(clf) -> None:
    r = clf.classify(
        ClassifierInput("Actuary Life", "Sie bringen mindestens 5 Jahre Berufserfahrung mit.")
    )
    assert r.seniority == Seniority.SENIOR
    r = clf.classify(ClassifierInput("Actuary Life", "Ideal für Berufseinsteiger:innen."))
    assert r.seniority == Seniority.GRADUATE


def test_category_hint_bonus(clf) -> None:
    base = clf.classify(ClassifierInput("Mathematiker/in"))
    hinted = clf.classify(ClassifierInput("Mathematiker/in", None, None, "actuarial"))
    assert hinted.relevance_score == base.relevance_score + clf.category_hint_bonus


def test_employment_type(clf) -> None:
    assert clf.classify(ClassifierInput("Praktikum Aktuariat")).employment_type == "internship"
    assert (
        clf.classify(ClassifierInput("Aktuar befristet 12 Monate")).employment_type == "temporary"
    )


def test_borderline_band(clf) -> None:
    r = clf.classify(ClassifierInput("Product Manager Berufliche Vorsorge", None, "insurance"))
    assert r.is_borderline and not r.is_relevant


def test_version_includes_hash(clf) -> None:
    assert clf.version.endswith("-test")
