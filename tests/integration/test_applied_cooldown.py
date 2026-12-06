"""Applied cooldown: offers applied to recently (directly or via a repost) leave the main list,
and come back as fresh once `Settings.applied_cooldown_days` has passed."""

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from app.db.models import Offer as OfferModel
from app.db.models import Source
from app.ingestion.persist import ingest_offer
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession


@pytest_asyncio.fixture
async def client() -> AsyncGenerator[httpx.AsyncClient, None]:
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest_asyncio.fixture
async def connectors(db_session: AsyncSession) -> AsyncGenerator[list[tuple[str, int]], None]:
    """Two throwaway sources, so a repost can come from "another board"."""
    created: list[tuple[str, int]] = []
    for _ in range(2):
        connector = f"cooldown-{uuid4().hex[:16]}"
        source = Source(name=f"test-source-{uuid4()}", connector=connector, config_json={})
        db_session.add(source)
        await db_session.flush()
        created.append((connector, source.id))
    await db_session.commit()
    yield created
    source_ids = [source_id for _, source_id in created]
    await db_session.execute(delete(OfferModel).where(OfferModel.source_id.in_(source_ids)))
    await db_session.execute(delete(Source).where(Source.id.in_(source_ids)))
    await db_session.commit()


async def _create_offer(session: AsyncSession, source_id: int, **overrides: Any) -> int:
    fields: dict[str, Any] = {
        "source_id": source_id,
        "title": f"Backend Engineer {uuid4()}",
        "company": "Acme",
        "canonical_url": f"https://example.com/jobs/{uuid4()}",
    }
    fields.update(overrides)
    result = await ingest_offer(session, fields, raw_payload={})
    assert result is not None
    await session.commit()
    return result[0].id


async def _ids(client: httpx.AsyncClient, connector: str, **params: str) -> set[int]:
    response = await client.get("/offers", params={"source": connector, **params})
    assert response.status_code == 200
    return {item["id"] for item in response.json()["items"]}


async def _set_applied_at(session: AsyncSession, offer_id: int, applied_at: datetime) -> None:
    await session.execute(
        update(OfferModel)
        .where(OfferModel.id == offer_id)
        .values(applied=True, applied_at=applied_at)
    )
    await session.commit()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_patch_applied_records_when_and_unmarking_clears_it(
    client: httpx.AsyncClient, db_session: AsyncSession, connectors: list[tuple[str, int]]
) -> None:
    offer_id = await _create_offer(db_session, connectors[0][1])

    before = datetime.now(UTC)
    marked = (await client.patch(f"/offers/{offer_id}", json={"applied": True})).json()
    assert marked["applied"] is True
    applied_at = datetime.fromisoformat(marked["applied_at"])
    assert applied_at >= before - timedelta(seconds=1)
    assert marked["recently_applied_at"] == marked["applied_at"]
    assert marked["applied_via_repost"] is False

    again = (await client.patch(f"/offers/{offer_id}", json={"applied": True})).json()
    assert again["applied_at"] == marked["applied_at"], "repeat mark within cooldown is a no-op"

    unmarked = (await client.patch(f"/offers/{offer_id}", json={"applied": False})).json()
    assert unmarked["applied"] is False
    assert unmarked["applied_at"] is None
    assert unmarked["recently_applied_at"] is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_marking_again_after_cooldown_starts_a_new_one(
    client: httpx.AsyncClient, db_session: AsyncSession, connectors: list[tuple[str, int]]
) -> None:
    offer_id = await _create_offer(db_session, connectors[0][1])
    old = datetime.now(UTC) - timedelta(days=45)
    await _set_applied_at(db_session, offer_id, old)

    body = (await client.patch(f"/offers/{offer_id}", json={"applied": True})).json()
    assert datetime.fromisoformat(body["applied_at"]) > old + timedelta(days=44)
    assert body["recently_applied_at"] is not None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fresh_view_hides_recently_applied_and_brings_it_back_after_cooldown(
    client: httpx.AsyncClient, db_session: AsyncSession, connectors: list[tuple[str, int]]
) -> None:
    connector, source_id = connectors[0]
    untouched = await _create_offer(db_session, source_id)
    recent = await _create_offer(db_session, source_id)
    past_cooldown = await _create_offer(db_session, source_id)
    await _set_applied_at(db_session, recent, datetime.now(UTC) - timedelta(days=3))
    await _set_applied_at(db_session, past_cooldown, datetime.now(UTC) - timedelta(days=31))

    assert await _ids(client, connector, applied_status="fresh") == {untouched, past_cooldown}
    assert await _ids(client, connector, applied_status="applied") == {recent, past_cooldown}
    assert await _ids(client, connector) == {untouched, recent, past_cooldown}

    items = (await client.get("/offers", params={"source": connector})).json()["items"]
    by_id = {item["id"]: item for item in items}
    assert by_id[recent]["recently_applied_at"] is not None
    assert by_id[past_cooldown]["recently_applied_at"] is None
    assert by_id[past_cooldown]["applied_at"] is not None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_application_carries_over_to_a_repost_on_another_board(
    client: httpx.AsyncClient, db_session: AsyncSession, connectors: list[tuple[str, int]]
) -> None:
    (board_a, source_a), (board_b, source_b) = connectors
    title = f"Python Developer {uuid4()}"
    original = await _create_offer(db_session, source_a, title=title, company="Acme")
    repost = await _create_offer(
        db_session,
        source_b,
        title=f"{title} (k/m)",
        company="ACME Sp. z o.o.",
        salary_min=20000,
    )
    other_job = await _create_offer(db_session, source_b, company="Acme")
    assert repost != original

    await client.patch(f"/offers/{original}", json={"applied": True})

    assert await _ids(client, board_b, applied_status="fresh") == {other_job}
    assert await _ids(client, board_b, applied_status="applied") == {repost}

    repost_body = (await client.get(f"/offers/{repost}")).json()
    assert repost_body["applied"] is False
    assert repost_body["recently_applied_at"] is not None
    assert repost_body["applied_via_repost"] is True

    listed = (await client.get("/offers", params={"source": board_a})).json()["items"]
    assert listed[0]["applied_via_repost"] is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_repost_of_old_application_shows_as_fresh(
    client: httpx.AsyncClient, db_session: AsyncSession, connectors: list[tuple[str, int]]
) -> None:
    (_, source_a), (board_b, source_b) = connectors
    title = f"Data Engineer {uuid4()}"
    original = await _create_offer(db_session, source_a, title=title)
    await _set_applied_at(db_session, original, datetime.now(UTC) - timedelta(days=40))
    repost = await _create_offer(db_session, source_b, title=title, salary_min=1)

    assert await _ids(client, board_b, applied_status="fresh") == {repost}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_ingestion_sets_repost_key(
    db_session: AsyncSession, connectors: list[tuple[str, int]]
) -> None:
    offer_id = await _create_offer(db_session, connectors[0][1])
    key = await db_session.scalar(select(OfferModel.repost_key).where(OfferModel.id == offer_id))
    assert key is not None and len(key) == 64
