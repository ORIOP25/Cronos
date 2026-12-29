"""Public class timetable link: one secret token per school, read-only, no login.

The token is resolved by a SECURITY DEFINER function before any tenant context
exists. Every later read runs under that school's RLS context.
"""

from datetime import date

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.core.text import has_nul_byte
from app.db.tenant import set_async_tenant_context
from app.scheduler.domain.public_timetable import public_week_slots
from app.scheduler.infrastructure import operations, publication
from app.services import grid_version_service


class PublicTimetableUnavailable(Exception):
    """Unknown, disabled or replaced link, or a deactivated school."""


class PublicClassNotFound(Exception):
    """The class does not belong to this school or is archived."""


def _slot_in_visible_period(slot: dict, visible: publication.VisibleUntil) -> bool:
    value = slot.get("date")
    if value is None:
        return False
    day = value if isinstance(value, date) else date.fromisoformat(str(value))
    return visible.includes(day)


async def _school_for(db: AsyncSession, token: str) -> int:
    if has_nul_byte(token):
        raise PublicTimetableUnavailable
    organization_id = await db.scalar(
        text("SELECT app_security.resolve_public_timetable_organization(:token)"),
        {"token": token},
    )
    if organization_id is None:
        raise PublicTimetableUnavailable
    await set_async_tenant_context(db, organization_id)
    return organization_id


async def _school_timeslots(db: AsyncSession, organization_id: int) -> list[models.Timeslot]:
    """Every distinct block of the school's grid buildings (F3-R26)."""
    today = await grid_version_service.school_today(db, organization_id)
    building_ids = (
        await db.scalars(
            select(models.SchoolBuilding.id)
            .where(
                models.SchoolBuilding.organization_id == organization_id,
                models.SchoolBuilding.has_own_grid.is_(True),
            )
            .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
        )
    ).all()
    seen = set()
    timeslots = []
    for building_id in list(building_ids) or [None]:
        resolved = await grid_version_service.resolve_grid(
            db, organization_id, today, building_id=building_id
        )
        for slot in resolved.blocks:
            signature = (slot.day_of_week, slot.start_time, slot.end_time)
            if signature in seen:
                continue
            seen.add(signature)
            timeslots.append(slot)
    timeslots.sort(key=lambda slot: (slot.day_of_week, slot.start_time, slot.end_time))
    return timeslots


async def timetable_summary(db: AsyncSession, token: str) -> dict:
    organization_id = await _school_for(db, token)
    school_name = await db.scalar(
        select(models.Organization.name).where(models.Organization.id == organization_id)
    )
    year, version = await operations.active_year_and_version(db, organization_id)
    classes = (
        await db.execute(
            select(models.Class.id, models.Class.name)
            .where(
                models.Class.organization_id == organization_id,
                models.Class.is_archived.is_(False),
            )
            .order_by(models.Class.name, models.Class.id)
        )
    ).all()
    timeslots = await _school_timeslots(db, organization_id)
    visible = await publication.visible_until(db, organization_id)
    return {
        "school_name": school_name,
        "start_date": year.start_date if year else None,
        "end_date": year.hard_end_date if year else None,
        "has_schedule": version is not None,
        "classes": [{"id": row.id, "name": row.name} for row in classes],
        "timeslots": [
            {
                "day_of_week": slot.day_of_week,
                "start_time": slot.start_time.strftime("%H:%M"),
                "end_time": slot.end_time.strftime("%H:%M"),
            }
            for slot in timeslots
        ],
        "publish_by_periods_enabled": visible.enabled,
        "published_until": visible.published_until,
    }


async def class_week(db: AsyncSession, token: str, class_id: int, week_start: date) -> list[dict]:
    organization_id = await _school_for(db, token)
    class_exists = await db.scalar(
        select(models.Class.id).where(
            models.Class.organization_id == organization_id,
            models.Class.id == class_id,
            models.Class.is_archived.is_(False),
        )
    )
    if class_exists is None:
        raise PublicClassNotFound
    slots = await operations.week_schedule(
        db, organization_id, week_start=week_start, class_id=class_id, teacher_id=None
    )
    visible = await publication.visible_until(db, organization_id)
    if slots and visible.enabled:
        slots = [slot for slot in slots if _slot_in_visible_period(slot, visible)]
    return public_week_slots(slots or [])
