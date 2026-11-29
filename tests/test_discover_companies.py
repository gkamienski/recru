import json
from pathlib import Path
from typing import Any

import pytest
from app.connectors import discover_companies
from app.connectors.company_careers import CompanyEntry, load_companies
from app.connectors.discover_companies import (
    Candidate,
    evaluate,
    main,
    merge,
    parse_directory,
    write_companies,
)

DIRECTORY_CSV = """ats_vendor,company_name,board_slug,last_crawled
greenhouse,Acme,acme,2026-08-01
Greenhouse,Acme duplicate,ACME,2026-08-01
lever,Beta,Beta,2026-08-01
lever,Beta lower,beta,2026-08-01
ashby,Gamma,gamma,2026-08-01
workday,Unsupported,x,2026-08-01
ashby,,noname,2026-08-01
"""


def _entry(name: str, ats: str, slug: str) -> CompanyEntry:
    return CompanyEntry.model_validate({"name": name, "ats": ats, "slug": slug})


def _job(title: str, tags: list[str] | None = None) -> dict[str, Any]:
    return {"title": title, "industry_tags": tags or []}


def test_parse_directory_dedupes_case_insensitively_except_lever() -> None:
    entries = parse_directory(DIRECTORY_CSV)

    assert [(e.ats, e.slug, e.name) for e in entries] == [
        ("greenhouse", "acme", "Acme"),
        ("lever", "Beta", "Beta"),
        ("lever", "beta", "Beta lower"),
        ("ashby", "gamma", "Gamma"),
        ("ashby", "noname", "noname"),
    ]


def test_evaluate_counts_matching_jobs_in_target_region_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs: list[tuple[dict[str, Any], dict[str, Any], bool | None]] = [
        (_job("Senior .NET Developer"), {}, True),
        (_job("C# Engineer"), {}, False),  # outside the region
        (_job("Backend Engineer", ["C#"]), {}, True),
        (_job("Account Executive"), {}, True),
    ]
    monkeypatch.setattr(discover_companies, "_fetch_company", lambda entry, **kw: jobs)

    candidate = evaluate(_entry("Acme", "ashby", "acme"), ["C#", ".NET"])

    assert candidate == Candidate(
        entry=_entry("Acme", "ashby", "acme"), matching_jobs=2, target_jobs=3
    )


def test_evaluate_falls_back_to_eu_host_for_lever(monkeypatch: pytest.MonkeyPatch) -> None:
    regions: list[str] = []

    def _fetch(entry: CompanyEntry, **kwargs: Any) -> list[Any] | None:
        regions.append(entry.region)
        return None if entry.region == "global" else [(_job(".NET Dev"), {}, True)]

    monkeypatch.setattr(discover_companies, "_fetch_company", _fetch)

    candidate = evaluate(_entry("Beta", "lever", "beta"), [".NET"])

    assert regions == ["global", "eu"]
    assert candidate is not None
    assert candidate.entry.region == "eu"


def test_evaluate_returns_none_for_unreachable_board(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discover_companies, "_fetch_company", lambda entry, **kw: None)

    assert evaluate(_entry("Gone", "ashby", "gone"), ["C#"]) is None


def test_merge_keeps_existing_and_respects_limit() -> None:
    existing = [_entry("Acme", "greenhouse", "acme")]
    found = [
        Candidate(_entry("Acme again", "greenhouse", "ACME"), 5, 5),
        Candidate(_entry("B", "ashby", "b"), 4, 4),
        Candidate(_entry("C", "ashby", "c"), 3, 3),
    ]

    merged = merge(existing, found, limit=1)

    assert [e.slug for e in merged] == ["acme", "b"]


def test_write_companies_keeps_other_keys_and_backs_up(tmp_path: Path) -> None:
    path = tmp_path / "companies.json"
    path.write_text(json.dumps({"_readme": "hi", "companies": []}), encoding="utf-8")

    write_companies(path, [_entry("Acme", "ashby", "acme")])

    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["_readme"] == "hi"
    assert "CC BY 4.0" in document["_attribution"]
    assert document["companies"] == [{"name": "Acme", "ats": "ashby", "slug": "acme"}]
    assert (tmp_path / "companies.json.bak").is_file()


def test_main_dry_run_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "companies.json"
    out.write_text(json.dumps({"companies": []}), encoding="utf-8")
    csv_path = tmp_path / "directory.csv"
    csv_path.write_text(DIRECTORY_CSV, encoding="utf-8")

    class _Settings:
        company_careers_path = str(out)
        default_profile_path = ""

    monkeypatch.setattr(discover_companies, "get_settings", lambda: _Settings())
    monkeypatch.setattr(
        discover_companies, "_fetch_company", lambda entry, **kw: [(_job(".NET Dev"), {}, True)]
    )

    assert main(["--csv-path", str(csv_path), "--terms", ".NET", "--dry-run"]) == 0

    assert "5 new companies" in capsys.readouterr().out
    assert load_companies(str(out)) == []


def test_main_writes_merged_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "companies.json"
    out.write_text(json.dumps({"companies": []}), encoding="utf-8")
    csv_path = tmp_path / "directory.csv"
    csv_path.write_text(DIRECTORY_CSV, encoding="utf-8")

    class _Settings:
        company_careers_path = str(out)
        default_profile_path = ""

    def _fetch(entry: CompanyEntry, **kwargs: Any) -> list[Any]:
        title = ".NET Dev" if entry.slug == "gamma" else "Designer"
        return [(_job(title), {}, True)]

    monkeypatch.setattr(discover_companies, "get_settings", lambda: _Settings())
    monkeypatch.setattr(discover_companies, "_fetch_company", _fetch)

    assert main(["--csv-path", str(csv_path), "--terms", ".NET", "--concurrency", "2"]) == 0

    assert [e.slug for e in load_companies(str(out))] == ["gamma"]


def _located(title: str, location: str | None, description: str = "") -> dict[str, Any]:
    return {"title": title, "industry_tags": [], "location": location, "description": description}


def test_evaluate_infers_country_and_counts_location_less_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs: list[tuple[dict[str, Any], dict[str, Any], bool | None]] = [
        (_located(".NET Developer", "Warsaw"), {}, True),
        (_located("C# Engineer", "Remote"), {}, None),
        (_located("C# Lead", "Austin, TX"), {}, False),
    ]
    monkeypatch.setattr(discover_companies, "_fetch_company", lambda entry, **kw: jobs)

    candidate = evaluate(_entry("Acme", "workable", "acme"), ["C#", ".NET"])

    assert candidate is not None
    assert candidate.entry.country == "PL"
    assert (candidate.matching_jobs, candidate.target_jobs) == (2, 2)


def test_evaluate_without_country_drops_location_less_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs: list[tuple[dict[str, Any], dict[str, Any], bool | None]] = [
        (_located("C# Engineer", "Remote"), {}, None),
    ]
    monkeypatch.setattr(discover_companies, "_fetch_company", lambda entry, **kw: jobs)

    candidate = evaluate(_entry("Acme", "ashby", "acme"), ["C#"])

    assert candidate is not None
    assert candidate.entry.country is None
    assert candidate.matching_jobs == 0


def test_evaluate_matches_descriptions_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    requested: list[bool] = []
    jobs: list[tuple[dict[str, Any], dict[str, Any], bool | None]] = [
        (_located("Backend Engineer", "Berlin", "We use C# and Azure"), {}, True),
    ]

    def _fake(entry: CompanyEntry, *, with_content: bool) -> Any:
        requested.append(with_content)
        return jobs

    monkeypatch.setattr(discover_companies, "_fetch_company", _fake)
    entry = _entry("Acme", "greenhouse", "acme")

    plain = evaluate(entry, ["C#"])
    deep = evaluate(entry, ["C#"], descriptions=True)

    assert plain is not None and plain.matching_jobs == 0
    assert deep is not None and deep.matching_jobs == 1
    assert requested == [False, True]


def test_parse_directory_accepts_new_vendors_and_only_full_workday_slugs() -> None:
    entries = parse_directory(
        "ats_vendor,company_name,board_slug\n"
        "smartrecruiters,Bosch,BoschGroup\n"
        "workable,Blue,blueground\n"
        "teamtailor,Pole,polestar\n"
        "workday,Nvidia,nvidia.wd5/NVIDIAExternalCareerSite\n"
        "workday,Bare,bare\n"
    )

    assert [(e.ats, e.slug) for e in entries] == [
        ("smartrecruiters", "BoschGroup"),
        ("workable", "blueground"),
        ("teamtailor", "polestar"),
        ("workday", "nvidia.wd5/NVIDIAExternalCareerSite"),
    ]
