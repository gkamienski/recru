"""Discover companies for the `company_careers` connector from a public ATS directory.

Run inside the api container (it has network access and the right settings):

    docker compose exec api python -m app.connectors.discover_companies

What it does:

1. Downloads a CSV directory of company job boards (default: the LastRound AI "ATS Company
   Directory", CC BY 4.0, ~10k Greenhouse/Lever/Ashby boards; columns `ats_vendor`,
   `company_name`, `board_slug`). `--csv-path` reads a local file instead.
2. Fetches every board (concurrently, titles only where the ATS allows it) and counts the jobs
   that are located in the target countries (EU-27 + CH/NO/UK) and whose title, department or
   team mentions one of the search terms -- by default the active profile's starred (hard)
   skills, e.g. "C#" and ".NET". `--match-descriptions` also searches the job descriptions
   (slower: full payloads, plus per-job requests for SmartRecruiters and Workday).
3. Guesses each company's home country from where its target-region jobs are, stores it as
   the entry's `country` and counts its location-less ("Remote") jobs too -- the connector
   keeps those through the same `country` fallback.
4. Merges the companies with at least `--min-jobs` such jobs, best first, up to `--max`, into
   the company list (`Settings.company_careers_path`), keeping every existing entry. The
   previous file is kept as `<name>.bak`.

Nothing is written with `--dry-run`. A full run makes one request per board (~10k) and takes
roughly 10-30 minutes depending on the connection.

The scheduler also runs `run_discovery` on its own every
`Settings.company_discovery_interval_seconds` (default 2 hours, `company:discovery` job).
"""

import argparse
import csv
import io
import json
import logging
import shutil
import sys
import threading
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings
from app.connectors.company_careers import (
    _WORKDAY_SLUG_RE,
    CompanyEntry,
    _fetch_company,
    load_companies,
)
from app.connectors.europe import target_country_code
from app.connectors.http import BlockedFetchError
from app.db.default_profile import load_default_profile
from app.llm.matcher import _term_found
from app.schemas.profile import hard_skill_names

logger = logging.getLogger(__name__)

DEFAULT_DIRECTORY_URL = (
    "https://datahub.io/lastroundai-hiring-data/lastroundai-hiring-data/_r/-/ats-directory/"
    "lastroundai-ats-company-directory-2026-08.csv"
)
SUPPORTED_ATS = {
    "greenhouse",
    "lever",
    "ashby",
    "recruitee",
    "personio",
    "smartrecruiters",
    "workable",
    "teamtailor",
    "workday",
}
FALLBACK_TERMS = ["C#", ".NET"]
DIRECTORY_ATTRIBUTION = (
    "Companies added by app.connectors.discover_companies come from the LastRound AI "
    "'ATS Company Directory' (datahub.io/lastroundai-hiring-data), licensed CC BY 4.0."
)


# Worker threads of a discovery run; `_QuietDiscoveryThreads` drops their per-board log
# noise (thousands of expected 404s for stale boards) so a scheduled run does not flood the
# api logs, while the same loggers keep working for the connector's own runs.
DISCOVERY_THREAD_PREFIX = "company-discovery"


class _QuietDiscoveryThreads(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.threadName or "").startswith(DISCOVERY_THREAD_PREFIX)


_quiet_filter = _QuietDiscoveryThreads()
for _noisy in ("app.connectors.http", "app.connectors.company_careers"):
    logging.getLogger(_noisy).addFilter(_quiet_filter)


@dataclass(frozen=True)
class Candidate:
    entry: CompanyEntry
    matching_jobs: int
    target_jobs: int


@dataclass
class DiscoverySummary:
    boards_checked: int
    found: list[Candidate]
    existing: int
    added: list[CompanyEntry] = field(default_factory=list)
    written: bool = False


def parse_directory(text: str) -> list[CompanyEntry]:
    """Directory rows -> unique company entries for the supported ATS vendors."""
    entries: dict[tuple[str, str], CompanyEntry] = {}
    for row in csv.DictReader(io.StringIO(text)):
        ats = (row.get("ats_vendor") or "").strip().lower()
        slug = (row.get("board_slug") or "").strip()
        name = (row.get("company_name") or "").strip() or slug
        if ats not in SUPPORTED_ATS or not slug:
            continue
        if ats == "workday" and not _WORKDAY_SLUG_RE.match(slug):
            continue  # needs "<tenant>.<wdN>/<site>"; a bare tenant name cannot be fetched
        # Greenhouse/Ashby slugs are case-insensitive, Lever's are not.
        key = (ats, slug if ats == "lever" else slug.lower())
        if key not in entries:
            entries[key] = CompanyEntry.model_validate({"name": name, "ats": ats, "slug": slug})
    return list(entries.values())


def default_terms() -> list[str]:
    try:
        profile = load_default_profile(Path(get_settings().default_profile_path))
    except Exception:  # any profile problem just means "use the fallback terms"
        profile = None
    terms = hard_skill_names(profile) if profile is not None else []
    return terms or FALLBACK_TERMS


def _matches(job: dict[str, Any], terms: Iterable[str], *, descriptions: bool = False) -> bool:
    parts = [str(job.get("title") or ""), *(str(tag) for tag in job.get("industry_tags") or [])]
    if descriptions:
        parts.append(str(job.get("description") or ""))
    haystack = " ".join(parts).lower()
    return any(_term_found(term, haystack) for term in terms)


def guess_country(jobs: Iterable[dict[str, Any]]) -> str | None:
    """The most common target country among the jobs' locations, if any names one."""
    codes = Counter(
        code for job in jobs if (code := target_country_code([job.get("location")])) is not None
    )
    return codes.most_common(1)[0][0] if codes else None


def evaluate(
    entry: CompanyEntry, terms: list[str], *, descriptions: bool = False
) -> Candidate | None:
    """Fetch one board; None if it is unreachable (also tries the EU host for Lever and
    Greenhouse, since the directory does not say which region a board lives in)."""
    variants = [entry]
    if entry.ats in ("lever", "greenhouse"):
        variants.append(entry.model_copy(update={"region": "eu"}))
    for variant in variants:
        try:
            jobs = _fetch_company(variant, with_content=descriptions)
        except BlockedFetchError:
            jobs = None
        if jobs is None:
            continue
        in_target = [normalized for normalized, _raw, target in jobs if target is True]
        country = variant.country or guess_country(in_target)
        if country is not None:
            # The connector keeps location-less jobs of a company with a target `country`.
            in_target += [normalized for normalized, _raw, target in jobs if target is None]
            variant = variant.model_copy(update={"country": country})
        matching = sum(1 for job in in_target if _matches(job, terms, descriptions=descriptions))
        return Candidate(entry=variant, matching_jobs=matching, target_jobs=len(in_target))
    return None


def discover(
    entries: list[CompanyEntry],
    terms: list[str],
    *,
    concurrency: int,
    min_jobs: int,
    descriptions: bool = False,
) -> list[Candidate]:
    found: list[Candidate] = []
    done = 0
    lock = threading.Lock()
    with ThreadPoolExecutor(
        max_workers=concurrency, thread_name_prefix=DISCOVERY_THREAD_PREFIX
    ) as pool:
        futures = {
            pool.submit(evaluate, entry, terms, descriptions=descriptions): entry
            for entry in entries
        }
        for future in as_completed(futures):
            candidate = future.result()
            with lock:
                done += 1
                if candidate is not None and candidate.matching_jobs >= min_jobs:
                    found.append(candidate)
                if done % 250 == 0 or done == len(entries):
                    print(f"  checked {done}/{len(entries)} boards, {len(found)} match so far")
    found.sort(key=lambda c: (-c.matching_jobs, -c.target_jobs, c.entry.name.lower()))
    return found


def merge(existing: list[CompanyEntry], found: list[Candidate], limit: int) -> list[CompanyEntry]:
    def key(entry: CompanyEntry) -> tuple[str, str]:
        return entry.ats, entry.slug if entry.ats == "lever" else entry.slug.lower()

    seen = {key(entry) for entry in existing}
    added: list[CompanyEntry] = []
    for candidate in found:
        if len(added) >= limit:
            break
        if key(candidate.entry) not in seen:
            seen.add(key(candidate.entry))
            added.append(candidate.entry)
    return [*existing, *added]


def write_companies(path: Path, companies: list[CompanyEntry]) -> None:
    previous: dict[str, Any] = {}
    if path.is_file():
        shutil.copyfile(path, path.with_suffix(path.suffix + ".bak"))
        loaded = json.loads(path.read_text(encoding="utf-8"))
        previous = loaded if isinstance(loaded, dict) else {}
    document = {
        **{k: v for k, v in previous.items() if k != "companies"},
        "_attribution": DIRECTORY_ATTRIBUTION,
        "companies": [c.model_dump(exclude_defaults=True) for c in companies],
    }
    # Write-then-rename, so the connector (which re-reads the file on every run) never sees
    # a half-written list.
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(path)


def download_directory(url: str = DEFAULT_DIRECTORY_URL) -> str:
    response = httpx.get(url, follow_redirects=True, timeout=120.0)
    response.raise_for_status()
    return response.text


def run_discovery(
    directory_text: str,
    out_path: Path,
    *,
    terms: list[str],
    max_new: int,
    min_jobs: int = 1,
    concurrency: int = 8,
    descriptions: bool = False,
    limit_boards: int | None = None,
    dry_run: bool = False,
) -> DiscoverySummary:
    """Check every directory board and merge the best new companies into `out_path`."""
    entries = parse_directory(directory_text)
    if limit_boards:
        entries = entries[:limit_boards]
    found = discover(
        entries, terms, concurrency=concurrency, min_jobs=min_jobs, descriptions=descriptions
    )
    existing = load_companies(str(out_path))
    merged = merge(existing, found, max_new)
    summary = DiscoverySummary(
        boards_checked=len(entries),
        found=found,
        existing=len(existing),
        added=merged[len(existing) :],
    )
    if summary.added and not dry_run:
        write_companies(out_path, merged)
        summary.written = True
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Discover companies with matching jobs from a public ATS directory."
    )
    parser.add_argument("--csv-url", default=DEFAULT_DIRECTORY_URL)
    parser.add_argument("--csv-path", help="read the directory from a local CSV instead")
    parser.add_argument("--terms", nargs="+", help="default: the profile's starred skills")
    parser.add_argument("--max", type=int, default=500, help="max companies to add")
    parser.add_argument("--min-jobs", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--limit-boards", type=int, help="only check the first N boards")
    parser.add_argument(
        "--match-descriptions",
        action="store_true",
        help="also match terms in job descriptions (slower, finds more companies)",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    # Thousands of 404s for stale boards are expected here; keep the per-request error logs
    # of the shared HTTP helper out of the console.
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("app.connectors.http").setLevel(logging.CRITICAL)
    logging.getLogger("app.connectors.company_careers").setLevel(logging.CRITICAL)

    out_path = Path(get_settings().company_careers_path or "sources/companies.json")
    terms = args.terms or default_terms()

    if args.csv_path:
        text = Path(args.csv_path).read_text(encoding="utf-8")
    else:
        print(f"Downloading directory: {args.csv_url}")
        text = download_directory(args.csv_url)
    print(f"Checking boards for terms {terms} (concurrency {args.concurrency})")

    summary = run_discovery(
        text,
        out_path,
        terms=terms,
        max_new=args.max,
        min_jobs=args.min_jobs,
        concurrency=args.concurrency,
        descriptions=args.match_descriptions,
        limit_boards=args.limit_boards,
        dry_run=args.dry_run,
    )

    print(f"\n{len(summary.found)} companies have matching jobs in target countries; top 20:")
    for candidate in summary.found[:20]:
        print(
            f"  {candidate.matching_jobs:3d} matching / {candidate.target_jobs:4d} in region  "
            f"{candidate.entry.name} ({candidate.entry.ats}:{candidate.entry.slug})"
        )
    print(f"\n{len(summary.added)} new companies (existing list: {summary.existing}).")
    if args.dry_run:
        print("Dry run: nothing written.")
    elif summary.written:
        total = summary.existing + len(summary.added)
        print(f"Written {total} companies to {out_path} (backup: {out_path.name}.bak).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
