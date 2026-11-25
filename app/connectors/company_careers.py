"""Company career sites: offers published directly by companies through their applicant
tracking system (ATS), instead of on a job board.

Most companies do not host their careers page themselves: it is served by an ATS that exposes
the same data as a public, keyless JSON/XML endpoint. One connector covers every company in a
curated list (`Settings.company_careers_path`, a JSON file of `{"name", "ats", "slug", ...}`
entries), one company per pagination "page":

| ATS        | Endpoint                                                        |
|------------|-----------------------------------------------------------------|
| greenhouse | https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true |
| lever      | https://api.lever.co/v0/postings/{slug}?mode=json (EU: api.eu.lever.co) |
| ashby      | https://api.ashbyhq.com/posting-api/job-board/{slug}            |
| recruitee  | https://{slug}.recruitee.com/api/offers/                        |
| personio   | https://{slug}.jobs.personio.de/xml?language=en                 |

Only jobs located in the EU-27, Switzerland, Norway or the UK are kept (`europe.py`); a job
whose location data says nothing usable ("Remote") falls back to the company's own `country`.

A failure for one company (unknown slug, 404, 403/429 block, malformed payload) is logged and
skipped -- it must never abort the run, which would otherwise happen whenever the *first*
company in the list fails (`run_paginated_ingestion` treats a failed first page as fatal).

Each successful company fetch is a complete snapshot of that company's open jobs, so after a
run, offers that a fetched company no longer lists are marked closed (`Offer.closed_at`, see
`app/ingestion/expiry.py`); companies that failed in that run are left untouched.
"""

import html
import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.connectors.base import JobBoardConnector
from app.connectors.europe import code_is_target, location_in_target
from app.connectors.http import BlockedFetchError, fetch_json, fetch_xml
from app.db.models import Source
from app.ingestion.expiry import SnapshotTracking, sync_closed_offers
from app.ingestion.types import IngestionResult

logger = logging.getLogger(__name__)

NAME = "Company career sites"

AtsName = Literal["greenhouse", "lever", "ashby", "recruitee", "personio"]

_TAG_RE = re.compile(r"<[^>]+>")
_BLANK_LINES_RE = re.compile(r"\n\s*\n+")


class CompanyEntry(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    name: str = Field(min_length=1)
    ats: AtsName
    slug: str = Field(min_length=1)
    # ISO 3166-1 alpha-2 of the company's home country, used only when a job's own location
    # data is empty or uninformative ("Remote").
    country: str | None = None
    # Lever and Greenhouse host EU-region customers on separate API hosts.
    region: Literal["global", "eu"] = "global"


def load_companies(path_setting: str) -> list[CompanyEntry]:
    """Read and validate the company list; invalid entries are logged and skipped."""
    if not path_setting:
        return []
    path = Path(path_setting)
    if not path.is_file():
        logger.warning("company careers list not found at %s", path)
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        logger.exception("company careers list at %s is not valid JSON", path)
        return []
    items = raw.get("companies") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        logger.error("company careers list at %s has no 'companies' array", path)
        return []

    companies: list[CompanyEntry] = []
    for index, item in enumerate(items):
        try:
            companies.append(CompanyEntry.model_validate(item))
        except ValidationError as exc:
            logger.warning("skipping invalid company entry #%d in %s: %s", index, path, exc)
    return companies


def html_to_text(value: str | None) -> str | None:
    """Plain text for the matcher's prompt: tags dropped, entities decoded, blank runs merged."""
    if not value:
        return None
    text = html.unescape(_TAG_RE.sub("\n", html.unescape(value)))
    text = _BLANK_LINES_RE.sub("\n\n", text).strip()
    return text or None


def _iso_from_epoch_ms(value: Any) -> str | None:
    if not isinstance(value, int | float):
        return None
    return datetime.fromtimestamp(value / 1000, tz=UTC).isoformat()


def _iso_from_recruitee(value: Any) -> str | None:
    # Recruitee formats timestamps as "2026-11-18 16:23:32 UTC", not ISO 8601.
    if not isinstance(value, str) or not value:
        return None
    try:
        return (
            datetime.strptime(value.removesuffix(" UTC"), "%Y-%m-%d %H:%M:%S")
            .replace(tzinfo=UTC)
            .isoformat()
        )
    except ValueError:
        return value


def _join(parts: list[str | None], separator: str = "; ") -> str | None:
    unique = list(dict.fromkeys(part.strip() for part in parts if part and part.strip()))
    return separator.join(unique) if unique else None


def _offer(
    company: CompanyEntry,
    *,
    job_id: Any,
    title: Any,
    url: Any,
    location: str | None,
    remote: bool,
    posted_at: str | None,
    description: str | None,
    tags: list[Any],
) -> dict[str, Any]:
    """A job normalized to the shape `map_offer` turns into an `Offer` dict, kept alongside
    the raw ATS payload so the persisted raw payload stays the unmodified source data."""
    return {
        "external_id": f"{company.ats}:{company.slug}:{job_id}",
        "title": str(title or "").strip(),
        "company": company.name,
        "canonical_url": str(url) if url else None,
        "location": location,
        "remote": remote,
        "posted_at": posted_at,
        "description": description,
        "industry_tags": [str(tag) for tag in tags if tag],
    }


# --- per-ATS adapters: payload -> list of (normalized job, raw job, in_target) -------------

_Job = tuple[dict[str, Any], dict[str, Any], bool | None]


def _greenhouse_jobs(company: CompanyEntry, payload: Any) -> list[_Job] | None:
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        return None
    result: list[_Job] = []
    for raw in (job for job in jobs if isinstance(job, dict)):
        location = (raw.get("location") or {}).get("name")
        offices = [
            office.get("location") or office.get("name")
            for office in raw.get("offices") or []
            if isinstance(office, dict)
        ]
        departments = [
            dept.get("name") for dept in raw.get("departments") or [] if isinstance(dept, dict)
        ]
        texts = [location, *offices]
        normalized = _offer(
            company,
            job_id=raw.get("id"),
            title=raw.get("title"),
            url=raw.get("absolute_url"),
            location=_join([location, *offices]),
            remote="remote" in " ".join(t or "" for t in texts).lower(),
            posted_at=raw.get("first_published") or raw.get("updated_at"),
            description=html_to_text(raw.get("content")),
            tags=departments,
        )
        result.append((normalized, raw, location_in_target(texts)))
    return result


def _lever_jobs(company: CompanyEntry, payload: Any) -> list[_Job] | None:
    if not isinstance(payload, list):
        return None
    result: list[_Job] = []
    for raw in (job for job in payload if isinstance(job, dict)):
        categories = raw.get("categories") or {}
        all_locations = [str(loc) for loc in categories.get("allLocations") or []]
        location = categories.get("location")
        lists_text = "\n\n".join(
            f"{item.get('text', '')}\n{html_to_text(item.get('content')) or ''}"
            for item in raw.get("lists") or []
            if isinstance(item, dict)
        )
        description = _join(
            [html_to_text(raw.get("description")), lists_text, raw.get("additionalPlain")],
            separator="\n\n",
        )
        country = raw.get("country")
        in_target = location_in_target(
            [location, *all_locations], [country] if isinstance(country, str) else []
        )
        normalized = _offer(
            company,
            job_id=raw.get("id"),
            title=raw.get("text"),
            url=raw.get("hostedUrl"),
            location=_join([location, *all_locations]),
            remote=str(raw.get("workplaceType") or "").lower() == "remote",
            posted_at=_iso_from_epoch_ms(raw.get("createdAt")),
            description=description,
            tags=[categories.get("department"), categories.get("team")],
        )
        result.append((normalized, raw, in_target))
    return result


def _ashby_country(entry: Any) -> str | None:
    if not isinstance(entry, dict):
        return None
    postal = (entry.get("address") or {}).get("postalAddress") or {}
    country = postal.get("addressCountry")
    return str(country) if country else None


def _ashby_jobs(company: CompanyEntry, payload: Any) -> list[_Job] | None:
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        return None
    result: list[_Job] = []
    for raw in (job for job in jobs if isinstance(job, dict)):
        if raw.get("isListed") is False:
            continue
        secondary = [loc for loc in raw.get("secondaryLocations") or [] if isinstance(loc, dict)]
        locations = [raw.get("location"), *(loc.get("location") for loc in secondary)]
        countries = [_ashby_country(raw), *(_ashby_country(loc) for loc in secondary)]
        normalized = _offer(
            company,
            job_id=raw.get("id"),
            title=raw.get("title"),
            url=raw.get("jobUrl"),
            location=_join(locations),
            remote=bool(raw.get("isRemote")),
            posted_at=raw.get("publishedAt"),
            description=raw.get("descriptionPlain") or html_to_text(raw.get("descriptionHtml")),
            tags=[raw.get("department"), raw.get("team")],
        )
        # Ashby reports country *names* ("Germany", "European Union"), matched as text.
        result.append((normalized, raw, location_in_target([*locations, *countries])))
    return result


def _recruitee_jobs(company: CompanyEntry, payload: Any) -> list[_Job] | None:
    offers = payload.get("offers") if isinstance(payload, dict) else None
    if not isinstance(offers, list):
        return None
    result: list[_Job] = []
    for raw in (offer for offer in offers if isinstance(offer, dict)):
        city, country = raw.get("city"), raw.get("country")
        code = raw.get("country_code")
        description = _join(
            [html_to_text(raw.get("description")), html_to_text(raw.get("requirements"))],
            separator="\n\n",
        )
        normalized = _offer(
            company,
            job_id=raw.get("id"),
            title=raw.get("title"),
            url=raw.get("careers_url"),
            location=_join([raw.get("location"), city, country], separator=", "),
            remote=bool(raw.get("remote")),
            posted_at=_iso_from_recruitee(raw.get("published_at") or raw.get("created_at")),
            description=description,
            tags=[raw.get("department"), *(str(t) for t in raw.get("tags") or [])],
        )
        in_target = location_in_target(
            [city, country, raw.get("location")], [code] if isinstance(code, str) else []
        )
        result.append((normalized, raw, in_target))
    return result


def _personio_jobs(company: CompanyEntry, root: ET.Element) -> list[_Job]:
    result: list[_Job] = []
    for position in root.iter("position"):
        raw = {
            child.tag: (child.text or "").strip()
            for child in position
            if child.tag not in ("jobDescriptions", "additionalOffices")
        }
        sections = [
            f"{(jd.findtext('name') or '').strip()}\n{html_to_text(jd.findtext('value')) or ''}"
            for jd in position.iter("jobDescription")
        ]
        raw["jobDescriptions"] = "\n\n".join(sections)
        offices = [raw.get("office")] + [
            (office.text or "").strip() for office in position.iter("additionalOffice")
        ]
        job_id = raw.get("id")
        normalized = _offer(
            company,
            job_id=job_id,
            title=raw.get("name"),
            url=f"https://{company.slug}.jobs.personio.de/job/{job_id}" if job_id else None,
            location=_join(offices),
            remote="remote" in " ".join(o or "" for o in offices).lower(),
            posted_at=raw.get("createdAt") or None,
            description=raw["jobDescriptions"] or None,
            tags=[raw.get("department"), raw.get("occupationCategory")],
        )
        result.append((normalized, raw, location_in_target(offices)))
    return result


def _fetch_company(company: CompanyEntry, *, with_content: bool = True) -> list[_Job] | None:
    """Fetch and adapt one company's board. `with_content=False` skips Greenhouse's job
    descriptions (an order of magnitude smaller payload) for bulk discovery runs."""
    if company.ats == "personio":
        root = fetch_xml(
            f"https://{company.slug}.jobs.personio.de/xml",
            source_name=f"{NAME} ({company.name})",
            logger=logger,
            params={"language": "en"},
        )
        return None if root is None else _personio_jobs(company, root)

    if company.ats == "greenhouse":
        # EU-region boards (job-boards.eu.greenhouse.io) are assumed to mirror the global
        # API under the `eu.` subdomain; not verified live at implementation time.
        host = (
            "boards-api.eu.greenhouse.io" if company.region == "eu" else "boards-api.greenhouse.io"
        )
        url = f"https://{host}/v1/boards/{company.slug}/jobs"
        params: dict[str, Any] = {"content": "true"} if with_content else {}
    elif company.ats == "lever":
        host = "api.eu.lever.co" if company.region == "eu" else "api.lever.co"
        url = f"https://{host}/v0/postings/{company.slug}"
        params = {"mode": "json"}
    elif company.ats == "ashby":
        url = f"https://api.ashbyhq.com/posting-api/job-board/{company.slug}"
        params = {}
    else:  # recruitee
        url = f"https://{company.slug}.recruitee.com/api/offers/"
        params = {}

    payload = fetch_json(
        url, source_name=f"{NAME} ({company.name})", logger=logger, params=params, timeout=30.0
    )
    if payload is None:
        return None
    adapters = {
        "greenhouse": _greenhouse_jobs,
        "lever": _lever_jobs,
        "ashby": _ashby_jobs,
        "recruitee": _recruitee_jobs,
    }
    jobs = adapters[company.ats](company, payload)
    if jobs is None:
        logger.error("%s returned an unexpected payload shape for %s", NAME, company.name)
    return jobs


def _keep(company: CompanyEntry, in_target: bool | None) -> bool:
    if in_target is None:
        return code_is_target(company.country)
    return in_target


class CompanyCareersConnector(JobBoardConnector):
    """One "page" per company in the list; the cursor is the next company's index."""

    name = NAME

    def __init__(self, companies_path: str | None = None) -> None:
        self._companies_path = companies_path
        # Set for the duration of one `run`; `fetch_page` (on worker threads) records into it.
        self._tracking: SnapshotTracking | None = None

    async def run(
        self, session: AsyncSession, source: Source, force_refresh: bool = False
    ) -> IngestionResult:
        if self._tracking is not None:
            # Another run is in flight and owns closing; just ingest.
            return await super().run(session, source, force_refresh)
        tracking = SnapshotTracking()
        self._tracking = tracking
        try:
            result = await super().run(session, source, force_refresh)
        finally:
            self._tracking = None
        if result.ok:
            closed, reopened = await sync_closed_offers(session, source.id, tracking)
            if closed or reopened:
                logger.info("%s: %d offer(s) closed, %d reopened", NAME, closed, reopened)
        return result

    def companies(self) -> list[CompanyEntry]:
        path = self._companies_path
        return load_companies(path if path is not None else get_settings().company_careers_path)

    def default_url(self) -> str:
        return "https://boards-api.greenhouse.io/v1/boards"  # informational only

    def build_params(
        self, config: dict[str, Any], *, cursor: Any, page_size: int
    ) -> dict[str, Any]:
        return {}

    def next_cursor(
        self, payload: Any, offers: list[dict[str, Any]], *, cursor: Any, page_size: int
    ) -> Any | None:
        return None

    def runner_kwargs(self, config: dict[str, Any]) -> dict[str, Any]:
        return {
            # One page per company, so the page cap must cover the whole list.
            "max_pages": len(self.companies()) + 1,
            # Companies are independent boards, not one recency-sorted feed: neither "N
            # already-seen offers in a row" nor "a page older than `since`" says anything
            # about the next company, so both early stops are disabled.
            "already_seen_stop_threshold": 1_000_000,
            "sorted_by_recency": False,
        }

    def fetch_page(
        self, config: dict[str, Any], cursor: Any, page_size: int
    ) -> tuple[list[dict[str, Any]], Any | None] | None:
        companies = self.companies()
        index = cursor if isinstance(cursor, int) else 0
        if index >= len(companies):
            if not companies:
                logger.warning("%s: company list is empty, nothing to fetch", NAME)
            return [], None

        company = companies[index]
        next_cursor = index + 1 if index + 1 < len(companies) else None
        try:
            jobs = _fetch_company(company)
        except BlockedFetchError as exc:
            logger.warning(
                "%s: %s blocked the request (HTTP %d)", NAME, company.name, exc.status_code
            )
            jobs = None
        if jobs is None:
            # Skip this company instead of failing the page (see module docstring).
            return [], next_cursor

        tracking = self._tracking
        if tracking is not None:
            tracking.fetched_prefixes.add(f"{company.ats}:{company.slug}:")
            tracking.seen_external_ids.update(
                str(normalized["external_id"]) for normalized, _raw, _target in jobs
            )

        kept = [
            {"normalized": normalized, "raw": raw, "ats": company.ats, "slug": company.slug}
            for normalized, raw, in_target in jobs
            if _keep(company, in_target)
        ]
        logger.info(
            "%s: %s (%s/%s) -> %d job(s), %d in target countries",
            NAME,
            company.name,
            company.ats,
            company.slug,
            len(jobs),
            len(kept),
        )
        return kept, next_cursor

    def map_offer(self, source_id: int, raw: dict[str, Any]) -> dict[str, Any]:
        normalized = raw.get("normalized") or {}
        return {
            "source_id": source_id,
            "external_id": normalized.get("external_id"),
            "canonical_url": normalized.get("canonical_url"),
            "title": normalized.get("title") or "",
            "company": normalized.get("company") or "",
            "location": normalized.get("location"),
            "remote": bool(normalized.get("remote")),
            "seniority": None,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": "PLN",
            "contract_type": None,
            "posted_at": normalized.get("posted_at"),
            "description": normalized.get("description"),
            "industry_tags": normalized.get("industry_tags") or [],
        }
