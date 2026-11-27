"""Keep docs/companies.md in sync with config/companies.yaml."""

from __future__ import annotations

from actjobs.config import load_config
from tests.conftest import ROOT

COMPANIES_DOC = ROOT / "docs" / "companies.md"


def test_every_registered_company_is_listed_in_companies_doc() -> None:
    cfg = load_config(ROOT / "config" / "settings.toml")
    doc = COMPANIES_DOC.read_text(encoding="utf-8")
    missing = [c.name for c in cfg.companies if f"| {c.name}" not in doc]
    assert not missing, f"add these companies to docs/companies.md: {missing}"


def test_career_site_companies_are_marked_in_companies_doc() -> None:
    cfg = load_config(ROOT / "config" / "settings.toml")
    rows = COMPANIES_DOC.read_text(encoding="utf-8").splitlines()
    for company in cfg.companies:
        if company.careers is None or not company.careers.enabled:
            continue
        marked = [r for r in rows if r.startswith(f"| {company.name}") and "Own career site" in r]
        assert marked, f"mark {company.name} as 'Own career site' in docs/companies.md §4"
