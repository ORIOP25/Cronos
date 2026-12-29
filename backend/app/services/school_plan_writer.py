"""Writes the school plan into the school (F1-D17..D23, W16..W24).

The pure comparison decides what the file means; this module applies it with set-based
writes inside the caller's transaction. Nothing here talks to Clerk: new teachers are
``scheduler_only`` profiles without an account (F1-I07, F1-R05). The caller locks the school
year first and projects the touched class subjects once, afterwards (W24).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.auth import Actor
from app.core.exceptions import AppError
from app.core.text import fold_text
from app.scheduler.infrastructure.occurrences import annul_retired_module_debt
from app.services import (
    building_service,
    external_codes,
    foundation_service,
    joint_lesson_service,
    member_service,
)
from app.services import school_plan_diff_policy as diff
from app.services.bulk_import_policy import BulkImportIssue
from app.services.room_type_service import resolve_active_room_type
from app.services.school_plan_policy import PlanTeacher, SchoolPlan, _key

ClassSubjectKey = tuple[int, int]
DSD_ROLE_SOURCE = "dsd_import"
ROLE_DEFAULT_NAMES = {
    fold_text(code): name for name, code, _ in foundation_service.DEFAULT_ROLE_TYPES
}


@dataclass(frozen=True)
class _CatalogueModule:
    id: int
    minutes: int
    order: int


@dataclass
class _Catalogue:
    subject_id: int
    modules: dict[str, _CatalogueModule]  # by folded module code
    orders: set[int]  # every order the subject uses, coded or not


BATCH = 2000  # rows per INSERT: far below the 32 767 bind values of one statement


async def _insert_all(db: AsyncSession, table, rows: list[dict], *returning):
    """Insert many rows in a few statements; returns the ``returning`` columns of every row."""
    found = []
    for start in range(0, len(rows), BATCH):
        statement = table.insert().values(rows[start : start + BATCH])
        if returning:
            found += (await db.execute(statement.returning(*returning))).all()
        else:
            await db.execute(statement)
    return found


def _role_rows(
    organization_id: int,
    plan: SchoolPlan,
    teachers: dict[str, int],
    role_type_ids: dict[str, int],
) -> list[dict]:
    """One non-protected imported row per teacher and role type, summing repeated entries."""
    totals: dict[tuple[int, int], int] = {}
    for person in plan.teachers:
        teacher_id = teachers.get(person.process_number)
        if teacher_id is None:
            continue
        for role in person.roles:
            role_type_id = role_type_ids.get(role.code)
            if role_type_id is None or role.minutes <= 0:
                continue
            key = (teacher_id, role_type_id)
            totals[key] = totals.get(key, 0) + role.minutes
    return [
        {
            "organization_id": organization_id,
            "teacher_id": teacher_id,
            "role_type_id": role_type_id,
            "annual_minutes": minutes,
            "protected": False,
            "class_id": None,
            "course_id": None,
            "source": DSD_ROLE_SOURCE,
        }
        for (teacher_id, role_type_id), minutes in sorted(totals.items())
        if minutes > 0
    ]


def _role_scope(
    plan: SchoolPlan,
    teachers: dict[str, int],
    role_type_ids: dict[str, int],
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Teachers and role types whose previously imported rows this file replaces."""
    teacher_ids = tuple(
        sorted(
            {
                teachers[person.process_number]
                for person in plan.teachers
                if person.process_number in teachers
            }
        )
    )
    selected_types = tuple(
        sorted({role_type_ids[code] for code in plan.role_codes if code in role_type_ids})
    )
    return teacher_ids, selected_types


def _resolve_role_type_ids(
    role_types: Iterable[tuple[int, str, str]], codes: Iterable[str]
) -> dict[str, int]:
    """Resolve DSD role codes to active role types by folded code, then default name."""
    by_code: dict[str, int] = {}
    by_name: dict[str, int] = {}
    for role_type_id, code, name in role_types:
        by_code.setdefault(fold_text(code), role_type_id)
        by_name.setdefault(fold_text(name), role_type_id)
    resolved: dict[str, int] = {}
    missing: set[str] = set()
    for code in codes:
        role_type_id = by_code.get(fold_text(code))
        if role_type_id is None:
            default_name = ROLE_DEFAULT_NAMES.get(fold_text(code))
            if default_name is not None:
                role_type_id = by_name.get(fold_text(default_name))
        if role_type_id is None:
            missing.add(code)
        else:
            resolved[code] = role_type_id
    if missing:
        missing_codes = sorted(missing)
        raise AppError(
            kind="validation",
            code="role_type_not_found",
            detail=(
                f"Active role type not found for DSD role column(s): {', '.join(missing_codes)}."
            ),
            public_context={"resource": "role_type", "codes": missing_codes},
        )
    return resolved


async def _write_roles(
    db: AsyncSession,
    organization_id: int,
    plan: SchoolPlan,
    teachers: dict[str, int],
) -> None:
    """Replace imported DSD role hours for the file's teachers; manual and protected rows stay."""
    if not plan.role_codes:
        return
    await foundation_service.ensure_default_role_types(db, organization_id)
    role_types = (
        await db.execute(
            select(
                models.SchoolRoleType.id,
                models.SchoolRoleType.code,
                models.SchoolRoleType.name,
            )
            .where(
                models.SchoolRoleType.organization_id == organization_id,
                models.SchoolRoleType.is_archived.is_(False),
            )
            .order_by(models.SchoolRoleType.id)
        )
    ).all()
    role_type_ids = _resolve_role_type_ids(role_types, plan.role_codes)
    teacher_ids, selected_types = _role_scope(plan, teachers, role_type_ids)
    if not teacher_ids or not selected_types:
        return
    await db.execute(
        delete(models.TeacherRole).where(
            models.TeacherRole.organization_id == organization_id,
            models.TeacherRole.teacher_id.in_(teacher_ids),
            models.TeacherRole.role_type_id.in_(selected_types),
            models.TeacherRole.protected.is_(False),
            models.TeacherRole.source == DSD_ROLE_SOURCE,
        )
    )
    rows = _role_rows(organization_id, plan, teachers, role_type_ids)
    if rows:
        await _insert_all(db, models.TeacherRole.__table__, rows)


async def _write_subjects(
    db: AsyncSession,
    organization_id: int,
    comparison: diff.PlanComparison,
    state: diff.SchoolState,
    chosen: dict[str, diff.StateSubject],
) -> dict[str, _Catalogue]:
    """Create missing subjects and modules; existing catalogue hours and order never change."""
    room_type = await resolve_active_room_type(db, organization_id, None)
    orders = {s.id: {m.order for m in s.modules} for s in state.subjects}  # duplicates included
    catalogue: dict[str, _Catalogue] = {}
    new_modules: list[tuple[_Catalogue, str, dict]] = []
    for file_class in comparison.classes:
        for subject in file_class.subjects:
            key = _key(subject.name)
            entry = catalogue.get(key)
            if entry is None:
                entry = catalogue[key] = await _open_subject(
                    db, organization_id, subject, chosen.get(key), room_type.id, orders
                )
            new_modules += _add_modules(organization_id, subject, entry)
    modules = models.Module.__table__
    ids = {
        (r.subject_id, r.order): r.id
        for r in await _insert_all(
            db,
            modules,
            [row for _, _, row in new_modules],
            modules.c.id,
            modules.c.subject_id,
            modules.c.order,
        )
    }
    for entry, key, row in new_modules:
        entry.modules[key] = _CatalogueModule(
            ids[(row["subject_id"], row["order"])], row["required_minutes"], row["order"]
        )
    return catalogue


async def _open_subject(
    db: AsyncSession,
    organization_id: int,
    subject: diff.ResolvedSubject,
    current: diff.StateSubject | None,
    room_type_id: int,
    orders: dict[int, set[int]],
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
        return _Catalogue(row.id, {}, set())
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
        set(orders[current.id]),
    )


def _add_modules(
    organization_id: int, subject: diff.ResolvedSubject, entry: _Catalogue
) -> list[tuple[_Catalogue, str, dict]]:
    """A new module takes the hours and order of the first class that has it (W18)."""
    rows = []
    for module in subject.modules:
        key = _key(module.code)
        if key in entry.modules:
            continue
        order = module.position if module.position not in entry.orders else max(entry.orders) + 1
        entry.orders.add(order)
        entry.modules[key] = _CatalogueModule(0, module.minutes, order)  # id set once inserted
        rows.append(
            (
                entry,
                key,
                {
                    "organization_id": organization_id,
                    "subject_id": entry.subject_id,
                    "code": module.code,
                    "name": module.name,
                    "required_minutes": module.minutes,
                    "order": order,
                },
            )
        )
    return rows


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
    warnings: list[BulkImportIssue],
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
                await _archive(db, organization_id, created.teacher_id, person, warnings)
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
            await _archive(db, organization_id, match.id, person, warnings)
        await _link_subjects(db, organization_id, match.id, subject_ids)
    return ids


async def _set_membership(
    db: AsyncSession, organization_id: int, teacher_id: int, *guards, **values
) -> int:
    """Update the membership of a teacher; returns the rows changed (0 when a guard refuses)."""
    membership = models.OrganizationMembership
    owner = (
        select(models.Teacher.organization_membership_id)
        .where(models.Teacher.organization_id == organization_id, models.Teacher.id == teacher_id)
        .scalar_subquery()
    )
    result = await db.execute(
        update(membership)
        .where(membership.organization_id == organization_id, membership.id == owner, *guards)
        .values(lock_version=membership.lock_version + 1, **values)
    )
    return result.rowcount


async def _archive(
    db: AsyncSession,
    organization_id: int,
    teacher_id: int,
    person: PlanTeacher,
    warnings: list[BulkImportIssue],
) -> None:
    """Archive a teacher without an account; the update refuses one who gained access (F1-R30)."""
    membership = models.OrganizationMembership
    archived = await _set_membership(
        db,
        organization_id,
        teacher_id,
        membership.account_id.is_(None),
        membership.access_status == models.MembershipAccessStatus.none,
        lifecycle_status=models.MembershipLifecycleStatus.archived,
    )
    if not archived:
        warnings.append(diff.access_kept_issue(person))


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
) -> tuple[dict[str, int], dict[int, int]]:
    """Create the new classes and their course, set the codes of the others, link the courses.

    Returns the class id of every file class and the grade each class is stored at.
    """
    class_ids: dict[str, int] = {}
    grades: dict[int, int] = {}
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
    course_of = dict(
        (
            await db.execute(
                select(models.Class.id, models.Class.course_id).where(
                    models.Class.organization_id == organization_id,
                    models.Class.id.in_(by_id),
                )
            )
        ).all()
    )
    course_subjects: set[tuple[int, int]] = set()
    default_building = await building_service.resolve_building(db, organization_id, None)
    for file_class in comparison.classes:
        if file_class.class_id is not None:
            class_id = class_ids[file_class.code] = file_class.class_id
            grades[class_id] = by_id[class_id].grade
            course_id = course_of[class_id]
            if by_id[class_id].external_code != file_class.code:
                await external_codes.ensure_code_free(
                    db, models.Class, organization_id, file_class.code, class_id
                )
                await db.execute(
                    update(models.Class)
                    .where(
                        models.Class.organization_id == organization_id, models.Class.id == class_id
                    )
                    .values(external_code=file_class.code)
                )
        else:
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
            await external_codes.ensure_code_free(
                db, models.Class, organization_id, file_class.code
            )
            row = models.Class(
                organization_id=organization_id,
                course_id=course_id,
                building_id=default_building.id,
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
            grades[row.id] = file_class.grade
        course_subjects.update(
            (course_id, catalogue[_key(s.name)].subject_id) for s in file_class.subjects
        )
    if course_subjects:
        await db.execute(
            pg_insert(models.course_subject_link)
            .values(
                [
                    {"organization_id": organization_id, "course_id": c, "subject_id": s}
                    for c, s in sorted(course_subjects)
                ]
            )
            .on_conflict_do_nothing()
        )
    return class_ids, grades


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
    grades: dict[int, int],
    teachers: dict[str, int],
    admin_id: int | None,
) -> tuple[set[ClassSubjectKey], dict[ClassSubjectKey, int]]:
    """Write the links of the file classes: new ones in one INSERT, the rest rewritten."""
    link_table = models.ClassSubjectLink
    by_catalogue_id = {m.id: m for entry in catalogue.values() for m in entry.modules.values()}
    current = {c.id: {s.subject_id: s for s in c.subjects} for c in state.classes}
    link_ids = {
        (r.class_id, r.subject_id): r.id
        for r in (
            await db.execute(
                select(link_table.id, link_table.class_id, link_table.subject_id)
                .join(
                    models.Class,
                    (models.Class.organization_id == link_table.organization_id)
                    & (models.Class.id == link_table.class_id),
                )
                .where(
                    link_table.organization_id == organization_id,
                    link_table.class_id.in_(class_ids.values()),
                    link_table.grade_level == models.Class.grade_level,
                )
            )
        ).all()
    }
    keys: set[ClassSubjectKey] = set()
    created: list[tuple[ClassSubjectKey, dict, list[dict]]] = []
    rewritten: list[tuple[int, int | None, list[dict]]] = []
    removed: list[ClassSubjectKey] = []
    for file_class in comparison.classes:
        class_id = class_ids[file_class.code]
        wanted = set()
        for subject in file_class.subjects:
            entry = catalogue[_key(subject.name)]
            key = (class_id, entry.subject_id)
            wanted.add(entry.subject_id)
            targets = _targets(subject, entry, teachers)
            before = current.get(class_id, {}).get(entry.subject_id)
            if _same_as_school(before, targets):
                continue
            default = _link_teacher(targets)
            rows = _own_rows(targets, by_catalogue_id, default)
            if key in link_ids:
                await _annul_retired(
                    db, organization_id, admin_id, class_id, entry.subject_id, before, targets
                )
                rewritten.append((link_ids[key], default, rows))
            else:
                head = {
                    "organization_id": organization_id,
                    "class_id": class_id,
                    "subject_id": entry.subject_id,
                    "grade_level": grades[class_id],
                    "teacher_id": default,
                }
                created.append((key, head, rows))
            keys.add(key)
        removed += [
            (class_id, subject_id) for subject_id in current.get(class_id, {}).keys() - wanted
        ]
    for key in removed:
        await _remove_link(db, organization_id, state, link_ids[key], key, admin_id)
        keys.add(key)
    created_ids = await _insert_all(
        db,
        link_table.__table__,
        [head for _, head, _ in created],
        link_table.__table__.c.id,
        link_table.__table__.c.class_id,
        link_table.__table__.c.subject_id,
    )
    link_ids.update({(row.class_id, row.subject_id): row.id for row in created_ids})
    for link_id, default, _ in rewritten:
        await db.execute(
            update(link_table)
            .where(link_table.organization_id == organization_id, link_table.id == link_id)
            .values(teacher_id=default)
        )
    if rewritten:
        await db.execute(
            delete(models.class_subject_module).where(
                models.class_subject_module.c.organization_id == organization_id,
                models.class_subject_module.c.class_subject_link_id.in_(
                    [link_id for link_id, _, _ in rewritten]
                ),
            )
        )
    selections = [
        {"organization_id": organization_id, "class_subject_link_id": link_id, **row}
        for link_id, rows in [
            *((link_ids[key], rows) for key, _, rows in created),
            *((link_id, rows) for link_id, _, rows in rewritten),
        ]
        for row in rows
    ]
    await _insert_all(db, models.class_subject_module, selections)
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
    admin_id: int | None,
) -> None:
    """Remove a class subject the file no longer has; its joint membership is already gone."""
    class_id, subject_id = key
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
    warnings: list[BulkImportIssue] | None = None,
) -> set[ClassSubjectKey]:
    """Write everything; returns the class subjects whose curriculum changed.

    ``warnings`` receives what the write itself refused to change (a teacher with access).
    """
    warnings = [] if warnings is None else warnings
    chosen, _ = diff.choose_subjects(state, comparison.classes)
    found, _ = diff.resolve_teachers(plan, state)
    catalogue = await _write_subjects(db, organization_id, comparison, state, chosen)
    teachers = await _write_teachers(
        db, organization_id, admin, plan, found, _teaching(comparison, catalogue), warnings
    )
    await _write_roles(db, organization_id, plan, teachers)
    class_ids, grades = await _write_classes(db, organization_id, comparison, state, catalogue)
    writes, ended = diff.joint_writes(comparison, state, chosen)
    reused = sorted({w.reuse_id for w in writes if w.reuse_id is not None})
    dropped = sorted({*ended, *(i for w in writes for i in w.drop_ids)})
    by_id = {g.id: g for g in state.joint_groups}
    await joint_lesson_service.release_import_groups(
        db, organization_id, delete_ids=dropped, reuse_ids=reused
    )
    keys = {(c, by_id[i].subject_id) for i in [*dropped, *reused] for c in by_id[i].class_ids}
    written, link_ids = await _write_links(
        db,
        organization_id,
        comparison,
        state,
        catalogue,
        class_ids,
        grades,
        teachers,
        admin.membership_id,
    )
    keys |= written
    keys |= await _write_joint(db, organization_id, writes, catalogue, class_ids, link_ids)
    return keys
