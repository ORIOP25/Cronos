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
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit, frontier_credit
from app.scheduler.domain.planned_credit import (
    counts_automatically,
    credits_that_fit,
    substitution_counts_automatically,
)
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.infrastructure.models import (
    JOB_ACTIVE_STATUSES,
    CurricularAssignment,
    CurricularExecution,
    CurricularExecutionCredit,
    SchedulerJobV1,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
)
from app.scheduler.infrastructure.operations import (
    LESSON_LOG_ORIGIN,
    SUBSTITUTION_ORIGIN,
    joint_substitute_blocks,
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
NO_ROOM_SUBSTITUTION_WARNING = (
    "Substituição contada sem horas: a disciplina substituta já não tem horas por dar."
)
NO_MODULES_SUBSTITUTION_WARNING = (
    "Substituição não contada: a disciplina substituta não tem módulos definidos."
)
SUBSTITUTION_FAILED_WARNING = "Substituição não contada: não foi possível registar as horas."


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
        return await settle_past_substitutions(db, organization_id, year, now_utc)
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
        except (ValueError, IntegrityError):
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
    substitutions = await settle_past_substitutions(db, organization_id, year, now_utc)
    return SettleResult(
        lessons + substitutions.lessons,
        minutes + substitutions.minutes,
        (*warnings, *substitutions.warnings),
    )


async def settle_past_substitutions(
    db: AsyncSession, organization_id: int, year: models.SchedulerSchoolYear, now_utc: datetime
) -> SettleResult:
    """Credit the substitute subject of every planned substitution whose hour has passed (F1-R27).

    The caller holds the school-year lock and has checked that logs are off. Each
    lesson settles in a savepoint, one after the other, so a failure skips only that
    lesson and no room is spent twice.
    """
    pending = await _past_substitution_lessons(db, organization_id, year.id, now_utc)
    memberships = await _membership_by_teacher(db, organization_id)
    result = SettleResult()
    for lesson in pending:
        try:
            async with db.begin_nested():
                counted = await _settle_substitution(
                    db, organization_id, year.id, lesson, memberships, now_utc
                )
        except (ValueError, IntegrityError):
            logger.warning(
                "planned_substitution_failed",
                organization_id=organization_id,
                lesson_id=lesson.id,
            )
            counted = SettleResult(
                warnings=(CreditWarning(lesson.id, SUBSTITUTION_FAILED_WARNING),)
            )
        result = SettleResult(
            result.lessons + counted.lessons,
            result.minutes + counted.minutes,
            (*result.warnings, *counted.warnings),
        )
    await db.flush()
    return result


async def _past_substitution_lessons(
    db: AsyncSession, organization_id: int, school_year_id: int, now_utc: datetime
) -> list[SchedulerLessonV1]:
    """One lesson per planned substitution that is still waiting for its log, oldest first."""
    rows = await db.execute(
        select(SchedulerLessonV1)
        .join(SchedulerLessonLogV1, SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id)
        .join(
            models.OperationalScheduleBlock,
            models.OperationalScheduleBlock.source_v1_lesson_log_id == SchedulerLessonLogV1.id,
        )
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.school_year_id == school_year_id,
            SchedulerLessonV1.ends_at <= now_utc,
            SchedulerLessonLogV1.withdrawn_at.is_(None),
            SchedulerLessonLogV1.decision == "SUBSTITUTED",
            models.OperationalScheduleBlock.organization_id == organization_id,
            models.OperationalScheduleBlock.origin_kind == models.OperationalBlockOrigin.V1,
            models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
            models.OperationalScheduleBlock.execution_status
            == models.OperationalBlockExecutionStatus.PENDING_LOG,
            models.OperationalScheduleBlock.substitute_curricular_assignment_id.is_not(None),
        )
        .order_by(SchedulerLessonV1.ends_at, SchedulerLessonV1.id)
    )
    return list({lesson.id: lesson for lesson in rows.scalars()}.values())


async def _settle_substitution(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    lesson: SchedulerLessonV1,
    memberships: dict[int, int],
    now_utc: datetime,
) -> SettleResult:
    """Count the substitute lesson of one absent lesson, or of its whole joint group."""
    blocks = await joint_substitute_blocks(db, organization_id, lesson)
    existing = {
        row.operational_block_id: row
        for row in await db.scalars(
            select(models.LessonLog)
            .where(models.LessonLog.operational_block_id.in_([block.id for block in blocks]))
            .execution_options(populate_existing=True)
        )
    }
    if not blocks or not all(
        block.execution_status == models.OperationalBlockExecutionStatus.PENDING_LOG
        and substitution_counts_automatically(
            logs_enabled=False,
            now_utc=now_utc,
            ends_at=lesson.ends_at,
            log_status=existing[block.id].status.value if block.id in existing else None,
        )
        for block in blocks
    ):
        return SettleResult()
    lesson_ids = dict(
        (
            await db.execute(
                select(SchedulerLessonLogV1.id, SchedulerLessonLogV1.lesson_id).where(
                    SchedulerLessonLogV1.id.in_([row.source_v1_lesson_log_id for row in blocks])
                )
            )
        ).all()
    )
    credits, no_credit_warning = await _substitution_credits(db, organization_id, blocks, lesson)
    lessons = minutes = 0
    warnings: list[CreditWarning] = []
    for block in blocks:
        author_id = memberships.get(block.teacher_id) or block.created_by_membership_id
        if credits and await _credit_substitution(
            db, organization_id, school_year_id, block, credits, author_id, now_utc
        ):
            lessons += 1
            minutes += sum(credit.minutes for credit in credits)
        elif not credits:
            warnings.append(
                CreditWarning(lesson_ids[block.source_v1_lesson_log_id], no_credit_warning)
            )
        block.execution_status = models.OperationalBlockExecutionStatus.COMPLETED
        _complete_block_log(db, organization_id, block, existing.get(block.id), author_id, now_utc)
    await db.flush()
    return SettleResult(lessons, minutes, tuple(warnings))


async def _substitution_credits(
    db: AsyncSession,
    organization_id: int,
    blocks: list[models.OperationalScheduleBlock],
    lesson: SchedulerLessonV1,
) -> tuple[tuple[ModuleCredit, ...], str]:
    """What the substitute subject can still take of the lesson, and why nothing if empty.

    Only the settlement credits a part: a hand-made substitution still refuses a lesson
    that does not fit (W11). The module the lesson was planned for counts while its class
    has hours left, even if the module moved to another teacher since (W07).
    """
    ids = [block.substitute_curricular_assignment_id for block in blocks]
    planning, executed = await load_planning_requirements(db, organization_id, ids)
    late = await load_late_room(db, organization_id, ids)
    modules = next((planning[i] for i in ids if planning.get(i)), ())
    progress = {
        module.module_id: max(executed.get(i, {}).get(module.module_id, 0) for i in ids)
        for module in modules
    }
    shared_late = set.intersection(*(set(late.get(i, {})) for i in ids))
    late_room = {module_id: min(late[i][module_id] for i in ids) for module_id in shared_late}
    module_id = blocks[0].module_id
    if module_id is not None:
        credits = credits_that_fit(
            modules, progress, (ModuleCredit(module_id, lesson.credit_minutes),), late_room
        )
    else:
        free = sum(max(0, m.required_minutes - progress[m.module_id]) for m in modules)
        minutes = min(lesson.credit_minutes, free)
        credits = frontier_credit(modules, progress, minutes) if minutes > 0 else ()
    if credits:
        return credits, ""
    if not modules and not late_room:
        return (), NO_MODULES_SUBSTITUTION_WARNING
    return (), NO_ROOM_SUBSTITUTION_WARNING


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


async def _credit_substitution(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    block: models.OperationalScheduleBlock,
    credits: tuple[ModuleCredit, ...],
    author_id: int | None,
    now_utc: datetime,
) -> bool:
    """Write the substitute's credit once; ``False`` when the origin already holds it."""
    assignment_id = block.substitute_curricular_assignment_id
    origin = SUBSTITUTION_ORIGIN.format(
        occurrence_id=block.source_v1_lesson_log_id, teacher_id=block.teacher_id
    )
    net, last_revision = await _origin_net_and_revision(db, organization_id, origin)
    if net > 0:
        return False
    await record_executions(
        db,
        organization_id,
        school_year_id,
        assignment_id,
        [
            ExecutionEntry(
                origin,
                last_revision + 1,
                author_id,
                AUTOMATIC_COUNT_REASON,
                credits,
                recorded_at=now_utc,
            )
        ],
        planning_relevant=False,
        bump_revisions=False,
    )
    return True


async def _origin_net_and_revision(
    db: AsyncSession, organization_id: int, origin: str
) -> tuple[int, int]:
    """Net minutes and highest revision of one origin over the whole school (unique per origin)."""
    revision = await db.scalar(
        select(func.max(CurricularExecution.revision)).where(
            CurricularExecution.organization_id == organization_id,
            CurricularExecution.origin == origin,
        )
    )
    net = await db.scalar(
        select(func.coalesce(func.sum(CurricularExecutionCredit.delta_minutes), 0))
        .join(CurricularExecution, CurricularExecution.id == CurricularExecutionCredit.execution_id)
        .where(
            CurricularExecution.organization_id == organization_id,
            CurricularExecution.origin == origin,
        )
    )
    return int(net), int(revision or 0)


def _complete_block_log(
    db: AsyncSession,
    organization_id: int,
    block: models.OperationalScheduleBlock,
    log: models.LessonLog | None,
    author_id: int | None,
    now_utc: datetime,
) -> None:
    if log is None:
        db.add(
            models.LessonLog(
                organization_id=organization_id,
                operational_block_id=block.id,
                status=models.LessonLogStatus.COMPLETED,
                summary=AUTOMATIC_COUNT_REASON,
                logged_by_membership_id=author_id,
                logged_at=now_utc,
                version=1,
                counted_automatically=True,
            )
        )
        return
    log.version = int(log.version or 1) + 1
    log.status = models.LessonLogStatus.COMPLETED
    log.summary = AUTOMATIC_COUNT_REASON
    log.logged_by_membership_id = author_id
    log.logged_at = now_utc
    log.counted_automatically = True
    log.reviewed_at = None
    log.reviewed_by_membership_id = None
    log.rejection_reason = None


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
                SchedulerLessonLogV1.status.in_(("REJECTED", "REVOKED"))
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
    log.decision = None
    log.decided_at = None
    log.decided_by_membership_id = None
    log.summary = log.summary or AUTOMATIC_COUNT_REASON
    log.revision = revision
    log.logged_by_membership_id = author_id
    log.logged_at = now_utc
    log.updated_at = now_utc
    log.counted_automatically = True
    log.reviewed_at = None
    log.reviewed_by_membership_id = None
    log.rejection_reason = None
