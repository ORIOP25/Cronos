"""Writes the school plan into the school (F1-D17..D23, W16..W24).

The pure comparison decides what the file means; this module applies it with set-based
writes inside the caller's transaction. Nothing here talks to Clerk: new teachers are
``scheduler_only`` profiles without an account (F1-I07, F1-R05). The caller locks the school
year first and projects the touched class subjects once, afterwards (W24).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.auth import Actor
from app.core.exceptions import AppError
from app.scheduler.infrastructure.occurrences import annul_retired_module_debt
from app.services import external_codes, joint_lesson_service, member_service
from app.services import school_plan_diff_policy as diff
from app.services.room_type_service import resolve_active_room_type
from app.services.school_plan_policy import SchoolPlan, _key

ClassSubjectKey = tuple[int, int]


@dataclass(frozen=True)
class _CatalogueModule:
    id: int
    minutes: int
    order: int


@dataclass(frozen=True)
class _Catalogue:
    subject_id: int
    modules: dict[str, _CatalogueModule]  # by folded module code


async def _write_subjects(
    db: AsyncSession,
    organization_id: int,
    comparison: diff.PlanComparison,
    state: diff.SchoolState,
    chosen: dict[str, diff.StateSubject],
) -> dict[str, _Catalogue]:
    """Create missing subjects and modules; existing catalogue hours and order never change."""
    room_type = await resolve_active_room_type(db, organization_id, None)
    top_order = {s.id: max((m.order for m in s.modules), default=-1) for s in state.subjects}
    catalogue: dict[str, _Catalogue] = {}
    for file_class in comparison.classes:
        for subject in file_class.subjects:
            key = _key(subject.name)
            entry = catalogue.get(key)
            if entry is None:
                entry = catalogue[key] = await _open_subject(
                    db, organization_id, subject, chosen.get(key), room_type.id, top_order
                )
            await _add_modules(db, organization_id, subject, entry, top_order)
    return catalogue


async def _open_subject(
    db: AsyncSession,
    organization_id: int,
    subject: diff.ResolvedSubject,
    current: diff.StateSubject | None,
    room_type_id: int,
    top_order: dict[int, int],
) -> _Catalogue:
    if current is None:
        row = models.Subject(
            organization_id=organization_id,
            name=subject.name,
            room_type_id=room_type_id,
            external_code=subject.abbreviation,
        )
        db.add(row)
        await db.flush()
        top_order[row.id] = -1
        return _Catalogue(row.id, {})
    if subject.abbreviation and current.external_code != subject.abbreviation:
        await db.execute(
            update(models.Subject)
            .where(
                models.Subject.organization_id == organization_id, models.Subject.id == current.id
            )
            .values(external_code=subject.abbreviation)
        )
    return _Catalogue(
        current.id,
        {_key(m.code or ""): _CatalogueModule(m.id, m.minutes, m.order) for m in current.modules},
    )


async def _add_modules(
    db: AsyncSession,
    organization_id: int,
    subject: diff.ResolvedSubject,
    entry: _Catalogue,
    top_order: dict[int, int],
) -> None:
    """A new module takes the hours and order of the first class that has it (W18)."""
    taken = {m.order for m in entry.modules.values()}
    for module in subject.modules:
        if _key(module.code) in entry.modules:
            continue
        order = module.position if module.position not in taken else top_order[entry.subject_id] + 1
        taken.add(order)
        top_order[entry.subject_id] = max(top_order[entry.subject_id], order)
        row = models.Module(
            organization_id=organization_id,
            subject_id=entry.subject_id,
            code=module.code,
            name=module.name,
            required_minutes=module.minutes,
            order=order,
        )
        db.add(row)
        await db.flush()
        entry.modules[_key(module.code)] = _CatalogueModule(row.id, module.minutes, order)


def _teaching(
    comparison: diff.PlanComparison, catalogue: dict[str, _Catalogue]
) -> dict[str, set[int]]:
    """Subjects each teacher (by process number) teaches in the file."""
    teaches: dict[str, set[int]] = {}
    for file_class in comparison.classes:
        for subject in file_class.subjects:
            for module in subject.modules:
                if module.teacher_process:
                    teaches.setdefault(module.teacher_process, set()).add(
                        catalogue[_key(subject.name)].subject_id
                    )
    return teaches


async def _write_teachers(
    db: AsyncSession,
    organization_id: int,
    admin: Actor,
    plan: SchoolPlan,
    found: dict[str, diff.StateTeacher | None],
    teaches: dict[str, set[int]],
) -> dict[str, int]:
    """Create, rename and archive teachers; returns the teacher id of every process number."""
    ids: dict[str, int] = {}
    for person in plan.teachers:
        subject_ids = sorted(teaches.get(person.process_number, ()))
        match = found.get(person.process_number)
        if match is None:
            created = await member_service.create_member(
                db,
                schemas.MemberCreate(
                    organization_display_name=person.name,
                    process_number=person.process_number,
                    capabilities=["teacher"],
                    teacher_access_mode="scheduler_only",
                    subject_ids=subject_ids,
                ),
                organization_id=organization_id,
                current_admin=admin,
            )
            ids[person.process_number] = created.teacher_id
            if not person.active:
                await _set_membership(db, organization_id, created.teacher_id, archived=True)
            continue
        ids[person.process_number] = match.id
        if match.process_number != person.process_number:
            await db.execute(
                update(models.Teacher)
                .where(
                    models.Teacher.organization_id == organization_id, models.Teacher.id == match.id
                )
                .values(process_number=person.process_number)
            )
        if match.name != person.name:
            await _set_membership(
                db, organization_id, match.id, organization_display_name=person.name
            )
        if not person.active and match.active and not match.has_access:
            await _set_membership(db, organization_id, match.id, archived=True)
        await _link_subjects(db, organization_id, match.id, subject_ids)
    return ids


async def _set_membership(
    db: AsyncSession, organization_id: int, teacher_id: int, *, archived: bool = False, **values
) -> None:
    if archived:
        values["lifecycle_status"] = models.MembershipLifecycleStatus.archived
    membership = models.OrganizationMembership
    owner = (
        select(models.Teacher.organization_membership_id)
        .where(models.Teacher.organization_id == organization_id, models.Teacher.id == teacher_id)
        .scalar_subquery()
    )
    await db.execute(
        update(membership)
        .where(membership.organization_id == organization_id, membership.id == owner)
        .values(lock_version=membership.lock_version + 1, **values)
    )


async def _link_subjects(
    db: AsyncSession, organization_id: int, teacher_id: int, subject_ids: list[int]
) -> None:
    if not subject_ids:
        return
    table = models.teacher_subject_link
    await db.execute(
        pg_insert(table)
        .values(
            [
                {"organization_id": organization_id, "teacher_id": teacher_id, "subject_id": s}
                for s in subject_ids
            ]
        )
        .on_conflict_do_nothing()
    )


async def _write_classes(
    db: AsyncSession,
    organization_id: int,
    comparison: diff.PlanComparison,
    state: diff.SchoolState,
    catalogue: dict[str, _Catalogue],
) -> dict[str, int]:
    """Create the new classes (and their course) and set the external code of the others."""
    class_ids: dict[str, int] = {}
    courses = {
        c.abbreviation.casefold(): c.id
        for c in (
            await db.scalars(
                select(models.Course).where(
                    models.Course.organization_id == organization_id,
                    models.Course.is_archived.is_(False),
                )
            )
        ).all()
    }
    by_id = {c.id: c for c in state.classes}
    for file_class in comparison.classes:
        if file_class.class_id is not None:
            class_ids[file_class.code] = file_class.class_id
            if by_id[file_class.class_id].external_code != file_class.code:
                await external_codes.ensure_code_free(
                    db, models.Class, organization_id, file_class.code, file_class.class_id
                )
                await db.execute(
                    update(models.Class)
                    .where(
                        models.Class.organization_id == organization_id,
                        models.Class.id == file_class.class_id,
                    )
                    .values(external_code=file_class.code)
                )
            continue
        course_id = courses.get(file_class.course.casefold())
        if course_id is None:
            course = models.Course(
                organization_id=organization_id,
                name=file_class.course,
                abbreviation=file_class.course,
            )
            db.add(course)
            await db.flush()
            course_id = courses[file_class.course.casefold()] = course.id
        start = state.school_year_start - (file_class.grade - 10)
        await external_codes.ensure_code_free(db, models.Class, organization_id, file_class.code)
        row = models.Class(
            organization_id=organization_id,
            course_id=course_id,
            name=file_class.code,
            external_code=file_class.code,
            grade_level=file_class.grade,
            size=file_class.size,
            start_year=start,
            end_year=start + 3,
        )
        db.add(row)
        await db.flush()
        class_ids[file_class.code] = row.id
        await db.execute(
            pg_insert(models.course_subject_link)
            .values(
                [
                    {
                        "organization_id": organization_id,
                        "course_id": course_id,
                        "subject_id": catalogue[_key(s.name)].subject_id,
                    }
                    for s in file_class.subjects
                ]
            )
            .on_conflict_do_nothing()
        )
    return class_ids


@dataclass(frozen=True)
class _ModuleTarget:
    module_id: int
    teacher_id: int | None
    minutes: int
    position: int


def _targets(
    subject: diff.ResolvedSubject, entry: _Catalogue, teachers: dict[str, int]
) -> list[_ModuleTarget]:
    return [
        _ModuleTarget(
            entry.modules[_key(m.code)].id,
            teachers.get(m.teacher_process) if m.teacher_process else None,
            m.minutes,
            m.position,
        )
        for m in subject.modules
    ]


def _link_teacher(targets: list[_ModuleTarget]) -> int | None:
    """A module without a teacher has no effective teacher, so the default must stay empty (W03)."""
    owners = [t.teacher_id for t in targets]
    return None if None in owners else owners[0]


def _same_as_school(current: diff.StateClassSubject | None, targets: list[_ModuleTarget]) -> bool:
    if current is None:
        return False
    have = {m.module_id: (m.teacher_id, m.minutes) for m in current.modules}
    want = {t.module_id: (t.teacher_id, t.minutes) for t in targets}
    rank = [m.module_id for m in sorted(current.modules, key=lambda m: m.order)]
    return have == want and rank == [t.module_id for t in sorted(targets, key=lambda t: t.position)]


def _own_rows(
    targets: list[_ModuleTarget], by_id: dict[int, _CatalogueModule], default: int | None
) -> list[dict]:
    """Own values only where they differ from the catalogue; the order is all or nothing (W18)."""
    by_catalogue = [t.module_id for t in sorted(targets, key=lambda t: by_id[t.module_id].order)]
    in_file = [t.module_id for t in sorted(targets, key=lambda t: t.position)]
    own_order = by_catalogue != in_file
    return [
        {
            "module_id": t.module_id,
            "teacher_id": t.teacher_id if t.teacher_id != default else None,
            "required_minutes": t.minutes if t.minutes != by_id[t.module_id].minutes else None,
            "order": t.position if own_order else None,
        }
        for t in targets
    ]


async def _write_links(
    db: AsyncSession,
    organization_id: int,
    comparison: diff.PlanComparison,
    state: diff.SchoolState,
    catalogue: dict[str, _Catalogue],
    class_ids: dict[str, int],
    teachers: dict[str, int],
    admin_id: int | None,
    dropped_groups: set[int],
) -> tuple[set[ClassSubjectKey], dict[ClassSubjectKey, int]]:
    link_table = models.ClassSubjectLink
    module_table = models.class_subject_module
    by_catalogue_id = {m.id: m for entry in catalogue.values() for m in entry.modules.values()}
    current = {c.id: {s.subject_id: s for s in c.subjects} for c in state.classes}
    link_ids = {
        (r.class_id, r.subject_id): r.id
        for r in (
            await db.execute(
                select(link_table.id, link_table.class_id, link_table.subject_id).where(
                    link_table.organization_id == organization_id,
                    link_table.class_id.in_(class_ids.values()),
                )
            )
        ).all()
    }
    keys: set[ClassSubjectKey] = set()
    for file_class in comparison.classes:
        class_id = class_ids[file_class.code]
        wanted = set()
        for subject in file_class.subjects:
            entry = catalogue[_key(subject.name)]
            key = (class_id, entry.subject_id)
            wanted.add(entry.subject_id)
            targets = _targets(subject, entry, teachers)
            if _same_as_school(current.get(class_id, {}).get(entry.subject_id), targets):
                continue
            default = _link_teacher(targets)
            if key not in link_ids:
                row = link_table(
                    organization_id=organization_id,
                    class_id=class_id,
                    subject_id=entry.subject_id,
                    grade_level=file_class.grade,
                    teacher_id=default,
                )
                db.add(row)
                await db.flush()
                link_ids[key] = row.id
            else:
                await _annul_retired(
                    db,
                    organization_id,
                    admin_id,
                    class_id,
                    entry.subject_id,
                    current.get(class_id, {}).get(entry.subject_id),
                    targets,
                )
                await db.execute(
                    update(link_table)
                    .where(
                        link_table.organization_id == organization_id,
                        link_table.id == link_ids[key],
                    )
                    .values(teacher_id=default)
                )
                await db.execute(
                    delete(module_table).where(
                        module_table.c.organization_id == organization_id,
                        module_table.c.class_subject_link_id == link_ids[key],
                    )
                )
            await db.execute(
                module_table.insert().values(
                    [
                        {
                            "organization_id": organization_id,
                            "class_subject_link_id": link_ids[key],
                            **row,
                        }
                        for row in _own_rows(targets, by_catalogue_id, default)
                    ]
                )
            )
            keys.add(key)
        for subject_id in current.get(class_id, {}).keys() - wanted:
            await _remove_link(
                db,
                organization_id,
                state,
                link_ids[(class_id, subject_id)],
                (class_id, subject_id),
                dropped_groups,
                admin_id,
            )
            keys.add((class_id, subject_id))
    return keys, link_ids


async def _annul_retired(
    db: AsyncSession,
    organization_id: int,
    admin_id: int | None,
    class_id: int,
    subject_id: int,
    current: diff.StateClassSubject | None,
    targets: list[_ModuleTarget],
) -> None:
    """A module that leaves the class does not keep open debt; its given hours stay (F1-R13)."""
    if current is None:
        return
    kept = {t.module_id for t in targets}
    retired = sorted(m.module_id for m in current.modules if m.module_id not in kept)
    if retired:
        await annul_retired_module_debt(
            db, organization_id, class_id, subject_id, retired, membership_id=admin_id
        )


async def _remove_link(
    db: AsyncSession,
    organization_id: int,
    state: diff.SchoolState,
    link_id: int,
    key: ClassSubjectKey,
    dropped_groups: set[int],
    admin_id: int | None,
) -> None:
    class_id, subject_id = key
    if any(
        g.subject_id == subject_id and class_id in g.class_ids and g.id not in dropped_groups
        for g in state.joint_groups
    ):
        raise AppError(
            kind="conflict",
            code="resource_in_use",
            detail="A ligação pertence a uma aula conjunta.",
        )
    current = next(c for c in state.classes if c.id == class_id)
    link = next(s for s in current.subjects if s.subject_id == subject_id)
    await annul_retired_module_debt(
        db,
        organization_id,
        class_id,
        subject_id,
        [m.module_id for m in link.modules],
        membership_id=admin_id,
    )
    await db.execute(
        delete(models.ClassSubjectLink).where(
            models.ClassSubjectLink.organization_id == organization_id,
            models.ClassSubjectLink.id == link_id,
        )
    )


async def _write_joint(
    db: AsyncSession,
    organization_id: int,
    writes: list[diff.JointWrite],
    catalogue: dict[str, _Catalogue],
    class_ids: dict[str, int],
    link_ids: dict[ClassSubjectKey, int],
) -> set[ClassSubjectKey]:
    """One group per connected set of classes and subject, over the modules left at 0 hours."""
    keys: set[ClassSubjectKey] = set()
    for write in writes:
        entry = catalogue[write.group.subject]
        members = [(class_ids[code], entry.subject_id) for code in sorted(write.group.classes)]
        await joint_lesson_service.write_import_group(
            db,
            organization_id,
            subject_id=entry.subject_id,
            link_ids=[link_ids[key] for key in members],
            module_ids=sorted(entry.modules[code].id for code in write.group.modules),
            group_id=write.reuse_id,
        )
        keys.update(members)
    return keys


async def apply_plan(
    db: AsyncSession,
    organization_id: int,
    admin: Actor,
    plan: SchoolPlan,
    comparison: diff.PlanComparison,
    state: diff.SchoolState,
) -> set[ClassSubjectKey]:
    """Write everything; returns the class subjects whose curriculum changed."""
    chosen, _ = diff.choose_subjects(state, comparison.classes)
    found, _ = diff.resolve_teachers(plan, state)
    catalogue = await _write_subjects(db, organization_id, comparison, state, chosen)
    teachers = await _write_teachers(
        db, organization_id, admin, plan, found, _teaching(comparison, catalogue)
    )
    class_ids = await _write_classes(db, organization_id, comparison, state, catalogue)
    writes, ended = diff.joint_writes(comparison, state, chosen)
    dropped = {*ended, *(i for w in writes for i in w.drop_ids)}
    keys: set[ClassSubjectKey] = set()
    by_id = {g.id: g for g in state.joint_groups}
    for group_id in sorted(dropped):
        await joint_lesson_service.delete_joint_group(
            db, group_id, organization_id, admin.membership_id
        )
        keys.update((c, by_id[group_id].subject_id) for c in by_id[group_id].class_ids)
    written, link_ids = await _write_links(
        db,
        organization_id,
        comparison,
        state,
        catalogue,
        class_ids,
        teachers,
        admin.membership_id,
        dropped,
    )
    keys |= written
    keys |= await _write_joint(db, organization_id, writes, catalogue, class_ids, link_ids)
    return keys
