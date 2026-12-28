"""Count the past lessons of a school that keeps no lesson logs (F1-D26).

``settle_past_lessons`` is the one function that credits past lessons on its own. It
writes the same ledger origin, slices and COMPLETED log a teacher's record would, so
every reader sees an ordinary given lesson, flagged ``counted_automatically``. It reads
per assignment and per school, never per lesson, and it is idempotent: a counted lesson
holds a COMPLETED log and is not a candidate again.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.scheduler.domain.demand import (
    ExecutionEntry,
    ModuleCredit,
    frontier_credit,
    joint_progress,
)
from app.scheduler.domain.planned_credit import (
    HandSetHours,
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
    substitution_left_to_add,
)
from app.scheduler.infrastructure.progress import (
    load_active_version_id,
    load_execution_entries_by_assignment,
    load_hand_set_hours,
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
    if logs_enabled or await has_active_generation(db, organization_id, year.id):
        return SettleResult()
    version_id = await load_active_version_id(db, organization_id, year.id)
    if version_id is None:
        return SettleResult()
    candidates = await _candidate_lessons(db, organization_id, version_id, now_utc)
    if not candidates:
        return await settle_past_substitutions(db, organization_id, year, now_utc)
    by_assignment, assignment_ids, batch, class_subject = await _load_settlement_batch(
        db, organization_id, year.id, version_id, now_utc, candidates
    )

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


async def count_unsettled_past_lessons(
    db: AsyncSession, organization_id: int, year: models.SchedulerSchoolYear, now_utc: datetime
) -> schemas.LessonCreditConfirmation:
    """Count past lessons and substitutions that would earn credit if logs were turned off now."""
    version_id = await load_active_version_id(db, organization_id, year.id)
    if version_id is None:
        return schemas.LessonCreditConfirmation(lessons=0, minutes=0)
    candidates = await _candidate_lessons(db, organization_id, version_id, now_utc)
    lessons = minutes = 0
    regular_deltas: dict[tuple[int, int], dict[int, int]] = defaultdict(lambda: defaultdict(int))
    if candidates:
        by_assignment, assignment_ids, batch, class_subject = await _load_settlement_batch(
            db, organization_id, year.id, version_id, now_utc, candidates
        )
        for position, assignment_id in enumerate(assignment_ids):
            rows = sorted(by_assignment[assignment_id], key=lambda row: (row[0].ends_at, row[0].id))
            history = batch.histories.get(assignment_id, ())
            plan = _plan_assignment(batch, assignment_id, rows, history)
            lessons += plan.lessons
            minutes += plan.minutes
            for module_id, mins in plan.credit_deltas.items():
                regular_deltas[class_subject[assignment_id]][module_id] += mins
            later = [
                other
                for other in assignment_ids[position + 1 :]
                if class_subject[other] == class_subject[assignment_id]
            ]
            if later and plan.credit_deltas:
                batch.consume_in_memory(later, plan.credit_deltas)
    sub_lessons, sub_minutes = await _count_unsettled_substitutions(
        db, organization_id, year.id, now_utc, regular_deltas=regular_deltas
    )
    return schemas.LessonCreditConfirmation(
        lessons=lessons + sub_lessons,
        minutes=minutes + sub_minutes,
    )


async def _candidate_lessons(
    db: AsyncSession, organization_id: int, version_id: int, now_utc: datetime
) -> list[tuple[SchedulerLessonV1, SchedulerLessonLogV1 | None]]:
    return [
        (lesson, log)
        for lesson, log in await _past_lessons(db, organization_id, version_id, now_utc)
        if counts_automatically(
            logs_enabled=False,
            now_utc=now_utc,
            ends_at=lesson.ends_at,
            log_status=log.status if log is not None else None,
        )
    ]


async def _load_settlement_batch(
    db: AsyncSession,
    organization_id: int,
    year_id: int,
    version_id: int,
    now_utc: datetime,
    candidates: list[tuple[SchedulerLessonV1, SchedulerLessonLogV1 | None]],
) -> tuple[
    dict[int, list[tuple[SchedulerLessonV1, SchedulerLessonLogV1 | None]]],
    list[int],
    _Batch,
    dict[int, tuple[int, int]],
]:
    by_assignment: dict[int, list[tuple[SchedulerLessonV1, SchedulerLessonLogV1 | None]]] = (
        defaultdict(list)
    )
    for lesson, log in candidates:
        by_assignment[lesson.assignment_id].append((lesson, log))
    assignment_ids = sorted(by_assignment)
    planning, executed = await load_planning_requirements(db, organization_id, assignment_ids)
    class_subject = await _class_subject_of(db, organization_id, assignment_ids)
    batch = _Batch(
        organization_id,
        year_id,
        now_utc,
        slices=await _slices_by_lesson(db, organization_id, version_id, now_utc),
        memberships=await _membership_by_teacher(db, organization_id),
        copies=await _lesson_copies(db, organization_id, year_id, assignment_ids, now_utc),
        planning=planning,
        executed=executed,
        late=await load_late_room(db, organization_id, assignment_ids),
        histories=await load_execution_entries_by_assignment(db, organization_id, assignment_ids),
        hand_set=await load_hand_set_hours(db, organization_id, year_id),
        class_subject=class_subject,
    )
    return by_assignment, assignment_ids, batch, class_subject


async def settle_past_substitutions(
    db: AsyncSession, organization_id: int, year: models.SchedulerSchoolYear, now_utc: datetime
) -> SettleResult:
    """Credit the substitute subject of every planned substitution whose hour has passed (F1-R27).

    The caller holds the school-year lock and has checked that logs are off. Each
    lesson settles in a savepoint, one after the other, so a failure skips only that
    lesson and no room is spent twice.
    """
    pending = await _past_substitution_lessons(db, organization_id, year.id, now_utc)
    if not pending:
        return SettleResult()
    memberships = await _membership_by_teacher(db, organization_id)
    origin_totals = await _substitution_origin_totals(db, organization_id)
    hand_set = await load_hand_set_hours(db, organization_id, year.id)
    result = SettleResult()
    for lesson in pending:
        try:
            async with db.begin_nested():
                counted, written = await _settle_substitution(
                    db,
                    organization_id,
                    year.id,
                    lesson,
                    memberships,
                    now_utc,
                    origin_totals,
                    hand_set,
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
        else:
            origin_totals.update(written)
        result = SettleResult(
            result.lessons + counted.lessons,
            result.minutes + counted.minutes,
            (*result.warnings, *counted.warnings),
        )
    await db.flush()
    return result


async def _count_unsettled_substitutions(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    now_utc: datetime,
    *,
    regular_deltas: Mapping[tuple[int, int], Mapping[int, int]] | None = None,
) -> tuple[int, int]:
    pending = await _past_substitution_lessons(db, organization_id, school_year_id, now_utc)
    if not pending:
        return 0, 0
    origin_totals = await _substitution_origin_totals(db, organization_id)
    hand_set = await load_hand_set_hours(db, organization_id, school_year_id)
    pending_blocks = [
        await joint_substitute_blocks(db, organization_id, lesson, for_update=False)
        for lesson in pending
    ]
    sub_aids = sorted(
        {block.substitute_curricular_assignment_id for blocks in pending_blocks for block in blocks}
    )
    class_subject = await _class_subject_of(db, organization_id, sub_aids) if sub_aids else {}
    aids_by_key: dict[tuple[int, int], list[int]] = defaultdict(list)
    for aid, key in class_subject.items():
        aids_by_key[key].append(aid)
    extra_executed: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    if regular_deltas:
        for aid, key in class_subject.items():
            for module_id, mins in regular_deltas.get(key, {}).items():
                extra_executed[aid][module_id] += mins
    lessons = minutes = 0
    for lesson, blocks in zip(pending, pending_blocks, strict=True):
        existing = await _existing_block_logs(db, blocks)
        if not _substitution_blocks_countable(blocks, existing, lesson, now_utc):
            continue
        credits_by_block, _ = await _substitution_credits(
            db, organization_id, blocks, lesson, hand_set, extra_executed=extra_executed
        )
        for block in blocks:
            credits = credits_by_block[block.id]
            if not credits:
                continue
            block_minutes = sum(credit.minutes for credit in credits)
            origin = SUBSTITUTION_ORIGIN.format(
                occurrence_id=block.source_v1_lesson_log_id, teacher_id=block.teacher_id
            )
            net, last_revision = origin_totals.get(origin, (0, 0))
            if net > 0:
                continue
            lessons += 1
            minutes += block_minutes
            origin_totals[origin] = (block_minutes, last_revision + 1)
            sub_aid = block.substitute_curricular_assignment_id
            key = class_subject.get(sub_aid)
            siblings = aids_by_key[key] if key is not None else (sub_aid,)
            for credit in credits:
                for target_aid in siblings:
                    extra_executed[target_aid][credit.module_id] += credit.minutes
    return lessons, minutes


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


async def _existing_block_logs(
    db: AsyncSession, blocks: list[models.OperationalScheduleBlock]
) -> dict[int, models.LessonLog]:
    if not blocks:
        return {}
    return {
        row.operational_block_id: row
        for row in await db.scalars(
            select(models.LessonLog)
            .where(models.LessonLog.operational_block_id.in_([block.id for block in blocks]))
            .execution_options(populate_existing=True)
        )
    }


def _substitution_blocks_countable(
    blocks: list[models.OperationalScheduleBlock],
    existing: dict[int, models.LessonLog],
    lesson: SchedulerLessonV1,
    now_utc: datetime,
) -> bool:
    return bool(blocks) and all(
        block.execution_status == models.OperationalBlockExecutionStatus.PENDING_LOG
        and substitution_counts_automatically(
            logs_enabled=False,
            now_utc=now_utc,
            ends_at=lesson.ends_at,
            log_status=existing[block.id].status.value if block.id in existing else None,
        )
        for block in blocks
    )


async def _settle_substitution(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    lesson: SchedulerLessonV1,
    memberships: dict[int, int],
    now_utc: datetime,
    origin_totals: dict[str, tuple[int, int]],
    hand_set: HandSetHours,
) -> tuple[SettleResult, dict[str, tuple[int, int]]]:
    """Count the substitute lesson of one absent lesson, or of its whole joint group."""
    blocks = await joint_substitute_blocks(db, organization_id, lesson)
    existing = await _existing_block_logs(db, blocks)
    if not _substitution_blocks_countable(blocks, existing, lesson, now_utc):
        return SettleResult(), {}
    lesson_ids = dict(
        (
            await db.execute(
                select(SchedulerLessonLogV1.id, SchedulerLessonLogV1.lesson_id).where(
                    SchedulerLessonLogV1.id.in_([row.source_v1_lesson_log_id for row in blocks])
                )
            )
        ).all()
    )
    credits_by_block, no_credit_warning = await _substitution_credits(
        db, organization_id, blocks, lesson, hand_set
    )
    lessons = minutes = 0
    warnings: list[CreditWarning] = []
    written: dict[str, tuple[int, int]] = {}
    for block in blocks:
        author_id = memberships.get(block.teacher_id) or block.created_by_membership_id
        credits = credits_by_block[block.id]
        if credits:
            wrote = await _credit_substitution(
                db,
                organization_id,
                school_year_id,
                block,
                credits,
                author_id,
                now_utc,
                origin_totals,
                written,
            )
            if wrote:
                lessons += 1
                minutes += sum(credit.minutes for credit in credits)
        elif substitution_left_to_add(hand_set, block, (), lesson.ends_at) is None:
            warnings.append(
                CreditWarning(lesson_ids[block.source_v1_lesson_log_id], no_credit_warning)
            )
        block.execution_status = models.OperationalBlockExecutionStatus.COMPLETED
        _complete_block_log(db, organization_id, block, existing.get(block.id), author_id, now_utc)
    await db.flush()
    return SettleResult(lessons, minutes, tuple(warnings)), written


async def _substitution_credits(
    db: AsyncSession,
    organization_id: int,
    blocks: list[models.OperationalScheduleBlock],
    lesson: SchedulerLessonV1,
    hand_set: HandSetHours,
    *,
    extra_executed: Mapping[int, Mapping[int, int]] | None = None,
) -> tuple[dict[int, tuple[ModuleCredit, ...]], str]:
    """What the substitute subject can still take of the lesson, by block, and why nothing.

    The module the lesson was planned for counts while its class has hours left, even if
    the module moved to another teacher since (W07). A class whose written total holds the
    lesson adds nothing and says nothing about the room of the other classes.
    """
    ids = [block.substitute_curricular_assignment_id for block in blocks]
    planning, executed = await load_planning_requirements(db, organization_id, ids)
    late = await load_late_room(db, organization_id, ids)
    if extra_executed:
        for assignment_id in ids:
            extras = extra_executed.get(assignment_id, {})
            if not extras:
                continue
            merged = dict(executed.get(assignment_id, {}))
            for module_id, mins in extras.items():
                merged[module_id] = merged.get(module_id, 0) + mins
            executed[assignment_id] = merged
            if assignment_id in late:
                late[assignment_id] = {
                    module_id: max(0, room - extras.get(module_id, 0))
                    for module_id, room in late[assignment_id].items()
                }
    modules = next((planning[i] for i in ids if planning.get(i)), ())
    module_id = blocks[0].module_id

    def fitting(ids: Sequence[int]) -> tuple[ModuleCredit, ...]:
        progress = joint_progress(
            [executed.get(i, {}) for i in ids], [module.module_id for module in modules]
        )
        if module_id is not None:
            planned = (ModuleCredit(module_id, lesson.credit_minutes),)
            return credits_that_fit(modules, progress, planned, late_room(ids))
        free = sum(max(0, m.required_minutes - progress[m.module_id]) for m in modules)
        minutes = min(lesson.credit_minutes, free)
        return frontier_credit(modules, progress, minutes) if minutes > 0 else ()

    def late_room(ids: Sequence[int]) -> dict[int, int]:
        shared = set.intersection(*(set(late.get(i, {})) for i in ids))
        return {row: min(late[i][row] for i in ids) for row in shared}

    credits: dict[int, tuple[ModuleCredit, ...]] = {}
    for block in blocks:
        own = block.substitute_curricular_assignment_id
        left = substitution_left_to_add(hand_set, block, fitting([own]), lesson.ends_at)
        if left is not None:
            credits[block.id] = credits_that_fit(
                modules, executed.get(own, {}), left, late_room([own])
            )
    counting = [block for block in blocks if block.id not in credits]
    if counting:
        shared = fitting([block.substitute_curricular_assignment_id for block in counting])
        credits.update({block.id: shared for block in counting})
    if not modules and not late_room(ids):
        return credits, NO_MODULES_SUBSTITUTION_WARNING
    return credits, NO_ROOM_SUBSTITUTION_WARNING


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
    histories: dict[int, tuple[ExecutionEntry, ...]]
    hand_set: HandSetHours
    class_subject: dict[int, tuple[int, int]]

    async def reload(self, db: AsyncSession, assignment_ids: list[int]) -> None:
        """Assignments of one class subject share module room, so it is read again."""
        planning, executed = await load_planning_requirements(
            db, self.organization_id, assignment_ids
        )
        late = await load_late_room(db, self.organization_id, assignment_ids)
        histories = await load_execution_entries_by_assignment(
            db, self.organization_id, assignment_ids
        )
        for assignment_id in assignment_ids:
            self.planning.pop(assignment_id, None)
            self.executed.pop(assignment_id, None)
            self.late.pop(assignment_id, None)
            self.histories.pop(assignment_id, None)
        self.planning.update(planning)
        self.executed.update(executed)
        self.late.update(late)
        self.histories.update(histories)

    def consume_in_memory(
        self, later_assignment_ids: list[int], credit_deltas: Mapping[int, int]
    ) -> None:
        """Reflect credits computed in dry-run across sibling assignments of one class subject."""
        for other in later_assignment_ids:
            if other in self.late:
                for module_id, mins in credit_deltas.items():
                    if module_id in self.late[other]:
                        self.late[other][module_id] = max(0, self.late[other][module_id] - mins)
            if other in self.planning:
                done = self.executed.get(other, {})
                updated_reqs = []
                for req in self.planning[other]:
                    mins = credit_deltas.get(req.module_id, 0)
                    if mins:
                        floor = done.get(req.module_id, 0)
                        updated_reqs.append(
                            replace(req, required_minutes=max(floor, req.required_minutes - mins))
                        )
                    else:
                        updated_reqs.append(req)
                self.planning[other] = tuple(updated_reqs)


@dataclass(frozen=True)
class _PlannedAssignment:
    log_updates: tuple[
        tuple[
            SchedulerLessonV1,
            SchedulerLessonLogV1 | None,
            int,
            int,
            tuple[ModuleCredit, ...] | None,
        ],
        ...,
    ]
    entries: tuple[ExecutionEntry, ...]
    lessons: int
    minutes: int
    warnings: tuple[CreditWarning, ...]
    credit_deltas: dict[int, int]


def _plan_assignment(
    batch: _Batch,
    assignment_id: int,
    rows: list[tuple[SchedulerLessonV1, SchedulerLessonLogV1 | None]],
    history: tuple[ExecutionEntry, ...],
) -> _PlannedAssignment:
    net, last_revision = _origin_totals(history)
    completed = dict(batch.executed.get(assignment_id, {}))
    room = dict(batch.late.get(assignment_id, {}))
    entries: list[ExecutionEntry] = []
    log_updates: list[
        tuple[
            SchedulerLessonV1,
            SchedulerLessonLogV1 | None,
            int,
            int,
            tuple[ModuleCredit, ...] | None,
        ]
    ] = []
    lessons = minutes = 0
    warnings: list[CreditWarning] = []
    credit_deltas: dict[int, int] = defaultdict(int)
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
        slices = tuple(batch.slices.get(lesson.id, ()))
        modules = batch.planning.get(assignment_id, ())
        left = batch.hand_set.lesson_left_to_add(
            batch.class_subject[assignment_id][0],
            modules,
            completed,
            slices,
            room,
            lesson.ends_at,
            lesson.stable_key,
        )
        if left == () or any(net.get(origin, 0) > 0 for origin in origins):
            log_updates.append((lesson, log, author_id, revision, None))
            continue
        credits = credits_that_fit(modules, completed, slices if left is None else left, room)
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
                credit_deltas[credit.module_id] += credit.minutes
            lessons += 1
            minutes += sum(credit.minutes for credit in credits)
        else:
            warnings.append(CreditWarning(lesson.id, NO_ROOM_WARNING))
        log_updates.append((lesson, log, author_id, revision, credits or None))
    return _PlannedAssignment(
        log_updates=tuple(log_updates),
        entries=tuple(entries),
        lessons=lessons,
        minutes=minutes,
        warnings=tuple(warnings),
        credit_deltas=dict(credit_deltas),
    )


async def _settle_assignment(
    db: AsyncSession,
    batch: _Batch,
    assignment_id: int,
    rows: list[tuple[SchedulerLessonV1, SchedulerLessonLogV1 | None]],
) -> SettleResult:
    """Credit and log the candidate lessons of one assignment, oldest first."""
    organization_id = batch.organization_id
    history = batch.histories.get(assignment_id, ())
    plan = _plan_assignment(batch, assignment_id, rows, history)
    for lesson, log, author_id, revision, _credits in plan.log_updates:
        _complete_log(db, organization_id, lesson, log, author_id, revision, batch.now_utc)
    if plan.entries:
        await record_executions(
            db,
            organization_id,
            batch.year_id,
            assignment_id,
            list(plan.entries),
            planning_relevant=False,
            bump_revisions=False,
        )
    await db.flush()
    return SettleResult(plan.lessons, plan.minutes, plan.warnings)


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
    origin_totals: dict[str, tuple[int, int]],
    written: dict[str, tuple[int, int]],
) -> bool:
    """Write the substitute's credit once; ``False`` when the origin already holds it."""
    assignment_id = block.substitute_curricular_assignment_id
    origin = SUBSTITUTION_ORIGIN.format(
        occurrence_id=block.source_v1_lesson_log_id, teacher_id=block.teacher_id
    )
    net, last_revision = written.get(origin) or origin_totals.get(origin, (0, 0))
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
    written[origin] = (sum(credit.minutes for credit in credits), last_revision + 1)
    return True


async def _substitution_origin_totals(
    db: AsyncSession, organization_id: int
) -> dict[str, tuple[int, int]]:
    """Net minutes and highest revision of every substitution origin in the school."""
    rows = (
        await db.execute(
            select(
                CurricularExecution.origin,
                func.coalesce(func.sum(CurricularExecutionCredit.delta_minutes), 0),
                func.max(CurricularExecution.revision),
            )
            .outerjoin(
                CurricularExecutionCredit,
                CurricularExecutionCredit.execution_id == CurricularExecution.id,
            )
            .where(
                CurricularExecution.organization_id == organization_id,
                CurricularExecution.origin.like("substitution:%"),
            )
            .group_by(CurricularExecution.origin)
        )
    ).all()
    return {origin: (int(net or 0), int(revision or 0)) for origin, net, revision in rows}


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


async def has_active_generation(
    db: AsyncSession, organization_id: int, school_year_id: int
) -> bool:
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
