"""Materialize product curriculum data into the v1 planning tables.

The product configures classes, subjects, modules and teacher links. The v1
engine plans from ``CurricularAssignment`` and ``CurricularRequirement``, so
every generation request rebuilds that projection from the live links before
the snapshot is captured. The rebuild is idempotent and stays in the caller's
transaction.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Set

from sqlalchemy import delete, exists, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.scheduler.domain.class_curriculum import replacement_teacher, requirements_by_teacher
from app.scheduler.infrastructure.class_modules import (
    ClassSubjectKey,
    ClassSubjectModules,
    load_class_modules,
)
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularDebt,
    CurricularExecution,
    CurricularRequirement,
    SchedulerLessonV1,
    SchedulerRecoveryReservationV1,
    SchedulerVersionUnplacedV1,
)
from app.scheduler.infrastructure.occurrences import (
    annul_removed_subject_debt,
    raise_moved_debt,
    release_moved_debt,
)
from app.scheduler.infrastructure.progress import (
    load_credited_modules,
    load_executed_minutes,
    store_requirements,
)
from app.scheduler.infrastructure.snapshot import SnapshotConfigurationError


async def sync_curricular_projection(
    db: AsyncSession,
    organization_id: int,
    school_year: models.SchedulerSchoolYear,
    *,
    keys: Collection[ClassSubjectKey] | None = None,
    membership_id: int | None = None,
) -> int:
    """Upsert live class/subject links and drop projections that no longer apply.

    ``keys`` limits the work to those class and subject pairs (W24). A pair whose
    selection is empty is then left out of the plan instead of failing, because the
    edit that is saving it may be the one that selects the first module.

    Each module of a link has its own teacher, hours and order (read through
    ``class_modules``), so a link projects one assignment per teacher that owns a
    selected module. A retired module (left the selection) or one that moved to
    another teacher is closed in place when it keeps execution credit, so the ledger
    stays replayable; without credit its requirement is dropped. A link with a
    teacher and no selected module cannot reach the solver and fails here.

    A subject that left its class has no link: its open debt is annulled and its
    assignments leave the plan, closed at the given minutes. The annulment needs an
    author, so without ``membership_id`` those assignments stay as they are.
    """
    # Sessions run with autoflush off: pending link and selection changes must reach the
    # database before the reader selects columns from it.
    await db.flush()
    if keys is not None and not keys:
        return 0
    class_subjects = await load_class_modules(
        db, organization_id, keys=keys, year_start=school_year.start_date.year
    )
    live: dict[ClassSubjectKey, ClassSubjectModules] = {}
    for key, class_subject in class_subjects.items():
        if not class_subject.has_teacher:
            continue
        if not class_subject.selected:
            if keys is not None:
                continue
            raise SnapshotConfigurationError(
                "CLASS_SUBJECT_WITHOUT_MODULES",
                f"A turma {class_subject.class_name} tem a disciplina "
                f"{class_subject.subject_name} sem módulos "
                "selecionados. Remova a disciplina ou selecione pelo menos um módulo.",
                public_context={"class_id": key[0], "subject_id": key[1]},
            )
        live[key] = class_subject

    assignment_query = select(CurricularAssignment).where(
        CurricularAssignment.organization_id == organization_id,
        CurricularAssignment.school_year_id == school_year.id,
    )
    if keys is not None:
        assignment_query = assignment_query.where(
            tuple_(CurricularAssignment.class_id, CurricularAssignment.subject_id).in_(list(keys))
        )
    by_key: dict[ClassSubjectKey, dict[int, CurricularAssignment]] = defaultdict(dict)
    for row in (await db.scalars(assignment_query)).all():
        by_key[(row.class_id, row.subject_id)][row.teacher_id] = row
    for key, class_subject in live.items():
        _move_the_only_assignment(by_key[key], class_subject)

    every_assignment = [row.id for rows in by_key.values() for row in rows.values()]
    executed = await load_executed_minutes(db, organization_id, every_assignment)
    credited = await load_credited_modules(db, organization_id, every_assignment)
    removed = await _keys_without_link(db, organization_id, by_key.keys() - class_subjects.keys())
    for key, assignments in by_key.items():
        if key in removed and membership_id is not None:
            await annul_removed_subject_debt(db, organization_id, *key, membership_id=membership_id)
            await _close_requirements(db, organization_id, assignments.values())
        if key not in live:
            await _drop_unused(db, organization_id, assignments.values())
            continue
        owned = requirements_by_teacher(
            live[key].modules,
            {teacher_id: executed.get(row.id, {}) for teacher_id, row in assignments.items()},
            {teacher_id: credited.get(row.id, set()) for teacher_id, row in assignments.items()},
        )
        for teacher_id in owned.keys() - assignments.keys():
            assignment = CurricularAssignment(
                organization_id=organization_id,
                school_year_id=school_year.id,
                class_id=key[0],
                subject_id=key[1],
                teacher_id=teacher_id,
            )
            db.add(assignment)
            assignments[teacher_id] = assignment
        await db.flush()
        for teacher_id, assignment in assignments.items():
            await store_requirements(db, organization_id, assignment.id, owned.get(teacher_id, ()))
        await _drop_unused(
            db,
            organization_id,
            [row for teacher_id, row in assignments.items() if teacher_id not in owned],
        )
    await db.flush()
    return len(live)


async def project_with_moved_debt(
    db: AsyncSession,
    organization_id: int,
    school_year: models.SchedulerSchoolYear,
    keys: Collection[ClassSubjectKey],
    *,
    membership_id: int | None,
    release_debt: bool = True,
) -> None:
    """Project the class subjects right after a write; open debt follows a moved module (W05, W24).

    Call it after the new teacher, hours and order are written, with the caller's locks
    held: the school year, then its state. The debt is released before the projection
    rewrites the requirements and raised again on the new owner after it.
    """
    moved = []
    if release_debt:
        for class_id, subject_id in sorted(keys):
            moved += await release_moved_debt(
                db, organization_id, class_id, subject_id, membership_id=membership_id
            )
    await sync_curricular_projection(
        db, organization_id, school_year, keys=keys, membership_id=membership_id
    )
    await raise_moved_debt(db, organization_id, moved, membership_id=membership_id)


def _move_the_only_assignment(
    assignments: dict[int, CurricularAssignment], class_subject: ClassSubjectModules
) -> None:
    """When one teacher replaces the one assignment of a class subject, the assignment moves.

    The assignment keeps its history and debts; the ledger replays under the new teacher.
    """
    owner = replacement_teacher(class_subject.modules, assignments.keys())
    if owner is not None:
        (teacher_id,) = assignments
        assignments[owner] = assignments.pop(teacher_id)
        assignments[owner].teacher_id = owner


async def _keys_without_link(
    db: AsyncSession, organization_id: int, keys: Collection[ClassSubjectKey]
) -> Set[ClassSubjectKey]:
    """Pairs whose subject left the class. A link of another grade or year still counts."""
    link = models.ClassSubjectLink
    rows = await db.execute(
        select(link.class_id, link.subject_id).where(
            link.organization_id == organization_id,
            tuple_(link.class_id, link.subject_id).in_(list(keys)),
        )
    )
    return keys - {(class_id, subject_id) for class_id, subject_id in rows.all()}


async def _close_requirements(
    db: AsyncSession, organization_id: int, assignments: Iterable[CurricularAssignment]
) -> None:
    """The planning view closes an unplanned requirement at its given minutes."""
    await db.execute(
        update(CurricularRequirement)
        .where(
            CurricularRequirement.organization_id == organization_id,
            CurricularRequirement.assignment_id.in_([row.id for row in assignments]),
        )
        .values(planned=False)
    )


async def _drop_unused(
    db: AsyncSession, organization_id: int, assignments: Iterable[CurricularAssignment]
) -> None:
    """Delete assignments that left the plan and never had lessons, credit or debt."""
    for assignment in assignments:
        if await _assignment_has_history(db, organization_id, assignment.id):
            continue
        await db.execute(
            delete(CurricularRequirement).where(
                CurricularRequirement.organization_id == organization_id,
                CurricularRequirement.assignment_id == assignment.id,
            )
        )
        await db.delete(assignment)


async def _assignment_has_history(
    db: AsyncSession, organization_id: int, assignment_id: int
) -> bool:
    """Any row that still points at the assignment, so deleting it would break a foreign key."""
    for model, column in (
        (SchedulerLessonV1, SchedulerLessonV1.assignment_id),
        (CurricularExecution, CurricularExecution.assignment_id),
        (CurricularDebt, CurricularDebt.assignment_id),
        (SchedulerRecoveryReservationV1, SchedulerRecoveryReservationV1.assignment_id),
        (SchedulerVersionUnplacedV1, SchedulerVersionUnplacedV1.assignment_id),
        (
            models.OperationalScheduleBlock,
            models.OperationalScheduleBlock.substitute_curricular_assignment_id,
        ),
    ):
        found = await db.scalar(
            select(
                exists().where(model.organization_id == organization_id, column == assignment_id)
            )
        )
        if found:
            return True
    return False
