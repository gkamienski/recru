from apscheduler.triggers.interval import IntervalTrigger
from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from app.api.deps import SessionDep
from app.db.models import Source
from app.ingestion.lifecycle import ConnectorDisabledError
from app.ingestion.registry import SchedulerLookupError
from app.scheduler.background_jobs import (
    UnknownJobError,
    list_jobs,
    run_job_now,
    set_job_enabled,
)
from app.scheduler.lifecycle import apply_auto_run_toggle, build_job_id
from app.scheduler.runs import build_source_status, get_latest_run_by_source
from app.scheduler.service import (
    FetchScopeNotSupportedError,
    run_source,
    set_all_source_auto_fetch,
    set_all_source_enabled,
    set_all_source_fetch_ranges,
    set_all_source_intervals,
    set_source_auto_fetch,
    set_source_enabled,
    set_source_fetch_range,
    set_source_fetch_scope,
    set_source_interval,
)
from app.schemas.scheduler import (
    AutoFetchUpdateRequest,
    BackgroundJobEnabledRequest,
    BackgroundJobsResponse,
    ConnectorEnabledUpdateRequest,
    FetchRangeUpdateRequest,
    FetchScopeUpdateRequest,
    IntervalUpdateRequest,
    ManualRunResponse,
    SchedulerStatusResponse,
    SourceStatus,
)

router = APIRouter()


@router.get("/scheduler/jobs")
async def background_jobs(request: Request, session: SessionDep) -> BackgroundJobsResponse:
    return BackgroundJobsResponse(jobs=await list_jobs(request.app.state.scheduler, session))


@router.put("/scheduler/jobs/{job_id}/enabled")
async def update_background_job_enabled(
    job_id: str, payload: BackgroundJobEnabledRequest, request: Request, session: SessionDep
) -> BackgroundJobsResponse:
    scheduler = request.app.state.scheduler
    try:
        await set_job_enabled(scheduler, session, job_id, payload.enabled)
    except UnknownJobError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BackgroundJobsResponse(jobs=await list_jobs(scheduler, session))


@router.post("/scheduler/jobs/{job_id}/run")
async def run_background_job(
    job_id: str, request: Request, session: SessionDep
) -> BackgroundJobsResponse:
    scheduler = request.app.state.scheduler
    try:
        run_job_now(scheduler, job_id)
    except UnknownJobError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BackgroundJobsResponse(jobs=await list_jobs(scheduler, session))


@router.post("/scheduler/run/{source}")
async def trigger_run(source: str) -> ManualRunResponse:
    try:
        record = await run_source(source, trigger_type="manual")
    except ConnectorDisabledError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SchedulerLookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ManualRunResponse.model_validate(record)


@router.get("/scheduler/status")
async def scheduler_status(session: SessionDep) -> SchedulerStatusResponse:
    sources = (await session.scalars(select(Source).where(Source.connector.is_not(None)))).all()

    entries: list[SourceStatus] = []
    for source in sources:
        last_run = await get_latest_run_by_source(session, source.id)
        entries.append(build_source_status(source, last_run))

    return SchedulerStatusResponse(sources=entries)


@router.put("/scheduler/sources/interval")
async def update_all_source_intervals(
    payload: IntervalUpdateRequest, request: Request, session: SessionDep
) -> SchedulerStatusResponse:
    sources = await set_all_source_intervals(session, payload.seconds)
    await session.commit()

    scheduler = request.app.state.scheduler
    entries: list[SourceStatus] = []
    for source in sources:
        assert source.connector is not None
        scheduler.reschedule_job(
            build_job_id(source.connector), trigger=IntervalTrigger(seconds=payload.seconds)
        )
        last_run = await get_latest_run_by_source(session, source.id)
        entries.append(build_source_status(source, last_run))
    return SchedulerStatusResponse(sources=entries)


@router.put("/scheduler/sources/{source}/interval")
async def update_source_interval(
    source: str, payload: IntervalUpdateRequest, request: Request, session: SessionDep
) -> SourceStatus:
    try:
        source_row = await set_source_interval(session, source, payload.seconds)
    except SchedulerLookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await session.commit()

    scheduler = request.app.state.scheduler
    scheduler.reschedule_job(build_job_id(source), trigger=IntervalTrigger(seconds=payload.seconds))

    last_run = await get_latest_run_by_source(session, source_row.id)
    return build_source_status(source_row, last_run)


@router.put("/scheduler/sources/fetch-range")
async def update_all_source_fetch_ranges(
    payload: FetchRangeUpdateRequest, session: SessionDep
) -> SchedulerStatusResponse:
    fetch_range = payload.model_dump(mode="json")
    sources = await set_all_source_fetch_ranges(session, fetch_range)
    await session.commit()

    entries: list[SourceStatus] = []
    for source in sources:
        last_run = await get_latest_run_by_source(session, source.id)
        entries.append(build_source_status(source, last_run))
    return SchedulerStatusResponse(sources=entries)


@router.put("/scheduler/sources/{source}/fetch-range")
async def update_source_fetch_range(
    source: str, payload: FetchRangeUpdateRequest, session: SessionDep
) -> SourceStatus:
    fetch_range = payload.model_dump(mode="json")
    try:
        source_row = await set_source_fetch_range(session, source, fetch_range)
    except SchedulerLookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await session.commit()

    last_run = await get_latest_run_by_source(session, source_row.id)
    return build_source_status(source_row, last_run)


@router.put("/scheduler/sources/{source}/fetch-scope")
async def update_source_fetch_scope(
    source: str, payload: FetchScopeUpdateRequest, session: SessionDep
) -> SourceStatus:
    fetch_scope = payload.model_dump(mode="json")
    try:
        source_row = await set_source_fetch_scope(session, source, fetch_scope)
    except FetchScopeNotSupportedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SchedulerLookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await session.commit()

    last_run = await get_latest_run_by_source(session, source_row.id)
    return build_source_status(source_row, last_run)


@router.put("/scheduler/sources/auto-fetch")
async def update_all_source_auto_fetch(
    payload: AutoFetchUpdateRequest, request: Request, session: SessionDep
) -> SchedulerStatusResponse:
    sources = await set_all_source_auto_fetch(session, payload.enabled)
    await session.commit()

    scheduler = request.app.state.scheduler
    entries = [await apply_auto_run_toggle(scheduler, session, source) for source in sources]
    return SchedulerStatusResponse(sources=entries)


@router.put("/scheduler/sources/{source}/auto-fetch")
async def update_source_auto_fetch(
    source: str, payload: AutoFetchUpdateRequest, request: Request, session: SessionDep
) -> SourceStatus:
    try:
        source_row = await set_source_auto_fetch(session, source, payload.enabled)
    except SchedulerLookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await session.commit()

    scheduler = request.app.state.scheduler
    return await apply_auto_run_toggle(scheduler, session, source_row)


@router.put("/scheduler/sources/enabled")
async def update_all_source_enabled(
    payload: ConnectorEnabledUpdateRequest, request: Request, session: SessionDep
) -> SchedulerStatusResponse:
    sources = await set_all_source_enabled(session, payload.enabled)
    await session.commit()

    scheduler = request.app.state.scheduler
    entries = [await apply_auto_run_toggle(scheduler, session, source) for source in sources]
    return SchedulerStatusResponse(sources=entries)


@router.put("/scheduler/sources/{source}/enabled")
async def update_source_enabled(
    source: str, payload: ConnectorEnabledUpdateRequest, request: Request, session: SessionDep
) -> SourceStatus:
    try:
        source_row = await set_source_enabled(session, source, payload.enabled)
    except SchedulerLookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await session.commit()

    scheduler = request.app.state.scheduler
    return await apply_auto_run_toggle(scheduler, session, source_row)
