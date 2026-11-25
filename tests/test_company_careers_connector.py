import json
import logging
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from app.connectors import company_careers
from app.connectors.company_careers import (
    CompanyCareersConnector,
    CompanyEntry,
    html_to_text,
    load_companies,
)
from app.connectors.http import BlockedFetchError
from app.ingestion.expiry import SnapshotTracking
from app.ingestion.normalize import COMPANY_CAREERS
from app.ingestion.registry import CONNECTOR_REGISTRY

REPO_ROOT = Path(__file__).parent.parent

GREENHOUSE_PAYLOAD = {
    "jobs": [
        {
            "id": 1,
            "title": "Senior .NET Engineer",
            "absolute_url": "https://example.com/jobs/1",
            "location": {"name": "Paris"},
            "offices": [{"name": "Paris", "location": "Paris, Paris, France"}],
            "departments": [{"name": "Engineering"}],
            "first_published": "2026-11-01T10:00:00-04:00",
            "content": "&lt;p&gt;Build things in &lt;strong&gt;C#&lt;/strong&gt;&lt;/p&gt;",
        },
        {
            "id": 2,
            "title": "Account Executive",
            "absolute_url": "https://example.com/jobs/2",
            "location": {"name": "Remote, US, Georgia"},
            "offices": [],
            "departments": [],
            "first_published": "2026-11-01T10:00:00-04:00",
            "content": "",
        },
    ]
}

LEVER_PAYLOAD = [
    {
        "id": "abc",
        "text": "Backend Developer",
        "hostedUrl": "https://jobs.lever.co/acme/abc",
        "country": "FR",
        "workplaceType": "remote",
        "createdAt": 1792767640768,
        "categories": {"location": "Paris", "allLocations": ["Paris"], "department": "Tech"},
        "description": "<div>Intro</div>",
        "lists": [{"text": "Requirements", "content": "<li>C#</li>"}],
        "additionalPlain": "Benefits",
    },
    {
        "id": "def",
        "text": "Sales",
        "hostedUrl": "https://jobs.lever.co/acme/def",
        "country": "US",
        "categories": {"location": "New York, NY", "allLocations": ["New York, NY"]},
    },
]

ASHBY_PAYLOAD = {
    "jobs": [
        {
            "id": "a1",
            "title": "Engineering Manager - EU",
            "location": "Remote - European Union",
            "secondaryLocations": [
                {"location": "Spain", "address": {"postalAddress": {"addressCountry": "Spain"}}}
            ],
            "isListed": True,
            "isRemote": True,
            "publishedAt": "2024-03-04T14:29:08.532+00:00",
            "jobUrl": "https://jobs.ashbyhq.com/acme/a1",
            "descriptionPlain": "Lead the team.",
            "department": "Engineering",
        },
        {"id": "a2", "title": "Hidden", "location": "London", "isListed": False},
    ]
}

RECRUITEE_PAYLOAD = {
    "offers": [
        {
            "id": 7,
            "title": "C# Developer",
            "careers_url": "https://careers.example.com/o/csharp",
            "city": "Amsterdam",
            "country": "Netherlands",
            "country_code": "NL",
            "remote": False,
            "published_at": "2026-11-18 16:23:32 UTC",
            "description": "<p>Desc</p>",
            "requirements": "<p>Reqs</p>",
            "department": "IT",
            "tags": ["dotnet"],
        }
    ]
}

PERSONIO_XML = """<?xml version="1.0" encoding="UTF-8"?>
<workzag-jobs>
  <position>
    <id>42</id>
    <office>Munich</office>
    <department>Engineering</department>
    <name>Software Engineer (.NET)</name>
    <jobDescriptions>
      <jobDescription><name>Role</name><value><![CDATA[<p>Build APIs</p>]]></value></jobDescription>
    </jobDescriptions>
    <createdAt>2026-11-11T17:43:42+00:00</createdAt>
  </position>
  <position>
    <id>43</id>
    <office>Remote</office>
    <name>Support Engineer</name>
    <createdAt>2026-11-11T17:43:42+00:00</createdAt>
  </position>
</workzag-jobs>"""


def _write_companies(tmp_path: Path, companies: list[dict[str, Any]]) -> str:
    path = tmp_path / "companies.json"
    path.write_text(json.dumps({"companies": companies}), encoding="utf-8")
    return str(path)


def _connector(tmp_path: Path, companies: list[dict[str, Any]]) -> CompanyCareersConnector:
    return CompanyCareersConnector(companies_path=_write_companies(tmp_path, companies))


def _stub_fetch_json(monkeypatch: pytest.MonkeyPatch, responses: dict[str, Any]) -> list[str]:
    calls: list[str] = []

    def _fake(url: str, **kwargs: Any) -> Any:
        calls.append(url)
        response = responses.get(url)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(company_careers, "fetch_json", _fake)
    return calls


def test_registry_entry_seeds_hourly_schedule_and_unbounded_fetch_range() -> None:
    spec = CONNECTOR_REGISTRY[COMPANY_CAREERS]

    assert spec.label == company_careers.NAME
    assert spec.seed_config_overrides == {
        "schedule": {"type": "interval", "seconds": 3600},
        "fetch_range": {"mode": "all"},
    }


def test_bundled_company_list_is_valid() -> None:
    companies = load_companies(str(REPO_ROOT / "sources" / "companies.json"))

    assert len(companies) >= 20
    assert len({(c.ats, c.slug) for c in companies}) == len(companies)


def test_load_companies_skips_invalid_entries(tmp_path: Path) -> None:
    path = _write_companies(
        tmp_path,
        [
            {"name": "Good", "ats": "greenhouse", "slug": "good"},
            {"name": "Bad ATS", "ats": "workday", "slug": "x"},
            {"name": "", "ats": "lever", "slug": "y"},
        ],
    )

    assert [c.name for c in load_companies(path)] == ["Good"]


def test_load_companies_returns_empty_for_missing_file_or_empty_setting(tmp_path: Path) -> None:
    assert load_companies("") == []
    assert load_companies(str(tmp_path / "missing.json")) == []


def test_runner_kwargs_cover_every_company_and_disable_early_stops(tmp_path: Path) -> None:
    connector = _connector(
        tmp_path,
        [{"name": "A", "ats": "ashby", "slug": "a"}, {"name": "B", "ats": "ashby", "slug": "b"}],
    )

    assert connector.runner_kwargs({}) == {
        "max_pages": 3,
        "already_seen_stop_threshold": 1_000_000,
        "sorted_by_recency": False,
    }


def test_greenhouse_keeps_only_target_locations_and_maps_offer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = _connector(tmp_path, [{"name": "Acme", "ats": "greenhouse", "slug": "acme"}])
    _stub_fetch_json(
        monkeypatch, {"https://boards-api.greenhouse.io/v1/boards/acme/jobs": GREENHOUSE_PAYLOAD}
    )

    page = connector.fetch_page({}, 0, 100)

    assert page is not None
    offers, next_cursor = page
    assert next_cursor is None
    assert len(offers) == 1
    mapped = connector.map_offer(5, offers[0])
    assert mapped["source_id"] == 5
    assert mapped["external_id"] == "greenhouse:acme:1"
    assert mapped["title"] == "Senior .NET Engineer"
    assert mapped["company"] == "Acme"
    assert mapped["canonical_url"] == "https://example.com/jobs/1"
    assert mapped["location"] == "Paris; Paris, Paris, France"
    assert mapped["description"] == "Build things in \nC#"
    assert mapped["industry_tags"] == ["Engineering"]
    assert offers[0]["raw"] is GREENHOUSE_PAYLOAD["jobs"][0]


def test_lever_uses_structured_country_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = _connector(
        tmp_path, [{"name": "Acme", "ats": "lever", "slug": "acme", "region": "eu"}]
    )
    calls = _stub_fetch_json(
        monkeypatch, {"https://api.eu.lever.co/v0/postings/acme": LEVER_PAYLOAD}
    )

    page = connector.fetch_page({}, 0, 100)

    assert calls == ["https://api.eu.lever.co/v0/postings/acme"]
    assert page is not None
    offers, _ = page
    assert [o["normalized"]["title"] for o in offers] == ["Backend Developer"]
    mapped = connector.map_offer(1, offers[0])
    assert mapped["remote"] is True
    assert mapped["posted_at"].startswith("2026-")
    assert "Requirements" in mapped["description"]
    assert "Benefits" in mapped["description"]


def test_ashby_skips_unlisted_and_matches_country_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = _connector(tmp_path, [{"name": "Acme", "ats": "ashby", "slug": "acme"}])
    _stub_fetch_json(
        monkeypatch, {"https://api.ashbyhq.com/posting-api/job-board/acme": ASHBY_PAYLOAD}
    )

    page = connector.fetch_page({}, 0, 100)

    assert page is not None
    offers, _ = page
    assert [o["normalized"]["external_id"] for o in offers] == ["ashby:acme:a1"]
    assert offers[0]["normalized"]["location"] == "Remote - European Union; Spain"


def test_recruitee_parses_non_iso_timestamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = _connector(tmp_path, [{"name": "Acme", "ats": "recruitee", "slug": "acme"}])
    _stub_fetch_json(monkeypatch, {"https://acme.recruitee.com/api/offers/": RECRUITEE_PAYLOAD})

    page = connector.fetch_page({}, 0, 100)

    assert page is not None
    offers, _ = page
    mapped = connector.map_offer(1, offers[0])
    assert mapped["posted_at"] == "2026-11-18T16:23:32+00:00"
    assert mapped["location"] == "Amsterdam, Netherlands"
    assert mapped["description"] == "Desc\n\nReqs"
    assert mapped["industry_tags"] == ["IT", "dotnet"]


def test_personio_falls_back_to_company_country_for_remote_office(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = _connector(
        tmp_path, [{"name": "Acme", "ats": "personio", "slug": "acme", "country": "DE"}]
    )
    monkeypatch.setattr(
        company_careers, "fetch_xml", lambda url, **kwargs: ET.fromstring(PERSONIO_XML)
    )

    page = connector.fetch_page({}, 0, 100)

    assert page is not None
    offers, _ = page
    assert [o["normalized"]["title"] for o in offers] == [
        "Software Engineer (.NET)",
        "Support Engineer",
    ]
    mapped = connector.map_offer(1, offers[0])
    assert mapped["canonical_url"] == "https://acme.jobs.personio.de/job/42"
    assert mapped["description"] == "Role\nBuild APIs"


def test_personio_without_company_country_drops_location_less_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = _connector(tmp_path, [{"name": "Acme", "ats": "personio", "slug": "acme"}])
    monkeypatch.setattr(
        company_careers, "fetch_xml", lambda url, **kwargs: ET.fromstring(PERSONIO_XML)
    )

    page = connector.fetch_page({}, 0, 100)

    assert page is not None
    assert [o["normalized"]["title"] for o in page[0]] == ["Software Engineer (.NET)"]


@pytest.mark.parametrize("failure", [None, BlockedFetchError(429), {"unexpected": "shape"}])
def test_failing_company_is_skipped_without_failing_the_page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Any,
) -> None:
    logging.getLogger("app.connectors.company_careers").disabled = False
    connector = _connector(
        tmp_path,
        [
            {"name": "Broken", "ats": "greenhouse", "slug": "broken"},
            {"name": "Acme", "ats": "greenhouse", "slug": "acme"},
        ],
    )
    _stub_fetch_json(
        monkeypatch,
        {
            "https://boards-api.greenhouse.io/v1/boards/broken/jobs": failure,
            "https://boards-api.greenhouse.io/v1/boards/acme/jobs": GREENHOUSE_PAYLOAD,
        },
    )

    first = connector.fetch_page({}, 0, 100)
    second = connector.fetch_page({}, 1, 100)

    assert first == ([], 1)
    assert second is not None
    assert len(second[0]) == 1
    assert second[1] is None


def test_empty_company_list_ends_immediately(tmp_path: Path) -> None:
    connector = _connector(tmp_path, [])

    assert connector.fetch_page({}, 0, 100) == ([], None)


def test_html_to_text_decodes_escaped_markup() -> None:
    assert html_to_text("&lt;p&gt;Hello &amp;amp; bye&lt;/p&gt;") == "Hello & bye"
    assert html_to_text(None) is None
    assert html_to_text("<p></p>") is None


def test_company_entry_defaults_to_global_lever_region() -> None:
    entry = CompanyEntry(name="Acme", ats="lever", slug="acme")

    assert entry.region == "global"
    assert entry.country is None


def test_fetch_page_records_snapshot_only_for_successfully_fetched_companies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = _connector(
        tmp_path,
        [
            {"name": "Broken", "ats": "greenhouse", "slug": "broken"},
            {"name": "Acme", "ats": "greenhouse", "slug": "acme"},
        ],
    )
    _stub_fetch_json(
        monkeypatch,
        {
            "https://boards-api.greenhouse.io/v1/boards/broken/jobs": None,
            "https://boards-api.greenhouse.io/v1/boards/acme/jobs": GREENHOUSE_PAYLOAD,
        },
    )
    tracking = SnapshotTracking()
    connector._tracking = tracking

    connector.fetch_page({}, 0, 100)
    connector.fetch_page({}, 1, 100)

    assert tracking.fetched_prefixes == {"greenhouse:acme:"}
    # Every job the board lists counts as "still open", including ones outside the region.
    assert tracking.seen_external_ids == {"greenhouse:acme:1", "greenhouse:acme:2"}


def test_fetch_page_without_active_run_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = _connector(tmp_path, [{"name": "Acme", "ats": "greenhouse", "slug": "acme"}])
    _stub_fetch_json(
        monkeypatch, {"https://boards-api.greenhouse.io/v1/boards/acme/jobs": GREENHOUSE_PAYLOAD}
    )

    connector.fetch_page({}, 0, 100)

    assert connector._tracking is None
