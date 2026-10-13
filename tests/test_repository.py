import pytest

from actjobs.config import Company
from actjobs.db.migrate import connect, migrate
from actjobs.db.repository import Repository
from actjobs.models import Sector


@pytest.fixture
def repo(tmp_path):
    conn = connect(tmp_path / "t.db")
    migrate(conn)
    r = Repository(conn)
    r.sync_companies(
        [
            Company(key="zurich", name="Zurich Insurance", sector=Sector.INSURANCE,
                    aliases=["Zürich Versicherung*", "Zurich Insurance*"]),
            Company(key="swiss-re", name="Swiss Re", sector=Sector.REINSURANCE, aliases=["Swiss Re*"]),
            Company(key="axa", name="AXA", sector=Sector.INSURANCE, aliases=["AXA*"]),
        ]
    )  # fmt: skip
    return r


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        ("Zürich Versicherungs-Gesellschaft AG", "zurich"),
        ("Zürich Versicherungs-Gesellschaft AG / Zurich Insurance Company Ltd", "zurich"),
        ("Zurich Insurance Company Ltd", "zurich"),
        ("Swiss Re Management Ltd", "swiss-re"),
        ("Swiss Re", "swiss-re"),
        ("AXA Versicherungen AG", "axa"),
        ("Swiss Retail Federation", "auto:swiss retail federation"),
        ("Axalta Coating Systems", "auto:axalta coating systems"),
        ("Stadtspital Zürich", "auto:stadtspital zurich"),
    ],
)
def test_company_resolution(repo, raw, key) -> None:
    assert repo.resolve_company(raw).key == key


def test_auto_company_is_merged_when_registry_learns_alias(repo) -> None:
    auto = repo.resolve_company("Valucor AG")
    assert auto.key.startswith("auto:") and not auto.in_registry
    repo.sync_companies([Company(key="valucor", name="Valucor", sector=Sector.CONSULTING)])
    ref = repo.resolve_company("Valucor AG")
    assert ref.key == "valucor" and ref.sector == "consulting"
