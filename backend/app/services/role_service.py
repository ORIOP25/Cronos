"""School roles: role types, teacher roles and the weekly role projection on read.

Role types belong to one school and are compared by folded name and code (F3-D31).
Teacher roles store annual role hours; a protected role also stores its fixed
weekly slots, while a non-protected role is placed on read in the free Cargos
cells first and then in the other free cells, up to its weekly hours (F3-D35,
W23). Every teacher role mutation records a future-impacting scheduler change
(W19).
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Collection
from datetime import date, time, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.exceptions import AppError
from app.core.text import fold_text
from app.scheduler.domain.availability_marks import (
    ADDITIONAL_SCORE,
    LESSONS_SCORE,
    ROLES_SCORE,
    alternation_week,
)
from app.scheduler.infrastructure import operations
from app.services import grid_version_service
from app.services.meeting_service import active_teacher_ids, resolve_participant_teacher_ids
from app.services.scheduler_state_service import record_scheduler_change

MAX_ROLE_CODE_LENGTH = 50


def _role_type_not_found() -> AppError:
    return AppError(
        kind="not_found",
        code="resource_not_found",
        detail="Role type not found",
        public_context={"resource": "role_type"},
    )


def _teacher_not_found(teacher_id: int, organization_id: int) -> AppError:
    return AppError(
        kind="not_found",
        code="resource_not_found",
        detail=f"Teacher {teacher_id} was not found in organization {organization_id}.",
        public_context={"resource": "teacher"},
    )


def _teacher_role_not_found() -> AppError:
    return AppError(
        kind="not_found",
        code="resource_not_found",
        detail="Teacher role not found",
        public_context={"resource": "teacher_role"},
    )


def _role_type_fixed() -> AppError:
    return AppError(
        kind="conflict",
        code="role_type_fixed",
        detail="System role types cannot be renamed, archived or removed",
    )


def _role_type_name_taken() -> AppError:
    return AppError(
        kind="conflict", code="role_type_name_taken", detail="Role type name already exists"
    )


def _role_type_code_taken() -> AppError:
    return AppError(
        kind="conflict", code="role_type_code_taken", detail="Role type code already exists"
    )


async def _lock_catalogue(db: AsyncSession, organization_id: int) -> None:
    """Serialize role-type writes of one school before folded-name lookups."""
    locked = await db.scalar(
        select(models.Organization.id)
        .where(models.Organization.id == organization_id)
        .with_for_update()
    )
    if locked is None:
        raise AppError(kind="not_found", code="resource_not_found", detail="Organization not found")


async def _all_role_types(db: AsyncSession, organization_id: int) -> list[models.SchoolRoleType]:
    return list(
        (
            await db.scalars(
                select(models.SchoolRoleType)
                .where(models.SchoolRoleType.organization_id == organization_id)
                .order_by(models.SchoolRoleType.sort_order, models.SchoolRoleType.name)
            )
        ).all()
    )


async def _load_active_role_type(
    db: AsyncSession, organization_id: int, role_type_id: int
) -> models.SchoolRoleType:
    role_type = await db.scalar(
        select(models.SchoolRoleType).where(
            models.SchoolRoleType.id == role_type_id,
            models.SchoolRoleType.organization_id == organization_id,
            models.SchoolRoleType.is_archived.is_(False),
        )
    )
    if role_type is None:
        raise _role_type_not_found()
    return role_type


def _find_by_folded(
    role_types, *, name: str | None = None, code: str | None = None, exclude_id=None
):
    folded_name = fold_text(name) if name is not None else None
    folded_code = fold_text(code) if code is not None else None
    for role_type in role_types:
        if role_type.id == exclude_id:
            continue
        if folded_name is not None and fold_text(role_type.name) == folded_name:
            return role_type
        if folded_code is not None and fold_text(role_type.code) == folded_code:
            return role_type
    return None


def _generate_code(name: str, existing: list[models.SchoolRoleType]) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "_", fold_text(name)).strip("_").upper() or "CARGO"
    base = base[: MAX_ROLE_CODE_LENGTH - 4]
    taken = {fold_text(role_type.code) for role_type in existing}
    candidate = base
    suffix = 2
    while fold_text(candidate) in taken:
        candidate = f"{base}_{suffix}"[:MAX_ROLE_CODE_LENGTH]
        suffix += 1
    return candidate


def _normalise_code(code: str) -> str:
    return code.strip().upper()


async def _role_type_references(
    db: AsyncSession, organization_id: int, role_type_id: int
) -> dict[str, int]:
    teacher_roles = await db.scalar(
        select(func.count())
        .select_from(models.TeacherRole)
        .where(
            models.TeacherRole.organization_id == organization_id,
            models.TeacherRole.role_type_id == role_type_id,
        )
    )
    meetings = await db.scalar(
        select(func.count())
        .select_from(models.SchoolMeeting)
        .where(
            models.SchoolMeeting.organization_id == organization_id,
            models.SchoolMeeting.role_type_id == role_type_id,
        )
    )
    return {"teacher_roles": int(teacher_roles or 0), "meetings": int(meetings or 0)}


async def list_role_types(db: AsyncSession, organization_id: int) -> list[schemas.RoleTypeRead]:
    role_types = await _all_role_types(db, organization_id)
    return [
        schemas.RoleTypeRead.model_validate(role_type)
        for role_type in role_types
        if not role_type.is_archived
    ]


async def create_role_type(
    db: AsyncSession, data: schemas.RoleTypeCreate, organization_id: int
) -> schemas.RoleTypeRead:
    await _lock_catalogue(db, organization_id)
    existing_types = await _all_role_types(db, organization_id)
    name_conflict = _find_by_folded(existing_types, name=data.name)
    if name_conflict is not None:
        if not name_conflict.is_archived:
            raise _role_type_name_taken()
        if data.code is not None:
            code = _normalise_code(data.code)
            if _find_by_folded(existing_types, code=code, exclude_id=name_conflict.id):
                raise _role_type_code_taken()
        else:
            code = name_conflict.code
        conflict = _find_by_folded(existing_types, code=code, exclude_id=name_conflict.id)
        if conflict is not None:
            raise _role_type_code_taken()
        name_conflict.name = data.name
        name_conflict.code = code
        name_conflict.sort_order = data.sort_order
        name_conflict.is_archived = False
        await db.flush()
        return schemas.RoleTypeRead.model_validate(name_conflict)

    if data.code is not None:
        code = _normalise_code(data.code)
        if _find_by_folded(existing_types, code=code):
            raise _role_type_code_taken()
    else:
        code = _generate_code(data.name, existing_types)

    role_type = models.SchoolRoleType(
        organization_id=organization_id,
        name=data.name,
        code=code,
        is_system=False,
        sort_order=data.sort_order,
        is_archived=False,
    )
    db.add(role_type)
    await db.flush()
    return schemas.RoleTypeRead.model_validate(role_type)


async def update_role_type(
    db: AsyncSession,
    role_type_id: int,
    data: schemas.RoleTypeUpdate,
    organization_id: int,
) -> schemas.RoleTypeRead:
    await _lock_catalogue(db, organization_id)
    role_type = await _load_active_role_type(db, organization_id, role_type_id)
    update_data = data.model_dump(exclude_unset=True)
    if role_type.is_system:
        if (
            update_data.get("name") is not None
            or update_data.get("code") is not None
            or update_data.get("is_archived") is True
        ):
            raise _role_type_fixed()
        if data.sort_order is not None:
            role_type.sort_order = data.sort_order
            await db.flush()
        return schemas.RoleTypeRead.model_validate(role_type)

    existing_types = await _all_role_types(db, organization_id)
    if data.name is not None:
        if _find_by_folded(existing_types, name=data.name, exclude_id=role_type.id):
            raise _role_type_name_taken()
        role_type.name = data.name
    if data.code is not None:
        code = _normalise_code(data.code)
        if _find_by_folded(existing_types, code=code, exclude_id=role_type.id):
            raise _role_type_code_taken()
        role_type.code = code
    if data.sort_order is not None:
        role_type.sort_order = data.sort_order
    if data.is_archived is True:
        references = await _role_type_references(db, organization_id, role_type.id)
        if references["teacher_roles"] or references["meetings"]:
            raise AppError(
                kind="conflict",
                code="resource_in_use",
                detail="Role type is used by teacher roles or meetings",
                public_context=references,
            )
        role_type.is_archived = True
    await db.flush()
    return schemas.RoleTypeRead.model_validate(role_type)


async def delete_role_type(db: AsyncSession, role_type_id: int, organization_id: int) -> str:
    await _lock_catalogue(db, organization_id)
    role_type = await _load_active_role_type(db, organization_id, role_type_id)
    if role_type.is_system:
        raise _role_type_fixed()
    references = await _role_type_references(db, organization_id, role_type.id)
    if references["teacher_roles"] or references["meetings"]:
        raise AppError(
            kind="conflict",
            code="resource_in_use",
            detail="Role type is used by teacher roles or meetings",
            public_context=references,
        )
    await db.delete(role_type)
    await db.flush()
    return "hard_delete"


# ============================================================
# TEACHER ROLES (W21, W19)
# ============================================================


async def resolve_active_teacher_id(db: AsyncSession, organization_id: int, teacher_id: int) -> int:
    """Teacher of the school whose membership is not archived (directors, F3-D38)."""
    found = await db.scalar(
        select(models.Teacher.id)
        .join(
            models.OrganizationMembership,
            models.OrganizationMembership.id == models.Teacher.organization_membership_id,
        )
        .where(
            models.Teacher.id == teacher_id,
            models.Teacher.organization_id == organization_id,
            models.OrganizationMembership.lifecycle_status
            == models.MembershipLifecycleStatus.active,
        )
    )
    if found is None:
        raise _teacher_not_found(teacher_id, organization_id)
    return found


async def _require_teacher(
    db: AsyncSession, organization_id: int, teacher_id: int
) -> models.Teacher:
    teacher = await db.scalar(
        select(models.Teacher).where(
            models.Teacher.id == teacher_id,
            models.Teacher.organization_id == organization_id,
        )
    )
    if teacher is None:
        raise _teacher_not_found(teacher_id, organization_id)
    return teacher


async def _require_class(db: AsyncSession, organization_id: int, class_id: int) -> None:
    found = await db.scalar(
        select(models.Class.id).where(
            models.Class.id == class_id,
            models.Class.organization_id == organization_id,
            models.Class.is_archived.is_(False),
        )
    )
    if found is None:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail="Class not found",
            public_context={"resource": "class"},
        )


async def _require_course(db: AsyncSession, organization_id: int, course_id: int) -> None:
    found = await db.scalar(
        select(models.Course.id).where(
            models.Course.id == course_id,
            models.Course.organization_id == organization_id,
            models.Course.is_archived.is_(False),
        )
    )
    if found is None:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail="Course not found",
            public_context={"resource": "course"},
        )


async def _validate_timeslots(
    db: AsyncSession, organization_id: int, timeslot_ids: list[int]
) -> None:
    if not timeslot_ids:
        return
    found = set(
        (
            await db.scalars(
                select(models.Timeslot.id).where(
                    models.Timeslot.organization_id == organization_id,
                    models.Timeslot.id.in_(set(timeslot_ids)),
                )
            )
        ).all()
    )
    if len(found) != len(set(timeslot_ids)):
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail="Timeslot not found",
            public_context={"resource": "timeslot"},
        )


def _validate_slots(slots: list[schemas.TeacherRoleSlotWrite]) -> None:
    seen: set[tuple[int, int]] = set()
    for slot in slots:
        key = (slot.timeslot_id, slot.week)
        if key in seen:
            raise AppError(
                kind="validation",
                code="validation_error",
                detail="Os blocos horários do cargo não podem estar duplicados.",
            )
        seen.add(key)


async def _load_slots(
    db: AsyncSession, organization_id: int, teacher_role_id: int
) -> list[models.TeacherRoleSlot]:
    return list(
        (
            await db.scalars(
                select(models.TeacherRoleSlot)
                .where(
                    models.TeacherRoleSlot.organization_id == organization_id,
                    models.TeacherRoleSlot.teacher_role_id == teacher_role_id,
                )
                .order_by(models.TeacherRoleSlot.week, models.TeacherRoleSlot.id)
            )
        ).all()
    )


async def _replace_slots(
    db: AsyncSession,
    organization_id: int,
    teacher_role_id: int,
    slots: list[schemas.TeacherRoleSlotWrite],
) -> None:
    await db.execute(
        delete(models.TeacherRoleSlot).where(
            models.TeacherRoleSlot.organization_id == organization_id,
            models.TeacherRoleSlot.teacher_role_id == teacher_role_id,
        )
    )
    for slot in slots:
        db.add(
            models.TeacherRoleSlot(
                organization_id=organization_id,
                teacher_role_id=teacher_role_id,
                timeslot_id=slot.timeslot_id,
                week=slot.week,
            )
        )
    await db.flush()


def _role_snapshot(role: models.TeacherRole, slots: list[models.TeacherRoleSlot]) -> dict:
    return {
        "teacher_id": role.teacher_id,
        "role_type_id": role.role_type_id,
        "annual_minutes": role.annual_minutes,
        "protected": role.protected,
        "class_id": role.class_id,
        "course_id": role.course_id,
        "source": role.source,
        "slots": sorted(
            [{"timeslot_id": slot.timeslot_id, "week": slot.week} for slot in slots],
            key=lambda item: (item["week"], item["timeslot_id"]),
        ),
    }


def _slot_read(slot: models.TeacherRoleSlot) -> schemas.TeacherRoleSlotRead:
    return schemas.TeacherRoleSlotRead(
        id=slot.id,
        organization_id=slot.organization_id,
        teacher_role_id=slot.teacher_role_id,
        timeslot_id=slot.timeslot_id,
        week=slot.week,
    )


async def _role_reads(
    db: AsyncSession, organization_id: int, roles: list[models.TeacherRole]
) -> list[schemas.TeacherRoleRead]:
    if not roles:
        return []
    role_ids = [role.id for role in roles]
    type_ids = {role.role_type_id for role in roles}
    role_types = {
        role_type.id: role_type
        for role_type in (
            await db.scalars(
                select(models.SchoolRoleType).where(
                    models.SchoolRoleType.organization_id == organization_id,
                    models.SchoolRoleType.id.in_(type_ids),
                )
            )
        ).all()
    }
    slots_by_role: dict[int, list[models.TeacherRoleSlot]] = {}
    for slot in (
        await db.scalars(
            select(models.TeacherRoleSlot)
            .where(
                models.TeacherRoleSlot.organization_id == organization_id,
                models.TeacherRoleSlot.teacher_role_id.in_(role_ids),
            )
            .order_by(models.TeacherRoleSlot.week, models.TeacherRoleSlot.id)
        )
    ).all():
        slots_by_role.setdefault(slot.teacher_role_id, []).append(slot)
    reads = []
    for role in roles:
        role_type = role_types.get(role.role_type_id)
        reads.append(
            schemas.TeacherRoleRead(
                id=role.id,
                organization_id=role.organization_id,
                teacher_id=role.teacher_id,
                role_type_id=role.role_type_id,
                role_type_name=role_type.name if role_type else None,
                role_type_code=role_type.code if role_type else None,
                annual_minutes=role.annual_minutes,
                protected=role.protected,
                class_id=role.class_id,
                course_id=role.course_id,
                source=role.source,
                slots=[_slot_read(slot) for slot in slots_by_role.get(role.id, [])],
            )
        )
    return reads


async def _load_teacher_role(
    db: AsyncSession, organization_id: int, teacher_id: int, role_id: int, *, for_update=False
) -> models.TeacherRole:
    query = select(models.TeacherRole).where(
        models.TeacherRole.id == role_id,
        models.TeacherRole.organization_id == organization_id,
        models.TeacherRole.teacher_id == teacher_id,
    )
    if for_update:
        query = query.with_for_update()
    role = await db.scalar(query)
    if role is None:
        raise _teacher_role_not_found()
    return role


async def list_teacher_roles(
    db: AsyncSession, organization_id: int, teacher_id: int
) -> list[schemas.TeacherRoleRead]:
    await _require_teacher(db, organization_id, teacher_id)
    roles = list(
        (
            await db.scalars(
                select(models.TeacherRole)
                .where(
                    models.TeacherRole.organization_id == organization_id,
                    models.TeacherRole.teacher_id == teacher_id,
                )
                .order_by(models.TeacherRole.id)
            )
        ).all()
    )
    return await _role_reads(db, organization_id, roles)


async def create_teacher_role(
    db: AsyncSession,
    organization_id: int,
    teacher_id: int,
    data: schemas.TeacherRoleCreate,
    changed_by_membership_id: int | None = None,
) -> schemas.TeacherRoleRead:
    await _lock_catalogue(db, organization_id)
    await _require_teacher(db, organization_id, teacher_id)
    role_type = await _load_active_role_type(db, organization_id, data.role_type_id)
    if data.class_id is not None:
        await _require_class(db, organization_id, data.class_id)
    if data.course_id is not None:
        await _require_course(db, organization_id, data.course_id)
    _validate_slots(data.slots)
    await _validate_timeslots(db, organization_id, [slot.timeslot_id for slot in data.slots])

    role = models.TeacherRole(
        organization_id=organization_id,
        teacher_id=teacher_id,
        role_type_id=role_type.id,
        annual_minutes=data.annual_minutes,
        protected=data.protected,
        class_id=data.class_id,
        course_id=data.course_id,
        source="manual",
    )
    db.add(role)
    await db.flush()
    slots: list[models.TeacherRoleSlot] = []
    if data.protected:
        for slot in data.slots:
            row = models.TeacherRoleSlot(
                organization_id=organization_id,
                teacher_role_id=role.id,
                timeslot_id=slot.timeslot_id,
                week=slot.week,
            )
            db.add(row)
            slots.append(row)
        await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="TEACHER_ROLE",
        entity_id=role.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=_role_snapshot(role, slots),
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return (await _role_reads(db, organization_id, [role]))[0]


async def update_teacher_role(
    db: AsyncSession,
    organization_id: int,
    teacher_id: int,
    role_id: int,
    data: schemas.TeacherRoleUpdate,
    changed_by_membership_id: int | None = None,
) -> schemas.TeacherRoleRead:
    await _lock_catalogue(db, organization_id)
    await _require_teacher(db, organization_id, teacher_id)
    role = await _load_teacher_role(db, organization_id, teacher_id, role_id, for_update=True)
    before_slots = await _load_slots(db, organization_id, role.id)
    before = _role_snapshot(role, before_slots)
    update_data = data.model_dump(exclude_unset=True)

    if update_data.get("role_type_id") is not None:
        role_type = await _load_active_role_type(db, organization_id, update_data["role_type_id"])
        role.role_type_id = role_type.id
    if update_data.get("annual_minutes") is not None:
        role.annual_minutes = update_data["annual_minutes"]
    if update_data.get("protected") is not None:
        role.protected = update_data["protected"]
    if "class_id" in update_data:
        if update_data["class_id"] is not None:
            await _require_class(db, organization_id, update_data["class_id"])
        role.class_id = update_data["class_id"]
    if "course_id" in update_data:
        if update_data["course_id"] is not None:
            await _require_course(db, organization_id, update_data["course_id"])
        role.course_id = update_data["course_id"]

    slots_provided = "slots" in update_data and data.slots is not None
    if slots_provided:
        _validate_slots(data.slots)
        await _validate_timeslots(db, organization_id, [slot.timeslot_id for slot in data.slots])
    if not role.protected:
        await _replace_slots(db, organization_id, role.id, [])
    elif slots_provided:
        await _replace_slots(db, organization_id, role.id, data.slots)
    await db.flush()
    after_slots = await _load_slots(db, organization_id, role.id)
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="TEACHER_ROLE",
        entity_id=role.id,
        operation=models.SchedulerStateChangeOperation.UPDATE,
        before=before,
        after=_role_snapshot(role, after_slots),
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return (await _role_reads(db, organization_id, [role]))[0]


async def delete_teacher_role(
    db: AsyncSession,
    organization_id: int,
    teacher_id: int,
    role_id: int,
    changed_by_membership_id: int | None = None,
) -> None:
    await _lock_catalogue(db, organization_id)
    await _require_teacher(db, organization_id, teacher_id)
    role = await _load_teacher_role(db, organization_id, teacher_id, role_id, for_update=True)
    slots = await _load_slots(db, organization_id, role.id)
    before = _role_snapshot(role, slots)
    await db.execute(
        delete(models.TeacherRoleSlot).where(
            models.TeacherRoleSlot.organization_id == organization_id,
            models.TeacherRoleSlot.teacher_role_id == role.id,
        )
    )
    await db.delete(role)
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="TEACHER_ROLE",
        entity_id=role_id,
        operation=models.SchedulerStateChangeOperation.DELETE,
        before=before,
        after=None,
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()


# ============================================================
# WEEK PROJECTION ON READ (W23, F3-D35)
# ============================================================


def _minutes_between(start: time, end: time) -> int:
    return (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)


def _hhmm(value: time) -> str:
    return value.strftime("%H:%M")


def _parse_hhmm(value: Any) -> time | None:
    try:
        return time.fromisoformat(str(value))
    except ValueError:
        return None


def _intervals_overlap(start_a: time, end_a: time, start_b: time, end_b: time) -> bool:
    return start_a < end_b and start_b < end_a


def _is_occupied(
    day_of_week: int,
    start_time: time,
    end_time: time,
    occupied: list[tuple[int, time, time]],
) -> bool:
    return any(
        occupied_day == day_of_week
        and _intervals_overlap(start_time, end_time, occupied_start, occupied_end)
        for occupied_day, occupied_start, occupied_end in occupied
    )


async def _week_timeslots(
    db: AsyncSession, organization_id: int, week_start: date
) -> list[models.Timeslot]:
    buildings = list(
        (
            await db.scalars(
                select(models.SchoolBuilding).where(
                    models.SchoolBuilding.organization_id == organization_id,
                    models.SchoolBuilding.has_own_grid.is_(True),
                )
            )
        ).all()
    )
    blocks: dict[int, models.Timeslot] = {}
    for building in buildings:
        grid = await grid_version_service.resolve_grid(
            db, organization_id, week_start, building_id=building.id
        )
        for block in grid.blocks:
            blocks[block.id] = block
    if not blocks:
        for block in await grid_version_service.unversioned_blocks(db, organization_id):
            blocks[block.id] = block
    return sorted(blocks.values(), key=lambda item: (item.day_of_week, item.start_time, item.id))


async def _week_meetings(
    db: AsyncSession, organization_id: int, week_start: date
) -> list[tuple[models.SchoolMeeting, list[int]]]:
    week_end = week_start + timedelta(days=6)
    meetings = list(
        (
            await db.scalars(
                select(models.SchoolMeeting)
                .where(
                    models.SchoolMeeting.organization_id == organization_id,
                    models.SchoolMeeting.date.between(week_start, week_end),
                )
                .order_by(models.SchoolMeeting.date, models.SchoolMeeting.start_time)
            )
        ).all()
    )
    if not meetings:
        return []
    links: dict[int, list[int]] = {}
    for meeting_id, participant_id in (
        await db.execute(
            select(
                models.SchoolMeetingTeacher.meeting_id,
                models.SchoolMeetingTeacher.teacher_id,
            ).where(
                models.SchoolMeetingTeacher.organization_id == organization_id,
                models.SchoolMeetingTeacher.meeting_id.in_([meeting.id for meeting in meetings]),
            )
        )
    ).all():
        links.setdefault(meeting_id, []).append(participant_id)
    all_teachers: list[int] | None = None
    result: list[tuple[models.SchoolMeeting, list[int]]] = []
    for meeting in meetings:
        if meeting.participant_mode == "ALL":
            if all_teachers is None:
                all_teachers = await active_teacher_ids(db, organization_id)
            participants = resolve_participant_teacher_ids("ALL", [], all_teachers)
        else:
            stored = links.get(meeting.id, [])
            if meeting.participant_mode == "ALL_EXCEPT":
                if all_teachers is None:
                    all_teachers = await active_teacher_ids(db, organization_id)
                participants = resolve_participant_teacher_ids("ALL_EXCEPT", stored, all_teachers)
            else:
                participants = resolve_participant_teacher_ids("LISTED", stored, [])
        result.append((meeting, participants))
    return result


async def teachers_role_week(
    db: AsyncSession,
    organization_id: int,
    week_start: date,
    *,
    teacher_ids: Collection[int] | None = None,
    max_date: date | None = None,
    week_slots: list[dict] | None = None,
) -> dict[int, schemas.TeacherRoleWeekRead]:
    """Weekly roles of several teachers with a constant number of SQL statements."""
    week_start = week_start - timedelta(days=week_start.weekday())
    teachers_query = select(models.Teacher).where(models.Teacher.organization_id == organization_id)
    requested: list[int] | None = None
    if teacher_ids is not None:
        requested = list(dict.fromkeys(teacher_ids))
        if not requested:
            return {}
        teachers_query = teachers_query.where(models.Teacher.id.in_(requested))
    teachers = list((await db.scalars(teachers_query.order_by(models.Teacher.id))).all())
    if requested is not None:
        found_ids = {teacher.id for teacher in teachers}
        for teacher_id in requested:
            if teacher_id not in found_ids:
                raise _teacher_not_found(teacher_id, organization_id)
    if not teachers:
        return {}

    teacher_by_id = {teacher.id: teacher for teacher in teachers}
    teacher_keys = list(teacher_by_id)
    teacher_weeks = {
        teacher.id: alternation_week(week_start, teacher.availability_alternation_start)
        for teacher in teachers
    }
    week_values = sorted(set(teacher_weeks.values()))
    timeslots = await _week_timeslots(db, organization_id, week_start)
    role_types = {
        role_type.id: role_type
        for role_type in (
            await db.scalars(
                select(models.SchoolRoleType).where(
                    models.SchoolRoleType.organization_id == organization_id
                )
            )
        ).all()
    }
    roles_by_teacher: dict[int, list[models.TeacherRole]] = defaultdict(list)
    for role in (
        await db.scalars(
            select(models.TeacherRole)
            .where(
                models.TeacherRole.organization_id == organization_id,
                models.TeacherRole.teacher_id.in_(teacher_keys),
            )
            .order_by(models.TeacherRole.id)
        )
    ).all():
        roles_by_teacher[role.teacher_id].append(role)

    protected_by_teacher: dict[int, list[tuple[models.TeacherRoleSlot, models.Timeslot]]] = (
        defaultdict(list)
    )
    for slot, timeslot, owner_teacher_id in (
        await db.execute(
            select(models.TeacherRoleSlot, models.Timeslot, models.TeacherRole.teacher_id)
            .join(
                models.TeacherRole,
                (models.TeacherRole.id == models.TeacherRoleSlot.teacher_role_id)
                & (models.TeacherRole.organization_id == models.TeacherRoleSlot.organization_id),
            )
            .join(
                models.Timeslot,
                (models.Timeslot.id == models.TeacherRoleSlot.timeslot_id)
                & (models.Timeslot.organization_id == models.TeacherRoleSlot.organization_id),
            )
            .where(
                models.TeacherRoleSlot.organization_id == organization_id,
                models.TeacherRole.organization_id == organization_id,
                models.TeacherRole.teacher_id.in_(teacher_keys),
                models.TeacherRole.protected.is_(True),
                models.TeacherRoleSlot.week.in_(week_values),
            )
            .order_by(
                models.Timeslot.day_of_week,
                models.Timeslot.start_time,
                models.TeacherRoleSlot.id,
            )
        )
    ).all():
        if slot.week == teacher_weeks[owner_teacher_id]:
            protected_by_teacher[owner_teacher_id].append((slot, timeslot))

    week_meetings = await _week_meetings(db, organization_id, week_start)
    if max_date is not None:
        week_meetings = [item for item in week_meetings if item[0].date <= max_date]
    lessons = week_slots or []
    # Lessons only decide where an unprotected role finds a free block.
    needs_free_blocks = any(
        not role.protected for roles in roles_by_teacher.values() for role in roles
    )
    if week_slots is None and needs_free_blocks:
        lessons = (
            await operations.week_schedule(
                db,
                organization_id,
                week_start=week_start,
                class_id=None,
                teacher_id=None,
            )
            or []
        )
    if max_date is not None:
        lessons = [
            lesson
            for lesson in lessons
            if (lesson.get("date") is None)
            or (
                lesson["date"]
                if isinstance(lesson["date"], date)
                else date.fromisoformat(str(lesson["date"]))
            )
            <= max_date
        ]
    lessons_by_teacher: dict[int, list[dict]] = defaultdict(list)
    for lesson in lessons:
        teacher_info = lesson.get("teacher")
        if teacher_info is not None and teacher_info.get("id") in teacher_by_id:
            lessons_by_teacher[teacher_info["id"]].append(lesson)

    availability_by_teacher: dict[int, dict[int, int]] = defaultdict(dict)
    for availability_teacher_id, availability_week, timeslot_id, score in (
        await db.execute(
            select(
                models.Availability.teacher_id,
                models.Availability.week,
                models.Availability.timeslot_id,
                models.Availability.score,
            ).where(
                models.Availability.organization_id == organization_id,
                models.Availability.teacher_id.in_(teacher_keys),
                models.Availability.week.in_(week_values),
            )
        )
    ).all():
        if availability_week == teacher_weeks[availability_teacher_id]:
            availability_by_teacher[availability_teacher_id][timeslot_id] = score

    weeks_per_year = await db.scalar(
        select(models.OrganizationGridSettings.role_weeks_per_year).where(
            models.OrganizationGridSettings.organization_id == organization_id
        )
    )
    weeks_per_year = int(weeks_per_year or 40)

    result: dict[int, schemas.TeacherRoleWeekRead] = {}
    for teacher_id in teacher_keys:
        result[teacher_id] = _teacher_role_week_read(
            teacher=teacher_by_id[teacher_id],
            week_start=week_start,
            week=teacher_weeks[teacher_id],
            timeslots=timeslots,
            role_types=role_types,
            roles=roles_by_teacher.get(teacher_id, []),
            protected_slots=protected_by_teacher.get(teacher_id, []),
            meetings=[
                (meeting, participants)
                for meeting, participants in week_meetings
                if teacher_id in participants
            ],
            lessons=lessons_by_teacher.get(teacher_id, []),
            availability=availability_by_teacher.get(teacher_id, {}),
            weeks_per_year=weeks_per_year,
        )
    return result


async def teacher_role_week(
    db: AsyncSession,
    organization_id: int,
    teacher_id: int,
    week_start: date,
    *,
    max_date: date | None = None,
) -> schemas.TeacherRoleWeekRead:
    return (
        await teachers_role_week(
            db,
            organization_id,
            week_start=week_start,
            teacher_ids=[teacher_id],
            max_date=max_date,
        )
    )[teacher_id]


def _teacher_role_week_read(
    *,
    teacher: models.Teacher,
    week_start: date,
    week: int,
    timeslots: list[models.Timeslot],
    role_types: dict[int, models.SchoolRoleType],
    roles: list[models.TeacherRole],
    protected_slots: list[tuple[models.TeacherRoleSlot, models.Timeslot]],
    meetings: list[tuple[models.SchoolMeeting, list[int]]],
    lessons: list[dict],
    availability: dict[int, int],
    weeks_per_year: int,
) -> schemas.TeacherRoleWeekRead:
    protected_entries: list[schemas.TeacherRoleWeekEntry] = []
    occupied_intervals: list[tuple[int, time, time]] = []
    role_by_id = {role.id: role for role in roles}
    for slot, timeslot in protected_slots:
        role = role_by_id.get(slot.teacher_role_id)
        if role is None:
            continue
        role_type = role_types.get(role.role_type_id)
        occupied_intervals.append((timeslot.day_of_week, timeslot.start_time, timeslot.end_time))
        protected_entries.append(
            schemas.TeacherRoleWeekEntry(
                kind="protected_role",
                role_id=role.id,
                role_type_id=role.role_type_id,
                role_type_name=role_type.name if role_type else None,
                timeslot_id=timeslot.id,
                day_of_week=timeslot.day_of_week,
                start_time=_hhmm(timeslot.start_time),
                end_time=_hhmm(timeslot.end_time),
                week=week,
                minutes=_minutes_between(timeslot.start_time, timeslot.end_time),
            )
        )

    meeting_entries = [
        schemas.TeacherRoleWeekEntry(
            kind="meeting",
            role_type_id=meeting.role_type_id,
            role_type_name=(
                role_types[meeting.role_type_id].name
                if meeting.role_type_id in role_types
                else None
            ),
            meeting_id=meeting.id,
            title=meeting.title,
            date=meeting.date,
            day_of_week=meeting.date.weekday(),
            start_time=_hhmm(meeting.start_time),
            end_time=_hhmm(meeting.end_time),
            week=week,
            minutes=_minutes_between(meeting.start_time, meeting.end_time),
        )
        for meeting, _participants in meetings
    ]

    for meeting, _participants in meetings:
        occupied_intervals.append((meeting.date.weekday(), meeting.start_time, meeting.end_time))
    meeting_minutes_remaining: dict[int, int] = {}
    for meeting, _participants in meetings:
        if meeting.role_type_id is None:
            continue
        meeting_minutes_remaining[meeting.role_type_id] = meeting_minutes_remaining.get(
            meeting.role_type_id, 0
        ) + _minutes_between(meeting.start_time, meeting.end_time)

    for lesson in lessons:
        info = lesson.get("timeslot") or {}
        lesson_start = _parse_hhmm(info.get("start_time"))
        lesson_end = _parse_hhmm(info.get("end_time"))
        if lesson_start is None or lesson_end is None:
            continue
        occupied_intervals.append((int(info.get("day_of_week", -1)), lesson_start, lesson_end))

    def is_occupied(timeslot: models.Timeslot) -> bool:
        return _is_occupied(
            timeslot.day_of_week,
            timeslot.start_time,
            timeslot.end_time,
            occupied_intervals,
        )

    def priority(timeslot: models.Timeslot) -> int | None:
        if not teacher.availability_submitted:
            return 1
        score = availability.get(timeslot.id)
        if score == ROLES_SCORE:
            return 0
        if score in (LESSONS_SCORE, ADDITIONAL_SCORE):
            return 1
        return None

    candidates: list[tuple[int, models.Timeslot]] = []
    for timeslot in timeslots:
        if is_occupied(timeslot):
            continue
        rank = priority(timeslot)
        if rank is None:
            continue
        candidates.append((rank, timeslot))
    candidates.sort(key=lambda item: (item[0], item[1].day_of_week, item[1].start_time, item[1].id))

    role_entries: list[schemas.TeacherRoleWeekEntry] = []
    for role in roles:
        if role.protected:
            continue
        target_minutes = math.ceil(role.annual_minutes / weeks_per_year)
        remaining_meeting = meeting_minutes_remaining.get(role.role_type_id, 0)
        if remaining_meeting > 0:
            deducted = min(target_minutes, remaining_meeting)
            target_minutes -= deducted
            meeting_minutes_remaining[role.role_type_id] = remaining_meeting - deducted
        placed = 0
        role_type = role_types.get(role.role_type_id)
        for _rank, timeslot in candidates:
            if placed >= target_minutes:
                break
            minutes = _minutes_between(timeslot.start_time, timeslot.end_time)
            if minutes <= 0 or placed + minutes > target_minutes:
                continue
            if _is_occupied(
                timeslot.day_of_week,
                timeslot.start_time,
                timeslot.end_time,
                occupied_intervals,
            ):
                continue
            occupied_intervals.append(
                (timeslot.day_of_week, timeslot.start_time, timeslot.end_time)
            )
            placed += minutes
            role_entries.append(
                schemas.TeacherRoleWeekEntry(
                    kind="role",
                    role_id=role.id,
                    role_type_id=role.role_type_id,
                    role_type_name=role_type.name if role_type else None,
                    timeslot_id=timeslot.id,
                    day_of_week=timeslot.day_of_week,
                    start_time=_hhmm(timeslot.start_time),
                    end_time=_hhmm(timeslot.end_time),
                    week=week,
                    minutes=minutes,
                )
            )

    return schemas.TeacherRoleWeekRead(
        teacher_id=teacher.id,
        week_start=week_start,
        week=week,
        entries=[*protected_entries, *meeting_entries, *role_entries],
    )
