"""Fill the net/gross salary estimates (`app/ingestion/salary_pl.py`) for offers stored before
those columns existed. Runs on API start; cheap and idempotent, since it only touches PLN
offers with an amount and a contract type whose estimates are still empty."""

import logging

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Offer
from app.ingestion.salary_pl import estimate

logger = logging.getLogger(__name__)


async def backfill_salary_estimates(session: AsyncSession) -> int:
    rows = (
        await session.execute(
            select(
                Offer.id,
                Offer.salary_min,
                Offer.salary_max,
                Offer.salary_currency,
                Offer.contract_type,
                Offer.raw_payload,
            ).where(
                Offer.salary_currency == "PLN",
                Offer.contract_type.is_not(None),
                (Offer.salary_min.is_not(None)) | (Offer.salary_max.is_not(None)),
                Offer.salary_net_min.is_(None),
                Offer.salary_net_max.is_(None),
            )
        )
    ).all()

    updated = 0
    for offer_id, salary_min, salary_max, currency, contract_type, raw_payload in rows:
        result = estimate(
            salary_min=salary_min,
            salary_max=salary_max,
            currency=currency,
            contract_type=contract_type,
            raw_payload=raw_payload,
        )
        if result.net_min is None and result.net_max is None:
            continue
        await session.execute(
            update(Offer)
            .where(Offer.id == offer_id)
            .values(
                salary_net_min=result.net_min,
                salary_net_max=result.net_max,
                salary_gross_min=result.gross_min,
                salary_gross_max=result.gross_max,
            )
        )
        updated += 1
    if updated:
        logger.info("backfilled net/gross salary estimates for %d offer(s)", updated)
    return updated
