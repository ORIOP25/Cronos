from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.scheduler.infrastructure.models import SchedulerVersionV1
from app.services.scheduler_state_service import record_scheduler_change


class ConstraintSemanticValidationError(ValueError):
    """A scheduler constraint references unavailable tenant data."""


async def _owned_constraint_reference(
    db: AsyncSession,
    model,
    entity_id: int,
    organization_id: int,
):
    return await db.scalar(
        select(model).where(
            model.id == entity_id,
            model.organization_id == organization_id,
        )
    )


async def _load_constraint_class_subject(
    db: AsyncSession,
    payload: dict,
    organization_id: int,
):
    class_row = await _owned_constraint_reference(
        db, models.Class, payload["class_id"], organization_id
    )
    subject_row = await _owned_constraint_reference(
        db, models.Subject, payload["subject_id"], organization_id
    )
    if class_row is None or class_row.is_archived or subject_row is None:
        return None
    relationship = await db.scalar(
        select(models.ClassSubjectLink.id).where(
            models.ClassSubjectLink.organization_id == organization_id,
            models.ClassSubjectLink.class_id == payload["class_id"],
            models.ClassSubjectLink.subject_id == payload["subject_id"],
            models.ClassSubjectLink.grade_level == class_row.grade_level,
        )
    )
    return (class_row, subject_row) if relationship is not None else None


async def _validate_constraint_references(
    db: AsyncSession,
    item: schemas.ConstraintCreate,
    organization_id: int,
) -> None:
    payload = item.rule_payload.model_dump()
    rule_type = item.rule_type.value
    invalid = False

    timeslot_id = payload.get("timeslot_id")
    if (
        timeslot_id is not None
        and await _owned_constraint_reference(db, models.Timeslot, timeslot_id, organization_id)
        is None
    ):
        invalid = True

    teacher_id = payload.get("teacher_id")
    if (
        teacher_id is not None
        and await _owned_constraint_reference(db, models.Teacher, teacher_id, organization_id)
        is None
    ):
        invalid = True

    class_subject = None
    if rule_type in {"specific_room", "lock_time"}:
        class_subject = await _load_constraint_class_subject(db, payload, organization_id)
        if class_subject is None:
            invalid = True

    if rule_type == "specific_room" and class_subject is not None:
        class_row, subject_row = class_subject
        room = await _owned_constraint_reference(
            db, models.Room, payload["room_id"], organization_id
        )
        if (
            room is None
            or room.capacity < class_row.size
            or room.room_type_id != subject_row.room_type_id
        ):
            invalid = True

    if invalid:
        raise ConstraintSemanticValidationError(
            "One or more scheduler constraint references are unavailable."
        )


def _constraint_affects_future(payload: dict) -> bool:
    """A rule tied to one past date cannot change the editable future."""
    constraint_date = payload.get("date")
    if constraint_date is None:
        return True
    if isinstance(constraint_date, str):
        constraint_date = date.fromisoformat(constraint_date)
    return constraint_date >= date.today()


async def create_constraint(
    db: AsyncSession,
    item: schemas.ConstraintCreate,
    organization_id: int,
    changed_by_membership_id: int | None = None,
):
    await _validate_constraint_references(db, item, organization_id)
    rule_payload = item.rule_payload.model_dump(exclude_none=True)
    db_item = models.Constraint(
        rule_type=models.ConstraintType(item.rule_type.value),
        organization_id=organization_id,
        class_id=rule_payload.get("class_id"),
        subject_id=rule_payload.get("subject_id"),
        teacher_id=rule_payload.get("teacher_id"),
        room_id=rule_payload.get("room_id"),
        timeslot_id=rule_payload.get("timeslot_id"),
        constraint_date=rule_payload.get("date"),
        day_of_week=rule_payload.get("day_of_week"),
    )
    db.add(db_item)
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="SCHEDULER_CONSTRAINT",
        entity_id=db_item.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after={"rule_type": db_item.rule_type, "rule_payload": db_item.rule_payload},
        changed_by_membership_id=changed_by_membership_id,
        future_impacting=_constraint_affects_future(rule_payload),
    )
    await db.flush()
    await db.refresh(db_item)
    return db_item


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
    return {
        **horizon,
        "active_generation_id": f"v1-{version_id}" if version_id is not None else None,
    }
