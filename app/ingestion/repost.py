"""Repost key: recognises the same job posted again, on another board or under a new URL.

`dedup_hash` (app/ingestion/dedup.py) keys on the canonical URL, so the same job posted on two
boards, or re-posted on one board under a new URL, becomes two Offers. The repost key ties them
back together for one purpose only: an application recorded on any of them (`Offer.applied_at`)
covers the others, so the offer list does not show a job the user already applied to just
because it came back from somewhere else.

The key is the job title plus the company name, both normalised so that board-specific noise
does not split them: case, Polish diacritics, punctuation, gender markers such as "(k/m)" or
"(m/f/d)", and legal-form suffixes such as "sp. z o.o." or "GmbH". Location and salary are left
out on purpose: boards format them differently, and a repost often changes the salary range.
"""

import hashlib
import re
import unicodedata
from datetime import UTC, datetime, timedelta

from app.config import get_settings

# Legal-form suffixes stripped from the end of a company name, longest forms first so that
# "sp. z o.o. sp.k." is removed whole. Matched after punctuation has been turned into spaces.
_LEGAL_SUFFIXES = (
    "sp z o o sp k",
    "sp z o o sp j",
    "sp z o o",
    "spolka z ograniczona odpowiedzialnoscia",
    "spolka akcyjna",
    "sp k",
    "sp j",
    "s a",
    "s r o",
    "gmbh",
    "ltd",
    "limited",
    "inc",
    "llc",
    "plc",
    "corp",
    "bv",
    "b v",
    "ag",
    "sa",
    "ab",
    "oy",
    "as",
    "srl",
)

# Gender markers job titles carry on Polish and German boards: "(k/m)", "(m/f/d)", "(f/m/x)" ...
_GENDER_MARKER = re.compile(r"\(\s*[kmfdxwn](\s*/\s*[kmfdxwn]){1,3}\s*\)", re.IGNORECASE)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _fold(text: str) -> str:
    """Lowercase, drop diacritics (including Polish ł, which NFKD leaves alone), and turn every
    run of non-alphanumeric characters into a single space."""
    text = text.lower().replace("ł", "l")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return _NON_ALNUM.sub(" ", text).strip()


def normalize_title(title: str) -> str:
    return _fold(_GENDER_MARKER.sub(" ", title))


def normalize_company(company: str) -> str:
    folded = _fold(company)
    for suffix in _LEGAL_SUFFIXES:
        if folded.endswith(" " + suffix):
            return folded[: -len(suffix) - 1].strip()
    return folded


def compute_repost_key(title: str, company: str) -> str:
    key = f"{normalize_title(title)}|{normalize_company(company)}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def applied_cooldown_cutoff(now: datetime | None = None) -> datetime | None:
    """Applications recorded at or after this still keep an offer (and its reposts) out of the
    main offer list; None when the cooldown never ends (`applied_cooldown_days` <= 0)."""
    days = get_settings().applied_cooldown_days
    if days <= 0:
        return None
    return (now or datetime.now(UTC)) - timedelta(days=days)
