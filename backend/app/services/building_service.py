"""School buildings and class building days.

Buildings belong to one school (F3-D01..D03). Every school keeps at least one
building and an omitted building defaults to the school's first one. A class
can stay in another building on certain weekdays with optional date bounds
(F3-D08, F3-D09); the pure helpers resolve the building of a class on a date.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.exceptions import AppError
from app.services import resource_removal
from app.services.scheduler_state_service import record_scheduler_change

DEFAULT_BUILDING_NAME = "Edifício 1"
DEFAULT_BUILDING_CODE = "E1"


def date_ranges_overlap(
    a_from: date | None,
    a_until: date | None,
    b_from: date | None,
    b_until: date | None,
) -> bool:
    """Whether two inclusive date ranges overlap; ``None`` is an open bound."""
    return (a_from is None or b_until is None or a_from <= b_until) and (
        b_from is None or a_until is None or b_from <= a_until
    )


def resolve_class_building_id(
    class_building_id: int,
    days,
    on_date: date,
) -> int:
    """Building of a class on a date: the matching day row, else its own building."""
    weekday = on_date.weekday()
    for day in days:
        if day.weekday != weekday:
            continue
        if day.valid_from is not None and on_date < day.valid_from:
            continue
        if day.valid_until is not None and on_date > day.valid_until:
            continue
        return day.building_id
    return class_building_id


def _not_found(detail: str, *, resource: str) -> AppError:
    return AppError(
        kind="not_found",
        code="resource_not_found",
        detail=detail,
        public_context={"resource": resource},
    )


def _building_snapshot(building: models.SchoolBuilding) -> dict:
    return {
        "name": building.name,
        "code": building.code,
        "has_own_grid": building.has_own_grid,
        "sort_order": building.sort_order,
    }


def _day_snapshot(day: models.ClassBuildingDay) -> dict:
    return {
        "class_id": day.class_id,
        "building_id": day.building_id,
        "weekday": day.weekday,
        "valid_from": day.valid_from,
        "valid_until": day.valid_until,
    }


async def _lock_organization(db: AsyncSession, organization_id: int) -> None:
    locked = await db.scalar(
        select(models.Organization.id)
        .where(models.Organization.id == organization_id)
        .with_for_update()
    )
    if locked is None:
        raise _not_found("Organization not found", resource="organization")


async def ensure_default_building(db: AsyncSession, organization_id: int) -> models.SchoolBuilding:
    """Return the school's first building, creating Edifício 1 when none exists."""
    await _lock_organization(db, organization_id)
    building = await db.scalar(
        select(models.SchoolBuilding)
        .where(models.SchoolBuilding.organization_id == organization_id)
        .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
        .limit(1)
    )
    if building is not None:
        return building
    building = models.SchoolBuilding(
        organization_id=organization_id,
        name=DEFAULT_BUILDING_NAME,
        code=DEFAULT_BUILDING_CODE,
        has_own_grid=True,
        sort_order=0,
    )
    db.add(building)
    await db.flush()
    return building


async def _get_building(
    db: AsyncSession, organization_id: int, building_id: int
) -> models.SchoolBuilding:
    building = await db.scalar(
        select(models.SchoolBuilding).where(
            models.SchoolBuilding.id == building_id,
            models.SchoolBuilding.organization_id == organization_id,
        )
    )
    if building is None:
        raise _not_found(
            f"Building {building_id} was not found in organization {organization_id}.",
            resource="building",
        )
    return building


async def resolve_building(
    db: AsyncSession, organization_id: int, building_id: int | None
) -> models.SchoolBuilding:
    """A building of the school, or its first building when the id is omitted."""
    if building_id is None:
        return await ensure_default_building(db, organization_id)
    return await _get_building(db, organization_id, building_id)


async def list_buildings(db: AsyncSession, organization_id: int) -> list[models.SchoolBuilding]:
    buildings = await db.scalars(
        select(models.SchoolBuilding)
        .where(models.SchoolBuilding.organization_id == organization_id)
        .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
    )
    return list(buildings.all())


async def _ensure_unique_building(
    db: AsyncSession,
    organization_id: int,
    *,
    name: str | None,
    code: str | None,
    exclude_id: int | None = None,
) -> None:
    for field, value, column in (
        ("code", code, models.SchoolBuilding.code),
        ("name", name, models.SchoolBuilding.name),
    ):
        if value is None:
            continue
        query = select(models.SchoolBuilding.id).where(
            models.SchoolBuilding.organization_id == organization_id,
            column == value,
        )
        if exclude_id is not None:
            query = query.where(models.SchoolBuilding.id != exclude_id)
        if await db.scalar(query.limit(1)) is not None:
            raise AppError(
                kind="conflict",
                code=f"building_{field}_taken",
                detail=f"A building with this {field} already exists in the school.",
                public_context={"resource": "building", "field": field, "value": value},
            )


async def create_building(
    db: AsyncSession,
    data: schemas.BuildingCreate,
    organization_id: int,
    changed_by_membership_id: int | None = None,
) -> models.SchoolBuilding:
    await _lock_organization(db, organization_id)
    await _ensure_unique_building(db, organization_id, name=data.name, code=data.code)
    building = models.SchoolBuilding(
        organization_id=organization_id,
        name=data.name,
        code=data.code,
        has_own_grid=data.has_own_grid,
        sort_order=data.sort_order,
    )
    db.add(building)
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="SCHOOL_BUILDING",
        entity_id=building.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=_building_snapshot(building),
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return building


async def update_building(
    db: AsyncSession,
    building_id: int,
    data: schemas.BuildingUpdate,
    organization_id: int,
    changed_by_membership_id: int | None = None,
) -> models.SchoolBuilding:
    await _lock_organization(db, organization_id)
    building = await _get_building(db, organization_id, building_id)
    update_data = data.model_dump(exclude_unset=True)
    for required in ("name", "code", "has_own_grid", "sort_order"):
        if required in update_data and update_data[required] is None:
            raise AppError(
                kind="validation",
                code="bad_request",
                detail=f"Building {required} cannot be empty.",
            )
    await _ensure_unique_building(
        db,
        organization_id,
        name=update_data.get("name"),
        code=update_data.get("code"),
        exclude_id=building.id,
    )
    before = _building_snapshot(building)
    for field, value in update_data.items():
        setattr(building, field, value)
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="SCHOOL_BUILDING",
        entity_id=building.id,
        operation=models.SchedulerStateChangeOperation.UPDATE,
        before=before,
        after=_building_snapshot(building),
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return building


async def delete_building(
    db: AsyncSession,
    building_id: int,
    organization_id: int,
    changed_by_membership_id: int | None = None,
) -> str:
    await _lock_organization(db, organization_id)
    building = await _get_building(db, organization_id, building_id)
    reasons = await resource_removal.building_usage(db, organization_id, building_id)
    if reasons:
        raise AppError(
            kind="conflict",
            code="resource_in_use",
            detail=f"Building {building_id} cannot be removed while it is in use.",
            public_context={"resource": "building", "reasons": reasons},
        )
    count = await db.scalar(
        select(models.SchoolBuilding.id)
        .where(
            models.SchoolBuilding.organization_id == organization_id,
            models.SchoolBuilding.id != building_id,
        )
        .limit(1)
    )
    if count is None:
        raise AppError(
            kind="conflict",
            code="building_last",
            detail="A school must keep at least one building.",
            public_context={"resource": "building"},
        )
    before = _building_snapshot(building)
    await db.delete(building)
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="SCHOOL_BUILDING",
        entity_id=building_id,
        operation=models.SchedulerStateChangeOperation.DELETE,
        before=before,
        after=None,
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return "hard_delete"


# --- CLASS BUILDING DAYS ---
async def _get_class(
    db: AsyncSession, organization_id: int, class_id: int, *, for_update: bool = False
) -> models.Class:
    query = select(models.Class).where(
        models.Class.id == class_id,
        models.Class.organization_id == organization_id,
    )
    if for_update:
        query = query.with_for_update()
    db_class = await db.scalar(query)
    if db_class is None:
        raise _not_found(
            f"Class {class_id} was not found in organization {organization_id}.",
            resource="class",
        )
    return db_class


async def _get_day(
    db: AsyncSession, organization_id: int, class_id: int, day_id: int
) -> models.ClassBuildingDay:
    day = await db.scalar(
        select(models.ClassBuildingDay).where(
            models.ClassBuildingDay.id == day_id,
            models.ClassBuildingDay.class_id == class_id,
            models.ClassBuildingDay.organization_id == organization_id,
        )
    )
    if day is None:
        raise _not_found(
            f"Building day {day_id} was not found for class {class_id}.", resource="building_day"
        )
    return day


def _check_date_window(valid_from: date | None, valid_until: date | None) -> None:
    if valid_from is not None and valid_until is not None and valid_until < valid_from:
        raise AppError(
            kind="validation",
            code="bad_request",
            detail="The end date cannot be before the start date.",
        )


async def _ensure_no_overlap(
    db: AsyncSession,
    organization_id: int,
    class_id: int,
    weekday: int,
    valid_from: date | None,
    valid_until: date | None,
    exclude_id: int | None = None,
) -> None:
    query = select(models.ClassBuildingDay).where(
        models.ClassBuildingDay.organization_id == organization_id,
        models.ClassBuildingDay.class_id == class_id,
        models.ClassBuildingDay.weekday == weekday,
    )
    if exclude_id is not None:
        query = query.where(models.ClassBuildingDay.id != exclude_id)
    rows = (await db.scalars(query)).all()
    for row in rows:
        if date_ranges_overlap(valid_from, valid_until, row.valid_from, row.valid_until):
            raise AppError(
                kind="conflict",
                code="building_day_overlap",
                detail="Another building day for this class and weekday covers these dates.",
                public_context={
                    "resource": "building_day",
                    "weekday": weekday,
                    "conflicting_id": row.id,
                },
            )


async def list_class_building_days(
    db: AsyncSession, organization_id: int, class_id: int
) -> list[models.ClassBuildingDay]:
    await _get_class(db, organization_id, class_id)
    days = await db.scalars(
        select(models.ClassBuildingDay)
        .where(
            models.ClassBuildingDay.organization_id == organization_id,
            models.ClassBuildingDay.class_id == class_id,
        )
        .order_by(
            models.ClassBuildingDay.weekday,
            models.ClassBuildingDay.valid_from,
            models.ClassBuildingDay.id,
        )
    )
    return list(days.all())


async def create_class_building_day(
    db: AsyncSession,
    organization_id: int,
    class_id: int,
    data: schemas.ClassBuildingDayCreate,
    changed_by_membership_id: int | None = None,
) -> models.ClassBuildingDay:
    await _get_class(db, organization_id, class_id, for_update=True)
    building = await resolve_building(db, organization_id, data.building_id)
    await _ensure_no_overlap(
        db,
        organization_id,
        class_id,
        data.weekday,
        data.valid_from,
        data.valid_until,
    )
    day = models.ClassBuildingDay(
        organization_id=organization_id,
        class_id=class_id,
        building_id=building.id,
        weekday=data.weekday,
        valid_from=data.valid_from,
        valid_until=data.valid_until,
    )
    db.add(day)
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="CLASS_BUILDING_DAY",
        entity_id=day.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=_day_snapshot(day),
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return day


async def update_class_building_day(
    db: AsyncSession,
    organization_id: int,
    class_id: int,
    day_id: int,
    data: schemas.ClassBuildingDayUpdate,
    changed_by_membership_id: int | None = None,
) -> models.ClassBuildingDay:
    await _get_class(db, organization_id, class_id, for_update=True)
    day = await _get_day(db, organization_id, class_id, day_id)
    update_data = data.model_dump(exclude_unset=True)
    for required in ("building_id", "weekday"):
        if required in update_data and update_data[required] is None:
            raise AppError(
                kind="validation",
                code="bad_request",
                detail=f"Building day {required} cannot be empty.",
            )
    building_id = day.building_id
    if "building_id" in update_data:
        building = await resolve_building(db, organization_id, update_data["building_id"])
        building_id = building.id
    weekday = update_data.get("weekday", day.weekday)
    valid_from = update_data.get("valid_from", day.valid_from)
    valid_until = update_data.get("valid_until", day.valid_until)
    _check_date_window(valid_from, valid_until)
    await _ensure_no_overlap(
        db, organization_id, class_id, weekday, valid_from, valid_until, exclude_id=day.id
    )
    before = _day_snapshot(day)
    day.building_id = building_id
    day.weekday = weekday
    day.valid_from = valid_from
    day.valid_until = valid_until
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="CLASS_BUILDING_DAY",
        entity_id=day.id,
        operation=models.SchedulerStateChangeOperation.UPDATE,
        before=before,
        after=_day_snapshot(day),
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return day


async def delete_class_building_day(
    db: AsyncSession,
    organization_id: int,
    class_id: int,
    day_id: int,
    changed_by_membership_id: int | None = None,
) -> str:
    await _get_class(db, organization_id, class_id)
    day = await _get_day(db, organization_id, class_id, day_id)
    before = _day_snapshot(day)
    await db.delete(day)
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="CLASS_BUILDING_DAY",
        entity_id=day_id,
        operation=models.SchedulerStateChangeOperation.DELETE,
        before=before,
        after=None,
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return "hard_delete"
