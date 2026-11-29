import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.routes.connectors import router as connectors_router
from app.api.routes.failures import router as failures_router
from app.api.routes.health import router as health_router
from app.api.routes.ingestion import router as ingestion_router
from app.api.routes.offers import router as offers_router
from app.api.routes.profile import router as profile_router
from app.api.routes.scheduler import router as scheduler_router
from app.api.routes.scoring import router as scoring_router
from app.config import get_settings
from app.db.default_profile import apply_default_profile
from app.db.salary_backfill import backfill_salary_estimates
from app.db.session import get_engine, get_sessionmaker
from app.scheduler.background_jobs import apply_saved_switches
from app.scheduler.lifecycle import (
    register_company_discovery_job,
    register_detail_retry_job,
    register_jobs,
    register_proxy_pool_topup_job,
    register_scoring_job,
)
from app.scheduler.runs import reconcile_stale_running_runs
from app.scheduler.service import ensure_sources_exist

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    engine = get_engine()
    sessionmaker = get_sessionmaker(engine)

    async with sessionmaker() as session:
        await ensure_sources_exist(session)
        stale_run_count = await reconcile_stale_running_runs(session)
        await apply_default_profile(session, settings.default_profile_path)
        await backfill_salary_estimates(session)
        await session.commit()
    if stale_run_count:
        logger.warning(
            "reconciled %d scheduler run(s) orphaned at status='running' by a prior process exit",
            stale_run_count,
        )

    scheduler = AsyncIOScheduler(timezone="UTC")
    job_count = await register_jobs(scheduler, sessionmaker)
    register_scoring_job(scheduler, interval_seconds=settings.scoring_job_interval_seconds)
    register_detail_retry_job(
        scheduler, interval_seconds=settings.detail_retry_job_interval_seconds
    )
    register_proxy_pool_topup_job(
        scheduler, interval_seconds=settings.proxy_pool_topup_interval_seconds
    )
    discovery_registered = register_company_discovery_job(
        scheduler, interval_seconds=settings.company_discovery_interval_seconds
    )
    async with sessionmaker() as session:
        paused_jobs = await apply_saved_switches(scheduler, session)
    if paused_jobs:
        logger.info("background job(s) switched off in the Jobs tab: %s", ", ".join(paused_jobs))
    scheduler.start()
    logger.info(
        "scheduler started with %d source job(s) + 1 backlog scoring job + 1 detail retry job "
        "+ 1 proxy pool top-up job + %d company discovery job",
        job_count,
        int(discovery_registered),
    )
    app.state.scheduler = scheduler

    try:
        yield
    finally:
        scheduler.shutdown(wait=True)
        await engine.dispose()
        logger.info("scheduler shut down")


settings = get_settings()
logging.basicConfig(level=settings.log_level)

app = FastAPI(title="recruFlow API", version=__version__, lifespan=lifespan)
app.state.settings = settings

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.cors_allow_origin],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router)
app.include_router(connectors_router)
app.include_router(scheduler_router)
app.include_router(ingestion_router)
app.include_router(offers_router)
app.include_router(profile_router)
app.include_router(scoring_router)
app.include_router(failures_router)
