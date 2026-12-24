"""Student groups (S18): reading, the checks on save and the scheduler change.

The engine does not use groups yet. What makes a group impossible is decided in
:mod:`student_group_policy`. Every tenant query filters by ``organization_id``.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.domain.school_rules import TargetKind
from app.scheduler.infrastructure.class_modules import load_class_modules
from app.scheduler.infrastructure.rule_translation import Directory, load_target_directory
from app.services import resource_removal
from app.services.scheduler_state_service import SchedulerStateService, record_scheduler_change
from app.services.student_group_policy import group_input, impossible_classes

ENTITY_TYPE = "student_group"
_NAME_INDEX = "uq_student_group_org_name"


# ------------------------------------------------------------------ errors


def _not_found(resource: str) -> AppError:
    return AppError(
        kind="not_found",
        code="resource_not_found",
        detail=f"Student group resource not found: {resource}",
        public_context={"resource": resource},
    )


def _name_exists() -> AppError:
    return AppError(
        kind="conflict",
        code="group_name_exists",
        detail="Já existe um grupo com este nome.",
    )


# ------------------------------------------------------------------ reading


async def _rows(
    db: AsyncSession, organization_id: int, group_id: int | None = None, *, lock: bool = False
) -> list[models.StudentGroup]:
    group = models.StudentGroup
    query = (
        select(group)
        .options(selectinload(group.classes))
        .where(group.organization_id == organization_id)
        .order_by(group.id)
        .execution_options(populate_existing=True)
    )
    if group_id is not None:
        query = query.where(group.id == group_id)
    if lock:
        query = query.with_for_update()
    return list((await db.scalars(query)).all())


async def _row(
    db: AsyncSession, organization_id: int, group_id: int, *, lock: bool = False
) -> models.StudentGroup:
    rows = await _rows(db, organization_id, group_id, lock=lock)
    if not rows:
        raise _not_found(ENTITY_TYPE)
    return rows[0]


def _resources(group) -> list[tuple[TargetKind, int]]:
    """Every teacher, room, subject and class that a saved or new group names."""
    keys = [(TargetKind.TEACHER, group.teacher_id), (TargetKind.ROOM, group.room_id)]
    if group.subject_id is not None:
        keys.append((TargetKind.SUBJECT, group.subject_id))
    return keys + [(TargetKind.CLASS, row.class_id) for row in group.classes]


async def _directory(
    db: AsyncSession, organization_id: int, keys: Collection[tuple[TargetKind, int]]
) -> Directory:
    """Names and archive state, with the same meaning of "archived" as the school rules."""
    wanted = SimpleNamespace(targets=[SimpleNamespace(kind=kind, id=key) for kind, key in keys])
    return await load_target_directory(db, organization_id, [wanted])


async def _reads(
    db: AsyncSession, organization_id: int, rows: Sequence[models.StudentGroup]
) -> list[schemas.StudentGroupRead]:
    if not rows:
        return []
    directory = await _directory(
        db, organization_id, [key for row in rows for key in _resources(row)]
    )
    membership = models.OrganizationMembership
    authors = dict(
        (
            await db.execute(
                select(membership.id, membership.organization_display_name).where(
                    membership.organization_id == organization_id,
                    membership.id.in_({row.created_by_membership_id for row in rows} - {None}),
                )
            )
        ).all()
    )

    def resource(kind: TargetKind, identity: int) -> dict:
        info = directory[(kind, identity)]
        return {"id": identity, "name": info.name, "archived": info.archived}

    reads = []
    for row in rows:
        archived = {kind for kind, key in _resources(row) if directory[(kind, key)].archived}
        reasons = ["class_missing"] if len(row.classes) < row.class_count else []
        reasons += [
            f"{kind.value}_archived"
            for kind in (TargetKind.TEACHER, TargetKind.ROOM, TargetKind.SUBJECT, TargetKind.CLASS)
            if kind in archived
        ]
        reads.append(
            schemas.StudentGroupRead(
                id=row.id,
                name=row.name,
                teacher=resource(TargetKind.TEACHER, row.teacher_id),
                room=resource(TargetKind.ROOM, row.room_id),
                subject=None
                if row.subject_id is None
                else resource(TargetKind.SUBJECT, row.subject_id),
                weekly_minutes=row.weekly_minutes,
                lessons_per_day=row.lessons_per_day,
                starts_on=row.starts_on,
                ends_on=row.ends_on,
                classes=[
                    {
                        **resource(TargetKind.CLASS, item.class_id),
                        "student_count": item.student_count,
                        "linked": item.linked,
                    }
                    for item in row.classes
                ],
                student_total=sum(item.student_count for item in row.classes),
                needs_confirmation=bool(reasons),
                confirmation_reasons=reasons,
                created_by_name=authors.get(row.created_by_membership_id),
                created_at=row.created_at,
            )
        )
    return reads


async def list_groups(db: AsyncSession, organization_id: int) -> list[schemas.StudentGroupRead]:
    return await _reads(db, organization_id, await _rows(db, organization_id))


async def get_group(
    db: AsyncSession, organization_id: int, group_id: int
) -> schemas.StudentGroupRead:
    return (await _reads(db, organization_id, [await _row(db, organization_id, group_id)]))[0]


# ------------------------------------------------------------------ checks


async def _check_name(
    db: AsyncSession, organization_id: int, name: str, group_id: int | None
) -> None:
    group = models.StudentGroup
    query = select(group.id).where(
        group.organization_id == organization_id, func.lower(group.name) == func.lower(name)
    )
    if group_id is not None:
        query = query.where(group.id != group_id)
    if await db.scalar(query.limit(1)) is not None:
        raise _name_exists()


def _named(directory: Directory, kind: TargetKind, ids: Collection[int]) -> list[dict]:
    rows = [{"id": key, "name": directory[(kind, key)].name} for key in ids]
    return sorted(rows, key=lambda row: (row["name"], row["id"]))


def _names(rows: list[dict]) -> str:
    return ", ".join(row["name"] for row in rows)


async def _check_sizes(
    db: AsyncSession,
    organization_id: int,
    data: schemas.StudentGroupWrite,
    directory: Directory,
) -> None:
    capacity = await db.scalar(
        select(models.Room.capacity).where(
            models.Room.organization_id == organization_id, models.Room.id == data.room_id
        )
    )
    total = sum(row.student_count for row in data.classes)
    if total > capacity:
        raise AppError(
            kind="bad_request",
            code="group_room_too_small",
            detail=f"A sala tem {capacity} lugares e o grupo tem {total} alunos.",
            public_context={"room_capacity": capacity, "student_total": total},
        )
    sizes = dict(
        (
            await db.execute(
                select(models.Class.id, models.Class.size).where(
                    models.Class.organization_id == organization_id,
                    models.Class.id.in_([row.class_id for row in data.classes]),
                )
            )
        ).all()
    )
    over = [row.class_id for row in data.classes if row.student_count > sizes[row.class_id]]
    if over:
        classes = _named(directory, TargetKind.CLASS, over)
        raise AppError(
            kind="bad_request",
            code="group_too_many_students",
            detail=f"Há mais alunos no grupo do que na turma: {_names(classes)}.",
            public_context={"classes": classes},
        )


async def _joint_group_of_class(
    db: AsyncSession, organization_id: int, subject_id: int, class_ids: Collection[int]
) -> dict[int, int]:
    member = models.joint_lesson_group_member
    link = models.ClassSubjectLink
    rows = await db.execute(
        select(link.class_id, member.c.group_id)
        .join(
            member,
            (member.c.organization_id == link.organization_id)
            & (member.c.class_subject_link_id == link.id),
        )
        .join(
            models.Class,
            (models.Class.organization_id == link.organization_id)
            & (models.Class.id == link.class_id),
        )
        .where(
            link.organization_id == organization_id,
            link.subject_id == subject_id,
            link.class_id.in_(class_ids),
            link.grade_level == models.Class.grade_level,
        )
    )
    return dict(rows.all())


async def _check_linked(
    db: AsyncSession,
    organization_id: int,
    data: schemas.StudentGroupWrite,
    directory: Directory,
) -> None:
    """A linked class has the subject, and its teacher can be there at that time (W24)."""
    # An archived class that stays in the group has no lessons to overlap.
    linked = [
        row.class_id
        for row in data.classes
        if row.linked and not directory[(TargetKind.CLASS, row.class_id)].archived
    ]
    if not linked:
        return
    subjects = {}
    if data.subject_id is not None:
        keys = {(class_id, data.subject_id) for class_id in linked}
        subjects = await load_class_modules(db, organization_id, keys=keys)
    missing = [class_id for class_id in linked if (class_id, data.subject_id) not in subjects]
    if missing:
        classes = _named(directory, TargetKind.CLASS, missing)
        raise AppError(
            kind="bad_request",
            code="group_subject_missing",
            detail=f"Turmas sem a disciplina ligada: {_names(classes)}.",
            public_context={"classes": classes},
        )
    # The teachers the generation uses: of each selected module, else of the class subject.
    # ponytail: a module already given still counts its teacher, and one joint lesson of the
    # subject is enough whatever modules it covers; both need the progress of the year.
    teachers_of_class = {
        class_id: {
            teacher_id
            for teacher_id in (
                [module.teacher_id for module in subject.selected] or [subject.link_teacher_id]
            )
            if teacher_id is not None
        }
        for (class_id, _), subject in subjects.items()
    }
    impossible = impossible_classes(
        data.teacher_id,
        teachers_of_class,
        await _joint_group_of_class(db, organization_id, data.subject_id, linked),
    )
    if not impossible:
        return
    names = await _directory(
        db, organization_id, [(TargetKind.TEACHER, teacher_id) for teacher_id in impossible]
    )
    teachers = [
        {**teacher, "classes": _named(directory, TargetKind.CLASS, impossible[teacher["id"]])}
        for teacher in _named(names, TargetKind.TEACHER, impossible)
    ]
    reasons = "; ".join(f"{row['name']} ({_names(row['classes'])})" for row in teachers)
    raise AppError(
        kind="conflict",
        code="group_impossible",
        detail=f"Grupo impossível, o mesmo professor teria de estar em dois sítios: {reasons}.",
        public_context={"teachers": teachers},
    )


async def _check(
    db: AsyncSession,
    organization_id: int,
    data: schemas.StudentGroupWrite,
    existing: models.StudentGroup | None = None,
) -> None:
    keys = _resources(data)
    directory = await _directory(db, organization_id, keys)
    kept = set(_resources(existing)) if existing else set()
    for key in keys:
        # Unknown and of another school look the same (R27).
        if key not in directory or (directory[key].archived and key not in kept):
            raise _not_found(key[0].value)
    await _check_sizes(db, organization_id, data, directory)
    await _check_linked(db, organization_id, data, directory)
    await _check_name(db, organization_id, data.name, existing.id if existing else None)


# ------------------------------------------------------------------ changes


async def _lock(db: AsyncSession, organization_id: int) -> None:
    """Same first lock as record_scheduler_change, so checks and writes are serialised."""
    await SchedulerStateService(db).get_active_school_year(organization_id, for_update=True)


def _class_rows(
    organization_id: int, data: schemas.StudentGroupWrite
) -> list[models.StudentGroupClass]:
    return [
        models.StudentGroupClass(organization_id=organization_id, **row.model_dump())
        for row in data.classes
    ]


def _stored_fields(data: schemas.StudentGroupWrite) -> dict:
    return {**data.model_dump(exclude={"classes"}), "class_count": len(data.classes)}


async def _flush(db: AsyncSession) -> None:
    try:
        await db.flush()
    except IntegrityError as exc:
        # Two saves of one name at the same time: the unique index decides.
        if _NAME_INDEX not in str(exc.orig):
            raise
        raise _name_exists() from exc


async def create_group(
    db: AsyncSession,
    organization_id: int,
    data: schemas.StudentGroupWrite,
    *,
    changed_by_membership_id: int,
) -> schemas.StudentGroupRead:
    await _lock(db, organization_id)
    await _check(db, organization_id, data)
    row = models.StudentGroup(
        organization_id=organization_id,
        created_by_membership_id=changed_by_membership_id,
        classes=_class_rows(organization_id, data),
        **_stored_fields(data),
    )
    db.add(row)
    await _flush(db)
    await record_scheduler_change(
        db,
        organization_id,
        entity_type=ENTITY_TYPE,
        entity_id=row.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=group_input(row),
        changed_by_membership_id=changed_by_membership_id,
    )
    return await get_group(db, organization_id, row.id)


async def replace_group(
    db: AsyncSession,
    organization_id: int,
    group_id: int,
    data: schemas.StudentGroupWrite,
    *,
    changed_by_membership_id: int,
) -> schemas.StudentGroupRead:
    await _lock(db, organization_id)
    row = await _row(db, organization_id, group_id, lock=True)
    before = group_input(row)
    await _check(db, organization_id, data, row)
    # Delete the old class rows first: the unit of work would insert a kept one before.
    row.classes.clear()
    await db.flush()
    for name, value in _stored_fields(data).items():
        setattr(row, name, value)
    row.classes.extend(_class_rows(organization_id, data))
    await _flush(db)
    await record_scheduler_change(
        db,
        organization_id,
        entity_type=ENTITY_TYPE,
        entity_id=group_id,
        operation=models.SchedulerStateChangeOperation.UPDATE,
        before=before,
        after=group_input(row),
        changed_by_membership_id=changed_by_membership_id,
    )
    return await get_group(db, organization_id, group_id)


async def delete_group(
    db: AsyncSession,
    organization_id: int,
    group_id: int,
    *,
    changed_by_membership_id: int,
) -> None:
    await _lock(db, organization_id)
    row = await _row(db, organization_id, group_id, lock=True)
    if await resource_removal.group_has_lessons(db, organization_id, group_id):
        raise resource_removal.group_lessons_block()
    before = group_input(row)
    await db.delete(row)
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type=ENTITY_TYPE,
        entity_id=group_id,
        operation=models.SchedulerStateChangeOperation.DELETE,
        before=before,
        after=None,
        changed_by_membership_id=changed_by_membership_id,
    )
