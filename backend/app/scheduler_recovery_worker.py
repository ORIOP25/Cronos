from __future__ import annotations

import asyncio
from datetime import datetime

import structlog
from sqlalchemy import select, text

from app import models
from app.celery_worker import celery_app
from app.config import settings
from app.core.logging import safe_exception_frames
from app.db.database import SessionLocal
from app.db.tenant import set_async_tenant_context
from app.scheduler.infrastructure import jobs as scheduler_jobs
from app.scheduler.infrastructure.jobs import (
    queue_metadata,
    reconcile_abandoned,
    scheduler_now,
)
from app.scheduler.infrastructure.planned_credit import settle_past_lessons

logger = structlog.get_logger(__name__)


async def _supervise_scheduler_v1() -> dict[str, int | bool]:
    """Recover abandoned attempts and wake the executor when work is waiting."""
    async with SessionLocal() as db:
        reconciled = await reconcile_abandoned(
            db,
            stale_after_seconds=settings.SCHEDULER_V1_ABANDONED_SECONDS,
            now_utc=scheduler_now(),
        )
        metadata = await queue_metadata(db)
        queued = any(row["status"] == "QUEUED" for row in metadata)
        running = any(row["status"] in ("RUNNING", "VALIDATING") for row in metadata)
    if queued and not running:
        celery_app.send_task("scheduler.v1.run_next_job")
    return {"reconciled": reconciled, "queued": queued, "running": running}


async def _settle_planned_credit(now_utc: datetime | None = None) -> dict[str, int]:
    """Settle past lessons for every school without logs; one failure never stops the rest."""
    async with SessionLocal() as discovery_db:
        result = await discovery_db.execute(
            text("SELECT app_security.list_reconciliation_organization_ids()")
        )
        organization_ids = [int(value) for value in result.scalars()]

    moment = now_utc or scheduler_jobs.scheduler_now()
    processed = lessons = minutes = warnings = errors = 0
    for organization_id in organization_ids:
        try:
            async with SessionLocal.begin() as db:
                await set_async_tenant_context(db, organization_id)
                year = await db.scalar(
                    select(models.SchedulerSchoolYear).where(
                        models.SchedulerSchoolYear.organization_id == organization_id,
                        models.SchedulerSchoolYear.is_active.is_(True),
                    )
                )
                if year is None:
                    continue
                outcome = await settle_past_lessons(db, organization_id, year, moment)
            lessons += outcome.lessons
            minutes += outcome.minutes
            warnings += len(outcome.warnings)
            processed += 1
        except Exception as exc:
            errors += 1
            logger.warning(
                "planned_credit_org_failed",
                organization_id=organization_id,
                error_type=type(exc).__name__,
                exception_frames=safe_exception_frames(exc),
            )
    return {
        "organizations_processed": processed,
        "lessons": lessons,
        "minutes": minutes,
        "warnings": warnings,
        "errors": errors,
    }


@celery_app.task(name="scheduler.v1.supervise")
def supervise_scheduler_v1_task() -> dict[str, int | bool]:
    return asyncio.run(_supervise_scheduler_v1())


@celery_app.task(name="scheduler.v1.settle_planned_credit")
def settle_planned_credit_task() -> dict[str, int]:
    return asyncio.run(_settle_planned_credit())
