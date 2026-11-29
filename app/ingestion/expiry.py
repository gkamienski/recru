"""When an offer counts as expired, and how snapshot sources close vanished offers.

Two rules, because sources differ in what a fetch can prove:

- Snapshot sources (`SNAPSHOT_CONNECTORS`, currently only `company_careers`) return a
  company's *complete* list of open jobs on every fetch, so an offer missing from a successful
  fetch really is gone: the connector stamps `Offer.closed_at` (and clears it if the job ever
  comes back). Age says nothing about such an offer -- a company may keep a role open for
  months -- so the age rule does not apply to them.
- Every other source is a job board whose connector stops early once it reaches known offers
  and only looks at a recent window, so absence proves nothing. There an offer older than
  `Settings.offer_max_age_days` (by `posted_at`, else first-seen `created_at`) counts as
  expired; boards typically keep a posting up for about 30 days (`OFFER_MAX_AGE_DAYS=30` in
  docker-compose.yml; the code default 0 disables the age rule).

Expired offers are skipped by batch scoring and hidden from the offer list unless asked for
(applied offers always stay visible). Nothing is deleted.
"""

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Offer, Source
from app.ingestion.normalize import COMPANY_CAREERS

SNAPSHOT_CONNECTORS = frozenset({COMPANY_CAREERS})


def expiry_cutoff(now: datetime | None = None) -> datetime | None:
    """Offers first posted before this are stale; None when the age rule is disabled (<= 0)."""
    days = get_settings().offer_max_age_days
    if days <= 0:
        return None
    return (now or datetime.now(UTC)) - timedelta(days=days)


def expired_clause(now: datetime | None = None) -> ColumnElement[bool]:
    """SQL predicate for "expired"; the query must join `Source` on `Offer.source_id`."""
    closed = Offer.closed_at.is_not(None)
    cutoff = expiry_cutoff(now)
    if cutoff is None:
        return closed
    stale = and_(
        # coalesce: a NULL connector would otherwise make NOT IN yield NULL, not TRUE.
        func.coalesce(Source.connector, "").not_in(SNAPSHOT_CONNECTORS),
        func.coalesce(Offer.posted_at, Offer.created_at) < cutoff,
    )
    return or_(closed, stale)


def offer_is_expired(offer: Offer, connector: str | None, now: datetime | None = None) -> bool:
    """Python twin of `expired_clause` for a single already-loaded row."""
    if offer.closed_at is not None:
        return True
    cutoff = expiry_cutoff(now)
    if cutoff is None or connector in SNAPSHOT_CONNECTORS:
        return False
    first_seen = offer.posted_at or offer.created_at
    return first_seen is not None and first_seen < cutoff


@dataclass
class SnapshotTracking:
    """What one snapshot run saw: the id prefixes of every company fetched successfully, and
    every external id those fetches returned. Companies that failed are absent from
    `fetched_prefixes`, so their offers are never closed by that run."""

    fetched_prefixes: set[str] = field(default_factory=set)
    seen_external_ids: set[str] = field(default_factory=set)


def _prefix(external_id: str) -> str | None:
    parts = external_id.split(":", 2)
    return f"{parts[0]}:{parts[1]}:" if len(parts) == 3 else None


async def sync_closed_offers(
    session: AsyncSession,
    source_id: int,
    tracking: SnapshotTracking,
    *,
    now: datetime | None = None,
) -> tuple[int, int]:
    """Close offers missing from a successful snapshot and reopen ones that came back.

    Returns `(closed, reopened)`.
    """
    if not tracking.fetched_prefixes:
        return 0, 0
    rows = (
        await session.execute(
            select(Offer.id, Offer.external_id, Offer.closed_at).where(
                Offer.source_id == source_id, Offer.external_id.is_not(None)
            )
        )
    ).all()

    to_close: list[int] = []
    to_reopen: list[int] = []
    for offer_id, external_id, closed_at in rows:
        if _prefix(external_id) not in tracking.fetched_prefixes:
            continue
        seen = external_id in tracking.seen_external_ids
        if seen and closed_at is not None:
            to_reopen.append(offer_id)
        elif not seen and closed_at is None:
            to_close.append(offer_id)

    await _set_closed_at(session, to_close, now or datetime.now(UTC))
    await _set_closed_at(session, to_reopen, None)
    return len(to_close), len(to_reopen)


async def _set_closed_at(
    session: AsyncSession, offer_ids: Collection[int], value: datetime | None
) -> None:
    if offer_ids:
        await session.execute(
            update(Offer).where(Offer.id.in_(list(offer_ids))).values(closed_at=value)
        )
