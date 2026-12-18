"""Count the past lessons of a school that keeps no lesson logs (F1-D26).

``settle_past_lessons`` is the one function that credits past lessons on its own. It
writes the same ledger origin, slices and COMPLETED log a teacher's record would, so
every reader sees an ordinary given lesson, flagged ``counted_automatically``. It reads
per assignment and per school, never per lesson, and it is idempotent: a counted lesson
holds a COMPLETED log and is not a candidate again.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.domain.planned_credit import counts_automatically, credits_that_fit
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.infrastructure.models import (
    JOB_ACTIVE_STATUSES,
    CurricularAssignment,
    SchedulerJobV1,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
)
from app.scheduler.infrastructure.operations import (
    LESSON_LOG_ORIGIN,
    lesson_switches,
    lock_school_year_state,
)
from app.scheduler.infrastructure.progress import (
    load_active_version_id,
    load_execution_entries,
    load_late_room,
    load_planning_requirements,
    record_executions,
)

AUTOMATIC_COUNT_REASON = "Aula contada automaticamente"
NO_ROOM_WARNING = "Aula contada sem horas: a disciplina já não tem horas por dar."
CREDIT_FAILED_WARNING = "Aula não contada: as horas da turma não puderam ser registadas."

logger = structlog.get_logger(__name__)
CREDIT_FAILED_WARNING = "Aula não contada: as horas da turma não puderam ser registadas."


@dataclass(frozen=True)
class CreditWarning:
    lesson_id: int
    message: str


@dataclass(frozen=True)
class SettleResult:
    """Lessons that earned minutes, those minutes, and lessons counted without any."""

    lessons: int = 0
    minutes: int = 0
    warnings: tuple[CreditWarning, ...] = ()


async def settle_past_lessons(
    db: AsyncSession, organization_id: int, year: models.SchedulerSchoolYear, now_utc: datetime
) -> SettleResult:
    """Credit every past lesson of the active timetable that nobody records or disputes."""
    await lock_school_year_state(db, organization_id, year.id)
    logs_enabled, _ = await lesson_switches(db, organization_id)
    if logs_enabled or await _generation_active(db, organization_id, year.id):
        return SettleResult()
    version_id = await load_active_version_id(db, organization_id, year.id)
    if version_id is None:
        return SettleResult()
    candidates = [
        (lesson, log)
        for lesson, log in await _past_lessons(db, organization_id, version_id, now_utc)
        if counts_automatically(
            logs_enabled=logs_enabled,
            now_utc=now_utc,
            ends_at=lesson.ends_at,
            log_status=log.status if log is not None else None,
        )
    ]
    if not candidates:
        return SettleResult()
    by_assignment: dict[int, list[tuple[SchedulerLessonV1, SchedulerLessonLogV1 | None]]] = (
        defaultdict(list)
    )
    for lesson, log in candidates:
        by_assignment[lesson.assignment_id].append((lesson, log))
    assignment_ids = sorted(by_assignment)
    planning, executed = await load_planning_requirements(db, organization_id, assignment_ids)
    batch = _Batch(
        organization_id,
        year.id,
        now_utc,
        slices=await _slices_by_lesson(db, organization_id, version_id, now_utc),
        memberships=await _membership_by_teacher(db, organization_id),
        copies=await _lesson_copies(db, organization_id, year.id, assignment_ids, now_utc),
        planning=planning,
        executed=executed,
        late=await load_late_room(db, organization_id, assignment_ids),
    )
    class_subject = await _class_subject_of(db, organization_id, assignment_ids)

    lessons = minutes = 0
    warnings: list[CreditWarning] = []
    for position, assignment_id in enumerate(assignment_ids):
        rows = sorted(by_assignment[assignment_id], key=lambda row: (row[0].ends_at, row[0].id))
        lesson_ids = [lesson.id for lesson, _ in rows]
        try:
            async with db.begin_nested():
                outcome = await _settle_assignment(db, batch, assignment_id, rows)
        except ValueError:
            logger.warning(
                "planned_credit_failed",
                organization_id=organization_id,
                assignment_id=assignment_id,
            )
            warnings.extend(
                CreditWarning(lesson_id, CREDIT_FAILED_WARNING) for lesson_id in lesson_ids
            )
            continue
        lessons += outcome.lessons
        minutes += outcome.minutes
        warnings.extend(outcome.warnings)
        later = [
            other
            for other in assignment_ids[position + 1 :]
            if class_subject[other] == class_subject[assignment_id]
        ]
        if later and outcome.minutes:
            await batch.reload(db, later)
    await db.flush()
    return SettleResult(lessons, minutes, tuple(warnings))


@dataclass
class _Batch:
    """What one settlement reads once and its assignments share."""

    organization_id: int
    year_id: int
    now_utc: datetime
    slices: dict[int, list[ModuleCredit]]
    memberships: dict[int, int]
    copies: dict[int, tuple[int, ...]]
    planning: dict[int, tuple[ModuleRequirement, ...]]
    executed: dict[int, dict[int, int]]
    late: dict[int, dict[int, int]]

    async def reload(self, db: AsyncSession, assignment_ids: list[int]) -> None:
        """Assignments of one class subject share module room, so it is read again."""
        planning, executed = await load_planning_requirements(
            db, self.organization_id, assignment_ids
        )
        late = await load_late_room(db, self.organization_id, assignment_ids)
        for assignment_id in assignment_ids:
            self.planning.pop(assignment_id, None)
            self.executed.pop(assignment_id, None)
            self.late.pop(assignment_id, None)
        self.planning.update(planning)
        self.executed.update(executed)
        self.late.update(late)


async def _settle_assignment(
    db: AsyncSession,
    batch: _Batch,
    assignment_id: int,
    rows: list[tuple[SchedulerLessonV1, SchedulerLessonLogV1 | None]],
) -> SettleResult:
    """Credit and log the candidate lessons of one assignment, oldest first."""
    organization_id = batch.organization_id
    history = await load_execution_entries(db, organization_id, assignment_id)
    net, last_revision = _origin_totals(history)
    completed = dict(batch.executed.get(assignment_id, {}))
    room = dict(batch.late.get(assignment_id, {}))
    entries: list[ExecutionEntry] = []
    lessons = minutes = 0
    warnings: list[CreditWarning] = []
    for lesson, log in rows:
        origins = [
            LESSON_LOG_ORIGIN.format(lesson_id=copy)
            for copy in batch.copies.get(lesson.id, (lesson.id,))
        ]
        author_id = batch.memberships[lesson.teacher_id]
        revision = max(
            log.revision if log is not None else 0,
            *(last_revision.get(origin, 0) for origin in origins),
        )
        revision += 1
        if any(net.get(origin, 0) > 0 for origin in origins):
            # An earlier copy of this lesson is already credited: close it, count nothing.
            _complete_log(db, organization_id, lesson, log, author_id, revision, batch.now_utc)
            continue
        credits = credits_that_fit(
            batch.planning.get(assignment_id, ()),
            completed,
            tuple(batch.slices.get(lesson.id, ())),
            room,
        )
        if credits:
            entries.append(
                ExecutionEntry(
                    origins[0],
                    revision,
                    author_id,
                    AUTOMATIC_COUNT_REASON,
                    credits,
                    recorded_at=batch.now_utc,
                )
            )
            for credit in credits:
                completed[credit.module_id] = completed.get(credit.module_id, 0) + credit.minutes
                if credit.module_id in room:
                    room[credit.module_id] -= credit.minutes
            lessons += 1
            minutes += sum(credit.minutes for credit in credits)
        else:
            warnings.append(CreditWarning(lesson.id, NO_ROOM_WARNING))
        _complete_log(db, organization_id, lesson, log, author_id, revision, batch.now_utc)
    if entries:
        await record_executions(
            db,
            organization_id,
            batch.year_id,
            assignment_id,
            entries,
            planning_relevant=False,
            bump_revisions=False,
        )
    await db.flush()
    return SettleResult(lessons, minutes, tuple(warnings))


async def _class_subject_of(
    db: AsyncSession, organization_id: int, assignment_ids: list[int]
) -> dict[int, tuple[int, int]]:
    rows = await db.execute(
        select(
            CurricularAssignment.id, CurricularAssignment.class_id, CurricularAssignment.subject_id
        ).where(
            CurricularAssignment.organization_id == organization_id,
            CurricularAssignment.id.in_(assignment_ids),
        )
    )
    return {assignment_id: (class_id, subject_id) for assignment_id, class_id, subject_id in rows}


async def _generation_active(db: AsyncSession, organization_id: int, school_year_id: int) -> bool:
    """W09: a queued or running generation reads a snapshot, so the ledger stays still."""
    return (
        await db.scalar(
            select(SchedulerJobV1.id)
            .where(
                SchedulerJobV1.organization_id == organization_id,
                SchedulerJobV1.school_year_id == school_year_id,
                SchedulerJobV1.status.in_(JOB_ACTIVE_STATUSES),
            )
            .limit(1)
        )
    ) is not None


async def _past_lessons(
    db: AsyncSession, organization_id: int, version_id: int, now_utc: datetime
) -> list[tuple[SchedulerLessonV1, SchedulerLessonLogV1 | None]]:
    rows = await db.execute(
        select(SchedulerLessonV1, SchedulerLessonLogV1)
        .outerjoin(SchedulerLessonLogV1, SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id)
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.version_id == version_id,
            SchedulerLessonV1.ends_at <= now_utc,
            SchedulerLessonLogV1.id.is_(None)
            | (
                (SchedulerLessonLogV1.status == "REJECTED")
                & SchedulerLessonLogV1.withdrawn_at.is_(None)
            ),
        )
        .execution_options(populate_existing=True)
    )
    return [(lesson, log) for lesson, log in rows.all()]


async def _slices_by_lesson(
    db: AsyncSession, organization_id: int, version_id: int, now_utc: datetime
) -> dict[int, list[ModuleCredit]]:
    rows = await db.execute(
        select(
            SchedulerLessonSliceV1.lesson_id,
            SchedulerLessonSliceV1.module_id,
            SchedulerLessonSliceV1.minutes,
        )
        .join(SchedulerLessonV1, SchedulerLessonV1.id == SchedulerLessonSliceV1.lesson_id)
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.version_id == version_id,
            SchedulerLessonV1.ends_at <= now_utc,
        )
        .order_by(SchedulerLessonSliceV1.lesson_id, SchedulerLessonSliceV1.offset_minutes)
    )
    slices: dict[int, list[ModuleCredit]] = defaultdict(list)
    for lesson_id, module_id, minutes in rows.all():
        slices[lesson_id].append(ModuleCredit(module_id, minutes))
    return slices


async def _membership_by_teacher(db: AsyncSession, organization_id: int) -> dict[int, int]:
    rows = await db.execute(
        select(models.Teacher.id, models.Teacher.organization_membership_id).where(
            models.Teacher.organization_id == organization_id
        )
    )
    return dict(rows.all())


async def _lesson_copies(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    assignment_ids: list[int],
    now_utc: datetime,
) -> dict[int, tuple[int, ...]]:
    """Every copy of a lesson across versions, the lesson itself first.

    Publication copies a lesson and its log; the ledger keeps the first copy's id.
    Consumed lessons keep assignment and instants, so those identify a copy. A lesson
    moved by an update takes any leftover lesson as ``source_lesson_id``, so that link
    says nothing about identity.
    """
    rows = (
        await db.execute(
            select(
                SchedulerLessonV1.id,
                SchedulerLessonV1.assignment_id,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.ends_at,
            ).where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.school_year_id == school_year_id,
                SchedulerLessonV1.assignment_id.in_(assignment_ids),
                SchedulerLessonV1.ends_at <= now_utc,
            )
        )
    ).all()
    groups: dict[tuple, list[int]] = defaultdict(list)
    for lesson_id, assignment_id, starts_at, ends_at in rows:
        groups[(assignment_id, starts_at, ends_at)].append(lesson_id)
    return {
        lesson_id: (lesson_id, *(other for other in group if other != lesson_id))
        for group in groups.values()
        for lesson_id in group
    }


def _origin_totals(
    history: tuple[ExecutionEntry, ...],
) -> tuple[dict[str, int], dict[str, int]]:
    """Net credited minutes and highest revision of each origin in an assignment's ledger."""
    net: dict[str, int] = defaultdict(int)
    last_revision: dict[str, int] = defaultdict(int)
    for entry in history:
        net[entry.origin] += sum(credit.minutes for credit in entry.credits)
        last_revision[entry.origin] = max(last_revision[entry.origin], entry.revision)
    return net, last_revision


def _complete_log(
    db: AsyncSession,
    organization_id: int,
    lesson: SchedulerLessonV1,
    log: SchedulerLessonLogV1 | None,
    author_id: int,
    revision: int,
    now_utc: datetime,
) -> None:
    if log is None:
        db.add(
            SchedulerLessonLogV1(
                organization_id=organization_id,
                school_year_id=lesson.school_year_id,
                lesson_id=lesson.id,
                status="COMPLETED",
                summary=AUTOMATIC_COUNT_REASON,
                revision=revision,
                logged_by_membership_id=author_id,
                logged_at=now_utc,
                created_at=now_utc,
                updated_at=now_utc,
                counted_automatically=True,
            )
        )
        return
    log.status = "COMPLETED"
    log.summary = log.summary or AUTOMATIC_COUNT_REASON
    log.revision = revision
    log.logged_by_membership_id = author_id
    log.logged_at = now_utc
    log.updated_at = now_utc
    log.counted_automatically = True
    log.reviewed_at = None
    log.reviewed_by_membership_id = None
    log.rejection_reason = None
