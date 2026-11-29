from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from app.db.models import MatchScore, ScoringFailure, Source
from app.db.models import Offer as OfferModel
from app.ingestion import expiry
from app.ingestion.expiry import SnapshotTracking, sync_closed_offers
from app.ingestion.persist import ingest_offer
from app.scoring.batch import select_scoring_candidates
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession


class _Settings:
    offer_max_age_days = 30


@pytest_asyncio.fixture
async def client() -> AsyncGenerator[httpx.AsyncClient, None]:
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _source(session: AsyncSession, connector: str) -> int:
    source = Source(name=f"test-source-{uuid4()}", connector=connector, config_json={})
    session.add(source)
    await session.flush()
    return source.id


async def _offer(session: AsyncSession, source_id: int, **overrides: object) -> int:
    fields: dict[str, object] = {
        "source_id": source_id,
        "title": f"Backend Engineer {uuid4()}",
        "company": f"Acme {uuid4()}",
        "canonical_url": f"https://example.com/jobs/{uuid4()}",
    }
    fields.update(overrides)
    result = await ingest_offer(session, fields, raw_payload={})
    assert result is not None
    return result[0].id


async def _closed_at(session: AsyncSession, offer_id: int) -> datetime | None:
    return await session.scalar(select(OfferModel.closed_at).where(OfferModel.id == offer_id))


async def _cleanup(session: AsyncSession, source_ids: list[int]) -> None:
    offer_ids = select(OfferModel.id).where(OfferModel.source_id.in_(source_ids))
    await session.execute(delete(MatchScore).where(MatchScore.offer_id.in_(offer_ids)))
    await session.execute(delete(ScoringFailure).where(ScoringFailure.offer_id.in_(offer_ids)))
    await session.execute(delete(OfferModel).where(OfferModel.source_id.in_(source_ids)))
    await session.execute(delete(Source).where(Source.id.in_(source_ids)))
    await session.commit()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_sync_closes_missing_reopens_returning_and_ignores_unfetched(
    db_session: AsyncSession,
) -> None:
    source_id = await _source(db_session, f"snapshot-{uuid4()}")
    still_open = await _offer(db_session, source_id, external_id="greenhouse:acme:1")
    vanished = await _offer(db_session, source_id, external_id="greenhouse:acme:2")
    returning = await _offer(db_session, source_id, external_id="greenhouse:acme:3")
    other_company = await _offer(db_session, source_id, external_id="lever:beta:9")
    await db_session.execute(
        update(OfferModel).where(OfferModel.id == returning).values(closed_at=datetime.now(UTC))
    )
    await db_session.commit()

    try:
        tracking = SnapshotTracking(
            fetched_prefixes={"greenhouse:acme:"},
            seen_external_ids={"greenhouse:acme:1", "greenhouse:acme:3"},
        )

        closed, reopened = await sync_closed_offers(db_session, source_id, tracking)
        await db_session.commit()

        assert (closed, reopened) == (1, 1)
        assert await _closed_at(db_session, still_open) is None
        assert await _closed_at(db_session, vanished) is not None
        assert await _closed_at(db_session, returning) is None
        # "lever:beta" failed (not in fetched_prefixes) in this run: left untouched.
        assert await _closed_at(db_session, other_company) is None
    finally:
        await _cleanup(db_session, [source_id])


@pytest.mark.integration
@pytest.mark.asyncio
async def test_list_hides_expired_unless_requested_but_keeps_applied(
    client: httpx.AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(expiry, "get_settings", lambda: _Settings())
    connector = f"expiry-list-{uuid4()}"
    source_id = await _source(db_session, connector)
    now = datetime.now(UTC)
    fresh = await _offer(db_session, source_id, posted_at=now - timedelta(days=2))
    stale = await _offer(db_session, source_id, posted_at=now - timedelta(days=60))
    stale_applied = await _offer(db_session, source_id, posted_at=now - timedelta(days=60))
    closed = await _offer(db_session, source_id, posted_at=now - timedelta(days=1))
    await db_session.execute(
        update(OfferModel).where(OfferModel.id == stale_applied).values(applied=True)
    )
    await db_session.execute(
        update(OfferModel).where(OfferModel.id == closed).values(closed_at=now)
    )
    await db_session.commit()

    try:
        default = await client.get("/offers", params={"source": connector})
        everything = await client.get("/offers", params={"source": connector, "show_expired": True})

        assert {item["id"] for item in default.json()["items"]} == {fresh, stale_applied}
        by_id = {item["id"]: item for item in everything.json()["items"]}
        assert set(by_id) == {fresh, stale, stale_applied, closed}
        assert by_id[fresh]["expired"] is False
        assert by_id[stale]["expired"] is True
        assert by_id[closed]["expired"] is True
        assert by_id[closed]["closed_at"] is not None
    finally:
        await _cleanup(db_session, [source_id])


@pytest.mark.integration
@pytest.mark.asyncio
async def test_scoring_skips_expired_offers(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(expiry, "get_settings", lambda: _Settings())
    connector = f"expiry-scoring-{uuid4()}"
    source_id = await _source(db_session, connector)
    now = datetime.now(UTC)
    fresh = await _offer(db_session, source_id, posted_at=now - timedelta(days=2))
    await _offer(db_session, source_id, posted_at=now - timedelta(days=60))
    closed = await _offer(db_session, source_id, posted_at=now - timedelta(days=1))
    await db_session.execute(
        update(OfferModel).where(OfferModel.id == closed).values(closed_at=now)
    )
    await db_session.commit()

    try:
        selection = await select_scoring_candidates(
            db_session, profile_id=-1, connectors={connector}, limit=10
        )

        assert [offer.id for offer, _connector in selection.selected] == [fresh]
        assert selection.total == 1
    finally:
        await _cleanup(db_session, [source_id])
