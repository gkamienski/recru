from collections.abc import AsyncGenerator
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from app.db.models import Offer as OfferModel
from app.db.models import Source
from app.db.salary_backfill import backfill_salary_estimates
from app.ingestion.persist import ingest_offer
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession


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


async def _cleanup(session: AsyncSession, source_id: int) -> None:
    await session.execute(delete(OfferModel).where(OfferModel.source_id == source_id))
    await session.execute(delete(Source).where(Source.id == source_id))
    await session.commit()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_ingest_stores_net_and_gross_estimates(db_session: AsyncSession) -> None:
    source_id = await _source(db_session, f"salary-{uuid4()}")
    offer_id = await _offer(
        db_session,
        source_id,
        salary_min=15_000,
        salary_max=20_000,
        salary_currency="PLN",
        contract_type="umowa o pracę",
    )
    await db_session.commit()

    try:
        row = await db_session.get(OfferModel, offer_id)
        assert row is not None
        assert (row.salary_gross_min, row.salary_gross_max) == (15_000, 20_000)
        assert (row.salary_net_min, row.salary_net_max) == (10_017, 12_562)
    finally:
        await _cleanup(db_session, source_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_backfill_fills_rows_stored_without_estimates(db_session: AsyncSession) -> None:
    source_id = await _source(db_session, f"salary-backfill-{uuid4()}")
    offer_id = await _offer(
        db_session,
        source_id,
        salary_min=20_000,
        salary_max=20_000,
        salary_currency="PLN",
        contract_type="b2b",
    )
    await db_session.execute(
        update(OfferModel)
        .where(OfferModel.id == offer_id)
        .values(
            salary_net_min=None, salary_net_max=None, salary_gross_min=None, salary_gross_max=None
        )
    )
    await db_session.commit()

    try:
        assert await backfill_salary_estimates(db_session) >= 1
        await db_session.commit()

        net_min = await db_session.scalar(
            select(OfferModel.salary_net_min).where(OfferModel.id == offer_id)
        )
        assert net_min == 15_107
    finally:
        await _cleanup(db_session, source_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_min_net_salary_filter_compares_take_home_across_contract_types(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    connector = f"salary-filter-{uuid4()}"
    source_id = await _source(db_session, connector)
    # Same headline 20 000 PLN: B2B nets ~15 100, UoP gross nets ~12 600.
    b2b = await _offer(
        db_session, source_id, salary_min=20_000, salary_currency="PLN", contract_type="b2b"
    )
    await _offer(
        db_session, source_id, salary_min=20_000, salary_currency="PLN", contract_type="permanent"
    )
    await db_session.commit()

    try:
        response = await client.get(
            "/offers", params={"source": connector, "min_net_salary": 14_000}
        )

        assert [item["id"] for item in response.json()["items"]] == [b2b]
        assert response.json()["items"][0]["salary_net_min"] == 15_107
    finally:
        await _cleanup(db_session, source_id)
