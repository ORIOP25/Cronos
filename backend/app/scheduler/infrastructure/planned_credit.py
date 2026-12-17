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

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.domain.planned_credit import counts_automatically, credits_that_fit
from app.scheduler.infrastructure.models import (
    JOB_ACTIVE_STATUSES,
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
    slices = await _slices_by_lesson(db, organization_id, version_id, now_utc)
    memberships = await _membership_by_teacher(db, organization_id)
    planning, executed = await load_planning_requirements(db, organization_id, assignment_ids)
    late = await load_late_room(db, organization_id, assignment_ids)
    siblings = await _lesson_copies(db, organization_id, year.id, assignment_ids)

    lessons = minutes = 0
    warnings: list[CreditWarning] = []
    for assignment_id in assignment_ids:
        history = await load_execution_entries(db, organization_id, assignment_id)
        net, last_revision = _origin_totals(history)
        completed = dict(executed.get(assignment_id, {}))
        room = dict(late.get(assignment_id, {}))
        entries: list[ExecutionEntry] = []
        for lesson, log in sorted(
            by_assignment[assignment_id], key=lambda row: (row[0].ends_at, row[0].id)
        ):
            origins = [
                LESSON_LOG_ORIGIN.format(lesson_id=copy)
                for copy in siblings.get(lesson.id, (lesson.id,))
            ]
            if any(net.get(origin, 0) > 0 for origin in origins):
                continue
            lesson_slices = tuple(slices.get(lesson.id, ()))
            credits = credits_that_fit(
                planning.get(assignment_id, ()), completed, lesson_slices, room
            )
            author_id = memberships[lesson.teacher_id]
            revision = max(
                log.revision if log is not None else 0,
                *(last_revision.get(origin, 0) for origin in origins),
            )
            revision += 1
            if credits:
                entries.append(
                    ExecutionEntry(
                        origins[0],
                        revision,
                        author_id,
                        AUTOMATIC_COUNT_REASON,
                        credits,
                        recorded_at=now_utc,
                    )
                )
                for credit in credits:
                    completed[credit.module_id] = (
                        completed.get(credit.module_id, 0) + credit.minutes
                    )
                    if credit.module_id in room:
                        room[credit.module_id] -= credit.minutes
                lessons += 1
                minutes += sum(credit.minutes for credit in credits)
            else:
                warnings.append(CreditWarning(lesson.id, NO_ROOM_WARNING))
            _complete_log(db, organization_id, lesson, log, author_id, revision, now_utc)
        if entries:
            await record_executions(
                db,
                organization_id,
                year.id,
                assignment_id,
                entries,
                planning_relevant=False,
                bump_revisions=False,
            )
    await db.flush()
    return SettleResult(lessons, minutes, tuple(warnings))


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
    db: AsyncSession, organization_id: int, school_year_id: int, assignment_ids: list[int]
) -> dict[int, tuple[int, ...]]:
    """Every copy of a lesson across versions, the lesson itself first.

    Publication copies a lesson and its log; the ledger keeps the first copy's id.
    Copies share assignment, stable key and instants, or link through ``source_lesson_id``
    (the same rule as ``lesson_lineage_ids``, for all lessons at once).
    """
    rows = (
        await db.execute(
            select(
                SchedulerLessonV1.id,
                SchedulerLessonV1.source_lesson_id,
                SchedulerLessonV1.assignment_id,
                SchedulerLessonV1.stable_key,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.ends_at,
            ).where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.school_year_id == school_year_id,
                SchedulerLessonV1.assignment_id.in_(assignment_ids),
            )
        )
    ).all()
    parent = {row.id: row.id for row in rows}

    def root(lesson_id: int) -> int:
        while parent[lesson_id] != lesson_id:
            parent[lesson_id] = parent[parent[lesson_id]]
            lesson_id = parent[lesson_id]
        return lesson_id

    first_by_identity: dict[tuple, int] = {}
    for row in rows:
        identity = (row.assignment_id, row.stable_key, row.starts_at, row.ends_at)
        parent[root(row.id)] = root(first_by_identity.setdefault(identity, row.id))
        if row.source_lesson_id in parent:
            parent[root(row.id)] = root(row.source_lesson_id)
    groups: dict[int, list[int]] = defaultdict(list)
    for row in rows:
        groups[root(row.id)].append(row.id)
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
    log.summary = AUTOMATIC_COUNT_REASON
    log.revision = revision
    log.logged_by_membership_id = author_id
    log.logged_at = now_utc
    log.updated_at = now_utc
    log.counted_automatically = True
    log.reviewed_at = None
    log.reviewed_by_membership_id = None
    log.rejection_reason = None
