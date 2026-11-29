# Company career sites

[Connectors index](../connectors.md)

Connector key: `company_careers` (`app/connectors/company_careers.py`).

## Purpose

Many companies never post on job boards, only on their own careers page. Those pages are
almost always served by an applicant tracking system (ATS) that exposes the same listings as a
public, keyless endpoint. This connector reads those endpoints for a curated list of companies.

## Company list

`sources/companies.json` (committed; bind-mounted into the `api` container at
`/app/sources`, path set via `COMPANY_CAREERS_PATH` in `docker-compose.yml`, empty by default
so the test suite never reads it). Each entry:

| Field     | Required | Meaning |
|-----------|----------|---------|
| `name`    | yes      | Company name stored on every offer |
| `ats`     | yes      | `greenhouse`, `lever`, `ashby`, `recruitee`, `personio`, `smartrecruiters`, `workable`, `teamtailor` or `workday` |
| `slug`    | yes      | Board id: `boards.greenhouse.io/<slug>`, `jobs.lever.co/<slug>`, `jobs.ashbyhq.com/<slug>`, `<slug>.recruitee.com`, `<slug>.jobs.personio.de`, `jobs.smartrecruiters.com/<slug>`, `apply.workable.com/<slug>`, `<slug>.teamtailor.com`; Workday: `<tenant>.<wdN>/<site>` from `https://<tenant>.<wdN>.myworkdayjobs.com/<site>` |
| `country` | no       | ISO 3166-1 alpha-2 home country, used only when a job's own location is empty or just "Remote" |
| `region`  | no       | `eu` for companies on Lever's EU instance (`api.eu.lever.co`) |

Invalid entries are logged and skipped; the file is re-read on every run, so edits apply on the
next fetch without a restart.

## Endpoints (all verified live 2026-11-25)

| ATS        | Endpoint | Location data |
|------------|----------|---------------|
| Greenhouse | `boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true` | free text (`location.name`, `offices[].location`); `content` is HTML-escaped |
| Lever      | `api.lever.co/v0/postings/{slug}?mode=json` | ISO `country` + free text |
| Ashby      | `api.ashbyhq.com/posting-api/job-board/{slug}` | free text + country *names*; `isListed: false` skipped |
| Recruitee  | `{slug}.recruitee.com/api/offers/` | ISO `country_code`; `published_at` is `YYYY-MM-DD HH:MM:SS UTC`, not ISO |
| Personio   | `{slug}.jobs.personio.de/xml?language=en` | XML, office city only |

Added 2026-11-29 (all verified live that day):

| ATS        | Endpoint | Location data |
|------------|----------|---------------|
| SmartRecruiters | `api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset=N`, details at `.../postings/{id}` | ISO `location.country` + `fullLocation`; listing has no description. An unknown slug answers 200 with 0 jobs |
| Workable   | `apply.workable.com/api/v1/widget/accounts/{slug}?details=true` | `locations[].countryCode` + city/country names; `telecommuting` = remote |
| Teamtailor | `{slug}.teamtailor.com/jobs.rss`, paged with `?offset=N` | RSS; `tt:locations` city/country names, `remoteStatus` (`none`/`hybrid`/`fully`) |
| Workday    | `POST {tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` (`limit` ≤ 20, `offset`), details at `GET .../wday/cxs/{tenant}/{site}{externalPath}` | Listing: `locationsText` ("3 Locations" for multi-location jobs) and the location segment of `externalPath`; details add `jobRequisitionLocation.country.alpha2Code`. `postedOn` is relative ("Posted 3 Days Ago") and localized, so requests send `Accept-Language: en-US`; `total` is only reliable on the first page |

SmartRecruiters and Workday need one request per job for its description. Those are made
only for jobs that pass the region filter, at most `MAX_DETAIL_FETCHES` (150) per company per
run; the rest are ingested without a description, and a failed detail request never drops the
job. Paged listings are capped (SmartRecruiters 2,000 jobs, Teamtailor 30 pages, Workday
1,000 jobs) so one huge employer cannot stall the run.

Greenhouse's EU instance (`job-boards.eu.greenhouse.io`) is assumed to
serve the same API at `boards-api.eu.greenhouse.io` (`region: eu`); that host could not be
checked live either.

## Pagination and failure handling

One company per pagination page; the cursor is the next company's index. `runner_kwargs` sets
`max_pages` to the list length and disables both early stops (`already_seen_stop_threshold`,
`sorted_by_recency`), because independent boards are not one recency-sorted feed. A failing
company (404, 403/429 block, unexpected payload) returns an empty page and the run moves on;
returning `None` would abort the whole run whenever the *first* company failed.

## Region filter

Only jobs in the EU-27, Switzerland, Norway or the UK are kept (`app/connectors/europe.py`).
Structured ISO codes win; otherwise free text is matched (accent-insensitive, whole-word)
against country names, regions (`EU`, `EMEA`, `DACH`, ...) and a list of major cities. An
explicit non-target country beats a city match ("Cambridge, Massachusetts, United States").
Location data with no place information ("Remote") falls back to the company's `country`.

## Seed config

Hourly schedule and `fetch_range: {"mode": "all"}`: boards list only currently open jobs, so
the shared "last 7 days" default would drop most of them. Descriptions are converted to plain
text to keep matcher prompts short. Salary, seniority and contract type are not mapped.

## Discovering companies

`make discover-companies` (`app/connectors/discover_companies.py`, run inside the `api`
container; pass options with `ARGS="..."`) builds the list in bulk instead of by hand:

1. Downloads the LastRound AI "ATS Company Directory" (CC BY 4.0, ~10k Greenhouse/Lever/Ashby
   boards; `--csv-path` for a local copy).
2. Fetches every board concurrently (`--concurrency`, default 8; Greenhouse without
   descriptions) and counts jobs in the target region whose title, department or team mentions
   a search term (default: the profile's starred skills, else `C#`/`.NET`). Lever and
   Greenhouse boards that fail on the global host are retried on the EU host.
   `--match-descriptions` also searches job descriptions (full payloads and the per-job
   detail requests above, so noticeably slower).
3. Guesses each company's home country (the most common target country among its jobs'
   locations), saves it as `country` and also counts its location-less ("Remote") jobs,
   which the connector keeps through the same fallback.
4. Appends the best companies (most matching jobs first, `--max` default 500, `--min-jobs`
   default 1) to the list, keeping existing entries and writing `companies.json.bak`.

`--dry-run` prints the result without writing; `--limit-boards N` checks only the first N.
Without `--match-descriptions`, matching is title/department/team only, which misses jobs
that mention C# only in the description. Directory rows for SmartRecruiters, Workable and
Teamtailor are used when present; Workday rows only when the slug is `<tenant>.<wdN>/<site>`,
since a bare tenant name cannot be fetched.

### Scheduled discovery and the Jobs tab

The API also runs discovery on its own as the `company:discovery` scheduler job
(`run_company_discovery_job` in `app/scheduler/service.py`): every
`COMPANY_DISCOVERY_INTERVAL_SECONDS` (default 7200 = 2 hours, `<= 0` disables it), first run
one interval after startup. Each run downloads the directory, checks every board against the
profile's starred skills and appends at most `COMPANY_DISCOVERY_MAX_NEW` (default 100) new
companies to `companies.json`; `COMPANY_DISCOVERY_MATCH_DESCRIPTIONS=true` turns on
description matching. It runs in the scheduler's thread pool (10-30 minutes of blocking
HTTP), `max_instances=1` so passes never overlap, and the file is written via a temp file and
rename so the connector never reads a half-written list. Per-board 404/403 log lines from
discovery threads (`company-discovery-*`) are filtered out of the api logs. It does nothing
while `COMPANY_CAREERS_PATH` is empty.

The frontend's **Jobs** tab (`/jobs`, `frontend/src/pages/JobsPage.tsx`) lists the scheduler's
background jobs (company discovery, backlog scoring, blocked-detail retry, proxy pool top-up)
with their schedule, next run and last run, and turns each on or off or starts it once
("Run now"). API: `GET /scheduler/jobs`, `PUT /scheduler/jobs/{job_id}/enabled`,
`POST /scheduler/jobs/{job_id}/run`. The on/off switch is stored in the `background_jobs`
table and re-applied at startup (`app/scheduler/background_jobs.py`); company discovery also
stores its last start, end, status and summary there.
