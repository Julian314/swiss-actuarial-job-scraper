"""Company career-site adapters against recorded / representative payloads."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from actjobs.config import Company, HttpSettings
from actjobs.http import HttpClient
from actjobs.models import Sector
from actjobs.pipeline.location import resolve_location
from actjobs.sources.base import SourceContext
from actjobs.sources.generic_html import GenericHtmlSource
from actjobs.sources.public_apis import GreenhouseSource, LeverSource, SmartRecruitersSource
from actjobs.sources.successfactors import SuccessFactorsSource
from actjobs.sources.workday import WorkdaySource
from tests.conftest import fixture_text

COMPANY = Company(key="acme", name="Acme Re", sector=Sector.REINSURANCE)


@pytest.fixture
def ctx():
    http = HttpClient(
        HttpSettings(min_delay_seconds=0, max_retries=1, respect_robots=False),
        sleep=lambda _s: None,
    )
    yield SourceContext(http=http)
    http.close()


@respx.mock
def test_successfactors_listing_and_detail(ctx) -> None:
    src = SuccessFactorsSource(
        COMPANY,
        {"base_url": "https://careers.swissre.com", "params": {"optionsFacetsDD_country": "CH"},
         "swiss_only": True},
    )  # fmt: skip
    respx.get(url__startswith="https://careers.swissre.com/search/").respond(
        200, text=fixture_text("sf_swissre_search.html")
    )
    jobs = list(src.fetch(ctx))
    assert len(jobs) == 15  # "Results 1 – 15 of 15": one page only
    graduate = next(j for j in jobs if j.title == "SST Reporting Analyst - Graduate")
    assert graduate.source_job_id == "1437841533"
    assert (
        graduate.url
        == "https://careers.swissre.com/job/Zurich-SST-Reporting-Analyst-Graduate-Zuri/1437841533/"
    )
    assert graduate.location_text == "Zurich, Zurich, CH"
    assert graduate.posted_at and graduate.posted_at.month == 9
    assert resolve_location(graduate).canton == "ZH"

    respx.get(graduate.url).respond(200, text=fixture_text("sf_swissre_detail.html"))
    src.fetch_detail(ctx, graduate)
    assert graduate.description and "graduates" in graduate.description


@respx.mock
def test_successfactors_paginates(ctx) -> None:
    row = '<tr class="data-row"><td><a class="jobTitle-link" href="/job/X/{id}/">Job {id}</a><span class="jobLocation">Zürich, CH</span></td></tr>'

    def page(ids, total):
        rows = "".join(row.format(id=i) for i in ids)
        return (
            f'<span class="paginationLabel">Results 1 – {len(ids)} of {total}</span>'
            f'<table id="searchresults" class="searchResults">{rows}</table>'
        )

    def handler(request: httpx.Request):
        start = int(request.url.params.get("startrow", 0))
        ids = list(range(10000 + start, 10000 + min(start + 25, 30)))
        return httpx.Response(200, text=page(ids, 30))

    respx.get(url__startswith="https://sf.example/search/").mock(side_effect=handler)
    src = SuccessFactorsSource(COMPANY, {"base_url": "https://sf.example"})
    jobs = list(src.fetch(ctx))
    assert len(jobs) == 30 and len({j.source_job_id for j in jobs}) == 30


@respx.mock
def test_successfactors_removed_job_detection(ctx) -> None:
    src = SuccessFactorsSource(COMPANY, {"base_url": "https://careers.swissre.com"})
    respx.get("https://careers.swissre.com/job/gone/1/").respond(
        302, headers={"Location": "https://careers.swissre.com/errorpage/?errortype=Exception"}
    )
    respx.get(url__startswith="https://careers.swissre.com/errorpage/").respond(200, text="error")
    assert src.is_still_open(ctx, "1", "https://careers.swissre.com/job/gone/1/") is False


WORKDAY_FACETS = {
    "total": 300,
    "facets": [
        {"facetParameter": "locationMainGroup", "values": [
            {"facetParameter": "locationCountry", "descriptor": "Country", "values": [
                {"descriptor": "Germany", "id": "de1", "count": 50},
                {"descriptor": "Switzerland", "id": "ch1", "count": 3},
            ]},
        ]},
    ],
    "jobPostings": [],
}  # fmt: skip


@respx.mock
def test_workday_country_facet_and_detail(ctx) -> None:
    api = "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/External"
    calls: list[dict] = []

    def jobs_handler(request: httpx.Request):
        body = json.loads(request.content)
        calls.append(body)
        if not body["appliedFacets"]:
            return httpx.Response(200, json=WORKDAY_FACETS)
        postings = [
            {"title": "Actuarial Analyst", "externalPath": "/job/Zurich/Actuarial-Analyst_R1",
             "locationsText": "Zurich", "postedOn": "Posted 2 Days Ago", "bulletFields": ["R1"]},
            {"title": "Underwriter", "externalPath": "/job/Zurich/Underwriter_R2",
             "locationsText": "2 Locations", "postedOn": "Posted Today", "bulletFields": ["R2"]},
            {"title": "Risk Analyst", "externalPath": "/job/Geneva/Risk_R3",
             "locationsText": "Geneva", "postedOn": "Posted Today", "bulletFields": ["R3"]},
        ]  # fmt: skip
        return httpx.Response(
            200,
            json={
                "total": 3 if body["offset"] == 0 else 0,
                "jobPostings": postings if body["offset"] == 0 else [],
            },
        )

    respx.post(f"{api}/jobs").mock(side_effect=jobs_handler)
    src = WorkdaySource(
        COMPANY,
        {"base_url": "https://acme.wd3.myworkdayjobs.com", "tenant": "acme", "site": "External"},
    )
    jobs = list(src.fetch(ctx))
    assert [j.source_job_id for j in jobs] == ["R1", "R2", "R3"]
    assert calls[1]["appliedFacets"] == {"locationCountry": ["ch1"]}
    assert src.default_country == "CH"
    assert (
        jobs[0].url == "https://acme.wd3.myworkdayjobs.com/External/job/Zurich/Actuarial-Analyst_R1"
    )

    respx.get(f"{api}/job/Zurich/Actuarial-Analyst_R1").respond(
        200,
        json={"jobPostingInfo": {"jobDescription": "<p>Pricing &amp; reserving</p>",
                                 "location": "Zurich", "country": {"descriptor": "Switzerland"},
                                 "startDate": "2026-10-01"}},
    )  # fmt: skip
    src.fetch_detail(ctx, jobs[0])
    assert jobs[0].description == "Pricing & reserving"
    assert jobs[0].locations[0].country == "CH"
    assert jobs[0].posted_at.day == 1


@respx.mock
def test_workday_without_facet_resolves_multi_location_via_detail(ctx) -> None:
    api = "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/External"
    respx.post(f"{api}/jobs").mock(
        side_effect=[
            httpx.Response(200, json={"total": 1, "facets": [], "jobPostings": [
                {"title": "Pricing Actuary", "externalPath": "/job/x/P_R9",
                 "locationsText": "2 Locations", "bulletFields": ["R9"]}]}),
        ]
    )  # fmt: skip
    respx.get(f"{api}/job/x/P_R9").respond(
        200, json={"jobPostingInfo": {"location": "London", "additionalLocations": ["Zurich"],
                                      "country": {"descriptor": "United Kingdom"}}},
    )  # fmt: skip
    src = WorkdaySource(
        COMPANY,
        {"base_url": "https://acme.wd3.myworkdayjobs.com", "tenant": "acme", "site": "External"},
    )
    jobs = list(src.fetch(ctx))
    assert len(jobs) == 1
    assert ctx.errors  # missing facet is reported
    assert jobs[0].location_text == "London; Zurich"
    # structured country is the primary location (UK) but text includes Zurich -> Swiss
    assert resolve_location(jobs[0]).is_swiss is True


@respx.mock
def test_smartrecruiters(ctx) -> None:
    api = "https://api.smartrecruiters.com/v1/companies/AcmeAG/postings"
    respx.get(api).respond(
        200,
        json={"totalFound": 1, "content": [
            {"id": "744", "name": "Junior Risk Analyst", "releasedDate": "2026-10-01T08:00:00.000Z",
             "location": {"city": "Basel", "country": "ch", "remote": False}}]},
    )  # fmt: skip
    respx.get(f"{api}/744").respond(
        200, json={"jobAd": {"sections": {"jobDescription": {"text": "<p>Market risk</p>"}}}}
    )
    src = SmartRecruitersSource(COMPANY, {"company_id": "AcmeAG"})
    (job,) = list(src.fetch(ctx))
    assert job.url == "https://jobs.smartrecruiters.com/AcmeAG/744"
    assert resolve_location(job).canton == "BS"
    src.fetch_detail(ctx, job)
    assert job.description == "Market risk"


@respx.mock
def test_greenhouse(ctx) -> None:
    respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").respond(
        200,
        json={"jobs": [
            {"id": 1, "title": "Quant Analyst", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
             "location": {"name": "Zurich, Switzerland"}, "updated_at": "2026-10-01T00:00:00Z",
             "content": "&lt;p&gt;ALM and stochastic models&lt;/p&gt;"},
            {"id": 2, "title": "Quant Analyst", "absolute_url": "https://boards.greenhouse.io/acme/jobs/2",
             "location": {"name": "New York, NY"}, "updated_at": "2026-10-01T00:00:00Z"}]},
    )  # fmt: skip
    jobs = list(GreenhouseSource(COMPANY, {"board": "acme"}).fetch(ctx))
    assert [resolve_location(j).is_swiss for j in jobs] == [True, False]
    assert jobs[0].description == "ALM and stochastic models"


@respx.mock
def test_lever(ctx) -> None:
    respx.get("https://api.eu.lever.co/v0/postings/acme").respond(
        200,
        json=[{"id": "abc", "text": "Data Scientist Pricing", "hostedUrl": "https://jobs.lever.co/acme/abc",
               "createdAt": 1790000000000, "country": "CH",
               "categories": {"location": "Zürich", "allLocations": ["Zürich"], "commitment": "Full-time"},
               "descriptionPlain": "GLMs for motor pricing", "lists": [{"text": "You", "content": "<li>Python</li>"}]}],
    )  # fmt: skip
    (job,) = list(LeverSource(COMPANY, {"site": "acme", "region": "eu"}).fetch(ctx))
    assert resolve_location(job).canton == "ZH"
    assert "GLMs" in job.description and "Python" in job.description


@respx.mock
def test_generic_html(ctx) -> None:
    html = """<ul>
      <li class="job"><a href="/jobs/1">Aktuar/in Berufliche Vorsorge</a><span class="loc">Bern</span></li>
      <li class="job"><a href="/jobs/2">Sachbearbeiter/in Leistungen</a></li>
    </ul>"""
    respx.get("https://pk.example/jobs").respond(200, text=html)
    src = GenericHtmlSource(
        COMPANY,
        {"list_url": "https://pk.example/jobs", "item": "li.job", "title": "a",
         "location": ".loc", "default_location": "Zürich", "swiss_only": True},
    )  # fmt: skip
    jobs = list(src.fetch(ctx))
    assert [j.url for j in jobs] == ["https://pk.example/jobs/1", "https://pk.example/jobs/2"]
    assert jobs[0].location_text == "Bern" and jobs[1].location_text == "Zürich"
    assert jobs[0].source_job_id != jobs[1].source_job_id


@respx.mock
def test_generic_html_layout_change_is_an_error(ctx) -> None:
    respx.get("https://pk.example/jobs").respond(200, text="<div>redesigned</div>")
    src = GenericHtmlSource(COMPANY, {"list_url": "https://pk.example/jobs", "item": "li.job"})
    with pytest.raises(Exception, match="matched nothing"):
        list(src.fetch(ctx))
