from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import ColumnElement, Select, and_, case, delete, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.api.deps import SessionDep
from app.db.models import Application, CVVersion, ScoringFailure, Source
from app.db.models import MatchScore as MatchScoreModel
from app.db.models import Offer as OfferModel
from app.db.profile_repo import get_active_profile
from app.ingestion.expiry import expired_clause, offer_is_expired
from app.ingestion.repost import applied_cooldown_cutoff
from app.schemas.match_score import MatchScoreResponse
from app.schemas.offer import (
    DeleteOffersResponse,
    OfferCleanupPreviewResponse,
    OfferDetail,
    OfferEdit,
    OfferListResponse,
    OfferSummary,
)

router = APIRouter()

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200

# Sentinel profile id: no offer can have a MatchScore against it, so scoping the
# "latest score per offer" subquery to this id when there's no active profile
# yields an always-empty join without branching the query shape.
_NO_ACTIVE_PROFILE_ID = -1


def _own_application_is_recent(offer: OfferModel, cutoff: datetime | None) -> bool:
    return (
        offer.applied
        and offer.applied_at is not None
        and (cutoff is None or offer.applied_at >= cutoff)
    )


def _offer_summary(
    offer: OfferModel,
    source: str,
    score_percent: int | None = None,
    dimensions: dict[str, Any] | None = None,
    recently_applied_at: datetime | None = None,
) -> OfferSummary:
    # `source` is the connector key (falling back to the Source name), which is what
    # `offer_is_expired` needs to tell snapshot sources from job boards.
    return OfferSummary(
        id=offer.id,
        source=source,
        external_id=offer.external_id,
        canonical_url=offer.canonical_url,
        title=offer.title,
        company=offer.company,
        location=offer.location,
        remote=offer.remote,
        seniority=offer.seniority,
        salary_min=offer.salary_min,
        salary_max=offer.salary_max,
        salary_currency=offer.salary_currency,
        contract_type=offer.contract_type,
        salary_net_min=offer.salary_net_min,
        salary_net_max=offer.salary_net_max,
        salary_gross_min=offer.salary_gross_min,
        salary_gross_max=offer.salary_gross_max,
        posted_at=offer.posted_at,
        industry_tags=offer.industry_tags or [],
        created_at=offer.created_at,
        applied=offer.applied,
        applied_at=offer.applied_at,
        recently_applied_at=recently_applied_at,
        applied_via_repost=(
            recently_applied_at is not None
            and not _own_application_is_recent(offer, applied_cooldown_cutoff())
        ),
        hide=offer.hide,
        notes=offer.notes,
        link_opened_at=offer.link_opened_at,
        closed_at=offer.closed_at,
        expired=offer_is_expired(offer, source),
        score_percent=score_percent,
        red_flags_percent=_red_flags_percent(dimensions),
    )


def _red_flags_percent(dimensions: dict[str, Any] | None) -> int | None:
    """The score's red_flags dimension (stored as 0.0-1.0) as a whole percent, or None."""
    value = (dimensions or {}).get("red_flags")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return max(0, min(100, round(value * 100)))


def _offer_detail(
    offer: OfferModel,
    source: str,
    score_percent: int | None = None,
    recently_applied_at: datetime | None = None,
) -> OfferDetail:
    return OfferDetail(
        **_offer_summary(
            offer, source, score_percent, recently_applied_at=recently_applied_at
        ).model_dump(),
        description=offer.description,
        raw_payload=offer.raw_payload,
        updated_at=offer.updated_at,
    )


async def _partition_offers_for_cleanup(
    session: AsyncSession, older_than: datetime
) -> tuple[list[int], int]:
    """Split offers older than `older_than` into deletable ids and a pipeline-protected count.

    Pipeline protection is permanent and global: an offer with an Application row
    under any Profile, in any status, is never deletable -- see CONTEXT.md's "Offer Cleanup".
    """
    candidates_stmt = select(OfferModel.id).where(
        OfferModel.posted_at.isnot(None), OfferModel.posted_at < older_than
    )
    candidate_ids = [row[0] for row in (await session.execute(candidates_stmt)).all()]
    if not candidate_ids:
        return [], 0
    pipeline_stmt = (
        select(Application.offer_id).where(Application.offer_id.in_(candidate_ids)).distinct()
    )
    pipeline_ids = {row[0] for row in (await session.execute(pipeline_stmt)).all()}
    deletable_ids = [oid for oid in candidate_ids if oid not in pipeline_ids]
    return deletable_ids, len(pipeline_ids)


def _match_score_response(row: MatchScoreModel) -> MatchScoreResponse:
    return MatchScoreResponse(
        id=row.id,
        offer_id=row.offer_id,
        profile_id=row.profile_id,
        engine=row.engine,
        score_percent=row.score_percent,
        dimensions=row.dimensions,
        rationale=row.rationale,
        created_at=row.created_at,
    )


AppliedStatus = Literal["fresh", "applied"]


def _recently_applied_at_column(cutoff: datetime | None) -> ColumnElement[Any]:
    """Latest application within the cooldown to the listed offer or to any repost of it.

    The correlated subquery looks up every offer sharing the listed offer's `repost_key` (the
    offer itself included, via the `ix_offers_repost_key` index) that was marked applied within
    the cooldown; the offer's own `applied_at` is folded in separately so an offer without a
    key is still covered by its own application. Postgres's GREATEST ignores NULLs, so the
    result is NULL only when neither applies.
    """
    other = aliased(OfferModel)
    repost_applied_at = (
        select(func.max(other.applied_at))
        .where(
            other.repost_key == OfferModel.repost_key,
            other.applied.is_(True),
            other.applied_at.is_not(None),
            other.applied_at >= cutoff if cutoff is not None else true(),
        )
        .correlate(OfferModel)
        .scalar_subquery()
    )
    own_recent = and_(
        OfferModel.applied.is_(True),
        OfferModel.applied_at.is_not(None),
        OfferModel.applied_at >= cutoff if cutoff is not None else true(),
    )
    return func.greatest(repost_applied_at, case((own_recent, OfferModel.applied_at)))


async def _recently_applied_at(session: AsyncSession, offer: OfferModel) -> datetime | None:
    """Single-offer twin of `_recently_applied_at_column`."""
    cutoff = applied_cooldown_cutoff()
    latest = offer.applied_at if _own_application_is_recent(offer, cutoff) else None
    if offer.repost_key is not None:
        stmt = select(func.max(OfferModel.applied_at)).where(
            OfferModel.repost_key == offer.repost_key,
            OfferModel.applied.is_(True),
            OfferModel.applied_at.is_not(None),
        )
        if cutoff is not None:
            stmt = stmt.where(OfferModel.applied_at >= cutoff)
        repost_latest: datetime | None = await session.scalar(stmt)
        if repost_latest is not None and (latest is None or repost_latest > latest):
            latest = repost_latest
    return latest


def _apply_visibility_filters(
    stmt: Select[Any],
    *,
    applied: bool | None,
    applied_status: AppliedStatus | None,
    recently_applied_at: ColumnElement[Any],
    show_hidden: bool,
    show_expired: bool,
) -> Select[Any]:
    if applied is not None:
        stmt = stmt.where(OfferModel.applied == applied)
    if applied_status == "fresh":
        stmt = stmt.where(recently_applied_at.is_(None))
    elif applied_status == "applied":
        stmt = stmt.where(or_(OfferModel.applied.is_(True), recently_applied_at.is_not(None)))
    if not show_hidden:
        stmt = stmt.where(OfferModel.hide.is_(False))
    if not show_expired:
        if applied_status == "fresh":
            # An offer whose cooldown has run out comes back as a fresh one, so it has to be
            # open like any other fresh offer to be worth showing again.
            stmt = stmt.where(~expired_clause())
        else:
            # Applied offers stay visible even once expired, so they are never lost track of.
            stmt = stmt.where(or_(~expired_clause(), OfferModel.applied.is_(True)))
    return stmt


@router.get("/offers")
async def list_offers(
    session: SessionDep,
    source: str | None = Query(
        default=None,
        description="Connector identity to filter by, e.g. justjoinit, solid_jobs, nofluffjobs",
    ),
    remote: bool | None = Query(default=None),
    seniority: str | None = Query(
        default=None,
        description=(
            "Canonical seniority level to filter by (junior/mid/senior/lead/expert); "
            "matches if the offer's seniority contains this value"
        ),
    ),
    min_salary: int | None = Query(
        default=None,
        ge=0,
        description="Minimum salary (PLN, monthly gross) an offer's range must meet or exceed",
    ),
    min_net_salary: int | None = Query(
        default=None,
        ge=0,
        description=(
            "Minimum estimated monthly take-home pay (PLN) an offer's net range must reach; "
            "offers without a net estimate are excluded whenever this is set"
        ),
    ),
    min_score: int | None = Query(
        default=None,
        ge=0,
        le=100,
        description=(
            "Minimum acceptable match score percentage for the active profile; keeps offers "
            "scored at least this well (unscored offers are excluded whenever this is set)"
        ),
    ),
    applied: bool | None = Query(default=None),
    applied_status: Literal["fresh", "applied"] | None = Query(
        default=None,
        description=(
            "fresh: leave out offers applied to within the applied cooldown "
            "(Settings.applied_cooldown_days), directly or through a repost of the same job "
            "(same normalised title + company); once the cooldown runs out they come back. "
            "applied: only offers marked applied or covered by such a recent application, "
            "expired ones included. Unset: no filtering on applications."
        ),
    ),
    show_hidden: bool = Query(default=False),
    show_expired: bool = Query(
        default=False,
        description=(
            "Include expired offers (closed on their careers board, or job-board offers older "
            "than the configured max age); applied offers are always included"
        ),
    ),
    order_by: Literal["posted_at", "score_percent"] = Query(
        default="posted_at",
        description="Field to sort the full result set by before paginating",
    ),
    order: Literal["asc", "desc"] = Query(default="desc"),
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(default=0, ge=0),
) -> OfferListResponse:
    active_profile = await get_active_profile(session)
    active_profile_id = active_profile.id if active_profile is not None else _NO_ACTIVE_PROFILE_ID

    ranked_scores = (
        select(
            MatchScoreModel.offer_id,
            MatchScoreModel.score_percent,
            MatchScoreModel.dimensions,
            func.row_number()
            .over(
                partition_by=MatchScoreModel.offer_id,
                order_by=MatchScoreModel.created_at.desc(),
            )
            .label("rn"),
        )
        .where(MatchScoreModel.profile_id == active_profile_id)
        .subquery()
    )
    latest_score = (
        select(ranked_scores.c.offer_id, ranked_scores.c.score_percent, ranked_scores.c.dimensions)
        .where(ranked_scores.c.rn == 1)
        .subquery()
    )

    recently_applied_at = _recently_applied_at_column(applied_cooldown_cutoff()).label(
        "recently_applied_at"
    )

    stmt = (
        select(
            OfferModel,
            Source.connector,
            Source.name,
            latest_score.c.score_percent,
            latest_score.c.dimensions,
            recently_applied_at,
        )
        .join(Source, OfferModel.source_id == Source.id)
        .outerjoin(latest_score, latest_score.c.offer_id == OfferModel.id)
    )

    if source is not None:
        stmt = stmt.where(Source.connector == source)
    if remote is not None:
        stmt = stmt.where(OfferModel.remote == remote)
    if seniority is not None:
        stmt = stmt.where(OfferModel.seniority.ilike(f"%{seniority}%"))
    if min_salary is not None:
        stmt = stmt.where(
            or_(
                OfferModel.salary_max >= min_salary,
                and_(OfferModel.salary_max.is_(None), OfferModel.salary_min >= min_salary),
            )
        )
    if min_net_salary is not None:
        stmt = stmt.where(
            or_(
                OfferModel.salary_net_max >= min_net_salary,
                and_(
                    OfferModel.salary_net_max.is_(None),
                    OfferModel.salary_net_min >= min_net_salary,
                ),
            )
        )
    if min_score is not None:
        stmt = stmt.where(latest_score.c.score_percent >= min_score)
    stmt = _apply_visibility_filters(
        stmt,
        applied=applied,
        applied_status=applied_status,
        recently_applied_at=_recently_applied_at_column(applied_cooldown_cutoff()),
        show_hidden=show_hidden,
        show_expired=show_expired,
    )

    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()

    order_clauses: tuple[ColumnElement[Any], ...]
    if order_by == "score_percent":
        # Unscored offers (score_percent is null) always sort last, regardless of
        # asc/desc direction, matching the client's prior local-sort behaviour.
        score_order = (
            latest_score.c.score_percent.asc()
            if order == "asc"
            else latest_score.c.score_percent.desc()
        )
        order_clauses = (
            score_order.nulls_last(),
            OfferModel.posted_at.desc().nulls_last(),
            OfferModel.created_at.desc(),
            OfferModel.id.desc(),
        )
    else:
        posted_order = OfferModel.posted_at.asc() if order == "asc" else OfferModel.posted_at.desc()
        order_clauses = (
            posted_order.nulls_last(),
            OfferModel.created_at.desc(),
            OfferModel.id.desc(),
        )

    page_stmt = stmt.order_by(*order_clauses).limit(limit).offset(offset)

    rows = (await session.execute(page_stmt)).all()
    items = [
        _offer_summary(offer, connector or name, offer_score_percent, dimensions, recent_at)
        for offer, connector, name, offer_score_percent, dimensions, recent_at in rows
    ]
    return OfferListResponse(items=items, total=total)


@router.get("/offers/cleanup-preview")
async def preview_offer_cleanup(
    session: SessionDep,
    older_than: datetime = Query(  # noqa: B008
        ..., description="ISO date/datetime cutoff; offers with posted_at before this are counted"
    ),
) -> OfferCleanupPreviewResponse:
    deletable_ids, skipped = await _partition_offers_for_cleanup(session, older_than)
    return OfferCleanupPreviewResponse(would_delete=len(deletable_ids), would_skip=skipped)


@router.delete("/offers")
async def delete_offers(
    session: SessionDep,
    older_than: datetime = Query(  # noqa: B008
        ...,
        description=(
            "ISO date/datetime cutoff; offers with posted_at before this and not "
            "in the pipeline are deleted"
        ),
    ),
) -> DeleteOffersResponse:
    deletable_ids, skipped = await _partition_offers_for_cleanup(session, older_than)
    if deletable_ids:
        await session.execute(
            delete(MatchScoreModel).where(MatchScoreModel.offer_id.in_(deletable_ids))
        )
        await session.execute(
            delete(ScoringFailure).where(ScoringFailure.offer_id.in_(deletable_ids))
        )
        await session.execute(delete(CVVersion).where(CVVersion.offer_id.in_(deletable_ids)))
        await session.execute(delete(OfferModel).where(OfferModel.id.in_(deletable_ids)))
    await session.commit()
    return DeleteOffersResponse(deleted=len(deletable_ids), skipped=skipped)


@router.get("/offers/{offer_id}")
async def get_offer(offer_id: int, session: SessionDep) -> OfferDetail:
    stmt = (
        select(OfferModel, Source.connector, Source.name)
        .join(Source, OfferModel.source_id == Source.id)
        .where(OfferModel.id == offer_id)
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"offer {offer_id} not found")

    offer, connector, name = row
    return _offer_detail(
        offer, connector or name, recently_applied_at=await _recently_applied_at(session, offer)
    )


@router.patch("/offers/{offer_id}")
async def patch_offer(offer_id: int, payload: OfferEdit, session: SessionDep) -> OfferSummary:
    offer = await session.get(OfferModel, offer_id)
    if offer is None:
        raise HTTPException(status_code=404, detail=f"offer {offer_id} not found")

    update_fields = payload.model_dump(exclude_unset=True)
    link_opened = update_fields.pop("link_opened", None)
    applied = update_fields.pop("applied", None)
    for field, value in update_fields.items():
        setattr(offer, field, value)
    if link_opened and offer.link_opened_at is None:
        offer.link_opened_at = datetime.now(UTC)
    if applied is True:
        # Marking applied stamps the time, unless the offer is already applied within the
        # cooldown (a repeat call is a no-op); once the cooldown has run out, marking it again
        # records a new application and starts a new cooldown.
        if not _own_application_is_recent(offer, applied_cooldown_cutoff()):
            offer.applied_at = datetime.now(UTC)
        offer.applied = True
    elif applied is False:
        offer.applied = False
        offer.applied_at = None
    await session.commit()
    await session.refresh(offer)

    source = await session.get(Source, offer.source_id)
    assert source is not None

    active_profile = await get_active_profile(session)
    score_percent = None
    if active_profile is not None:
        score_percent = await session.scalar(
            select(MatchScoreModel.score_percent)
            .where(
                MatchScoreModel.offer_id == offer.id,
                MatchScoreModel.profile_id == active_profile.id,
            )
            .order_by(MatchScoreModel.created_at.desc())
            .limit(1)
        )

    return _offer_summary(
        offer,
        source.connector or source.name,
        score_percent,
        recently_applied_at=await _recently_applied_at(session, offer),
    )


@router.get("/offers/{offer_id}/score")
async def get_offer_score(offer_id: int, session: SessionDep) -> MatchScoreResponse | None:
    offer = await session.get(OfferModel, offer_id)
    if offer is None:
        raise HTTPException(status_code=404, detail=f"offer {offer_id} not found")

    active_profile = await get_active_profile(session)
    if active_profile is None:
        return None

    stmt = (
        select(MatchScoreModel)
        .where(
            MatchScoreModel.offer_id == offer_id,
            MatchScoreModel.profile_id == active_profile.id,
        )
        .order_by(MatchScoreModel.created_at.desc())
        .limit(1)
    )
    row = await session.scalar(stmt)
    if row is None:
        return None
    return _match_score_response(row)
