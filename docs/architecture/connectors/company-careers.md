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
| `ats`     | yes      | `greenhouse`, `lever`, `ashby`, `recruitee` or `personio` |
| `slug`    | yes      | Board id: `boards.greenhouse.io/<slug>`, `jobs.lever.co/<slug>`, `jobs.ashbyhq.com/<slug>`, `<slug>.recruitee.com`, `<slug>.jobs.personio.de` |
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

SmartRecruiters and Workable were left out: their endpoints could not be verified at
implementation time. Greenhouse's EU instance (`job-boards.eu.greenhouse.io`) is assumed to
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
container) builds the list in bulk instead of by hand:

1. Downloads the LastRound AI "ATS Company Directory" (CC BY 4.0, ~10k Greenhouse/Lever/Ashby
   boards; `--csv-path` for a local copy).
2. Fetches every board concurrently (`--concurrency`, default 8; Greenhouse without
   descriptions) and counts jobs in the target region whose title, department or team mentions
   a search term (default: the profile's starred skills, else `C#`/`.NET`). Lever and
   Greenhouse boards that fail on the global host are retried on the EU host.
3. Appends the best companies (most matching jobs first, `--max` default 500, `--min-jobs`
   default 1) to the list, keeping existing entries and writing `companies.json.bak`.

`--dry-run` prints the result without writing; `--limit-boards N` checks only the first N.
Title-only matching misses jobs that mention C# only in the description; it is meant as a
high-precision first pass. Added entries carry no `country`, so their "Remote"-only jobs are
dropped by the region filter.
