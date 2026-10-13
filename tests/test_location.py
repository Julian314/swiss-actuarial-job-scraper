import pytest

from actjobs.models import RawJob, RawLocation
from actjobs.pipeline.location import resolve_location, resolve_segment


@pytest.mark.parametrize(
    ("text", "swiss", "canton"),
    [
        ("Zurich, Zurich, CH", True, "ZH"),
        ("8002 Zürich", True, "ZH"),
        ("8050 Zuerich", True, "ZH"),
        ("CH-1003 Lausanne", True, "VD"),
        ("Genève", True, "GE"),
        ("Geneva", True, "GE"),
        ("Bâle", True, "BS"),
        ("Basel", True, "BS"),
        ("Biel/Bienne", True, "BE"),
        ("St. Gallen", True, "SG"),
        ("Lugano", True, "TI"),
        ("Zürich, Schweiz", True, "ZH"),
        ("Remote - Switzerland", True, None),
        ("visp", True, "VS"),
        ("Aesch BL", True, "BL"),
        # foreign look-alikes and neighbours
        ("Geneva, IL", False, None),
        ("New Bern, NC", False, None),
        ("Schaan", False, None),
        ("Vaduz, Liechtenstein", False, None),
        ("Weil am Rhein", False, None),
        ("Saint-Louis", False, None),
        ("Konstanz", False, None),
        ("Munich, Germany", False, None),
        ("London, United Kingdom", False, None),
        ("London, GB", False, None),
        ("1010 Wien", False, None),
        # unknown
        ("Region Zentralschweiz", None, None),
        ("", None, None),
    ],
)
def test_resolve_segment(text, swiss, canton) -> None:
    r = resolve_segment(text)
    assert r.is_swiss is swiss, r
    if canton:
        assert r.canton == canton


def _job(**kw) -> RawJob:
    return RawJob(source="t", source_job_id="1", url="u", title="t", **kw)


def test_structured_country_wins() -> None:
    r = resolve_location(_job(locations=[RawLocation(city="Zürich", canton="ZH", country="CH")]))
    assert r.is_swiss and r.canton == "ZH" and r.city == "Zürich"


def test_structured_foreign() -> None:
    r = resolve_location(_job(locations=[RawLocation(city="Schaan", country="LI")]))
    assert r.is_swiss is False


def test_liechtenstein_can_be_included() -> None:
    r = resolve_location(_job(location_text="Vaduz"), include_liechtenstein=True)
    assert r.is_swiss is True


def test_multiple_locations_any_swiss() -> None:
    r = resolve_location(_job(location_text="London, UK; Zurich, Switzerland; New York, NY"))
    assert r.is_swiss and r.canton == "ZH"


def test_default_country_for_swiss_boards() -> None:
    assert resolve_location(_job(location_text="Region Zentralschweiz")).is_swiss is None
    r = resolve_location(_job(location_text="Region Zentralschweiz"), default_country="CH")
    assert r.is_swiss is True
    # explicit foreign location beats the board default
    r = resolve_location(_job(location_text="Schaan"), default_country="CH")
    assert r.is_swiss is False


def test_canton_code_without_country() -> None:
    r = resolve_location(_job(locations=[RawLocation(city="Basel", canton="BS")]))
    assert r.is_swiss and r.canton == "BS"


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("CH - Zürich", "Zürich"),
        ("Zurich, CH-ZH", "Zürich"),
        ("Buchs 1", "Buchs"),
        ("Chur", "Chur"),
        (None, None),
    ],
)
def test_clean_city(raw, clean) -> None:
    from actjobs.pipeline.location import clean_city

    assert clean_city(raw) == clean
