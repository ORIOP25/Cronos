from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.scheduler.infrastructure import publication
from app.scheduler.infrastructure.models import SchedulerVersionV1


def week_monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def teacher_week_horizon(
    start_date: date | None, hard_end_date: date | None, today: date
) -> dict[str, date] | None:
    """Weeks a teacher can browse, from the school start to the hard end date."""
    if hard_end_date is None:
        return None
    start = start_date or hard_end_date
    if start > hard_end_date:
        return None
    min_week_start = week_monday(start)
    max_week_start = week_monday(hard_end_date)
    return {
        "min_week_start": min_week_start,
        "week_start_recommended": min(max(week_monday(today), min_week_start), max_week_start),
        "hard_end_date": hard_end_date,
    }


async def teacher_schedule_horizon(db: AsyncSession, organization_id: int) -> dict | None:
    settings = await db.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == organization_id
        )
    )
    if settings is None:
        return None
    horizon = teacher_week_horizon(
        settings.school_start_date, settings.school_hard_end_date, date.today()
    )
    if horizon is None:
        return None
    version_id = await db.scalar(
        select(SchedulerVersionV1.id).where(
            SchedulerVersionV1.organization_id == organization_id,
            SchedulerVersionV1.status == "ACTIVE",
        )
    )
    visible = await publication.visible_until(db, organization_id)
    return {
        **horizon,
        "active_generation_id": f"v1-{version_id}" if version_id is not None else None,
        "publish_by_periods_enabled": visible.enabled,
        "published_until": visible.published_until,
    }
