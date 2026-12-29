"""Hours given before Cronos: the reader of the model and the all-or-nothing writer.

The hours live in the curricular ledger under the origin
``opening:{year_id}:{class_id}:{module_id}``, on the assignment of the module's
current holder. A correction annuls the net value where it was recorded and writes
the new one, so the ledger stays append-only. These credits never settle absence
debt (D35) and the year reset annuls them with every other origin.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Collection, Sequence
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app import models
from app.scheduler.domain.demand import ExecutionEntry, ModuleCredit
from app.scheduler.infrastructure.class_modules import load_class_modules
from app.scheduler.infrastructure.curriculum import sync_curricular_projection
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    CurricularExecution,
    CurricularExecutionCredit,
    SchedulerLessonV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.operations import lock_school_year_state
from app.scheduler.infrastructure.progress import (
    load_executed_minutes,
    load_execution_entries_by_assignment,
    load_open_debt,
    load_planning_requirements,
    record_executions,
)
from app.services.bulk_import_policy import (
    OPENING_HOURS,
    BulkImportIssue,
    ExistingOpeningModule,
    OpeningHoursImport,
)
from app.services.scheduler_state_service import SchedulerStateService

logger = logging.getLogger(__name__)

OPENING_REASON = "Horas dadas antes do Cronos"
CORRECTION_REASON = "Correção das horas dadas antes do Cronos"
DEBT_ROOM_MESSAGE = (
    "O Cronos não aceitou estas horas porque há horas por recuperar nesta disciplina."
)
REFUSED_MESSAGE = "O Cronos não aceitou estas horas. Confirme os valores e tente de novo."


class OpeningHoursWriteError(Exception):
    """The ledger refused a line at the write; the caller reports it as a line error."""

    def __init__(self, issue: BulkImportIssue) -> None:
        super().__init__(issue.message)
        self.issue = issue


def opening_origin(year_id: int, class_id: int, module_id: int) -> str:
    return f"opening:{year_id}:{class_id}:{module_id}"


def _parse_origin(origin: str) -> tuple[int, int]:
    """``(class_id, module_id)`` of an opening origin."""
    _, _, class_id, module_id = origin.split(":")
    return int(class_id), int(module_id)


async def lock_year(
    db: AsyncSession, organization_id: int
) -> tuple[models.SchedulerSchoolYear, models.SchedulerSchoolYearState] | None:
    """Take the school-year locks in the order every writer uses; ``None`` without a year."""
    service = SchedulerStateService(db)
    year = await service.get_active_school_year(organization_id, for_update=True)
    if year is None:
        return None
    state = await service.get_or_create_state(organization_id, year.id)
    await lock_school_year_state(db, organization_id, year.id)
    # The state may have been read before the lock; the lock holder must see the latest revisions.
    await db.refresh(state)
    return year, state


async def _opening_nets(
    db: AsyncSession, organization_id: int, year_id: int, *, class_id: int | None = None
) -> dict[tuple[int, int], int]:
    """Net minutes recorded before Cronos per ``(class_id, module_id)`` of the year.

    A reversal written by another origin (a manual reduction) counts against the origin
    it reverses.
    """
    prefix = f"opening:{year_id}:" + (f"{class_id}:" if class_id is not None else "")
    source = aliased(CurricularExecution)
    origin = func.coalesce(source.origin, CurricularExecution.origin)
    rows = (
        await db.execute(
            select(origin, func.sum(CurricularExecutionCredit.delta_minutes))
            .select_from(CurricularExecution)
            .join(
                CurricularExecutionCredit,
                (CurricularExecutionCredit.execution_id == CurricularExecution.id)
                & (
                    CurricularExecutionCredit.organization_id == CurricularExecution.organization_id
                ),
            )
            .outerjoin(
                source,
                (source.id == CurricularExecution.reversal_of_id)
                & (source.organization_id == CurricularExecution.organization_id),
            )
            .where(
                CurricularExecution.organization_id == organization_id,
                origin.like(prefix + "%"),
            )
            .group_by(origin)
        )
    ).all()
    return {_parse_origin(name): int(net) for name, net in rows if net}


async def opening_minutes_by_module(
    db: AsyncSession, organization_id: int, class_id: int
) -> dict[int, int]:
    """Minutes recorded before Cronos in one class, per module, for the class page."""
    year = await SchedulerStateService(db).get_active_school_year(organization_id)
    if year is None:
        return {}
    nets = await _opening_nets(db, organization_id, year.id, class_id=class_id)
    return {module_id: net for (_, module_id), net in nets.items()}


async def first_published_day_before(db: AsyncSession, organization_id: int) -> date | None:
    """The day before the first lesson of the first timetable the school published."""
    year = await SchedulerStateService(db).get_active_school_year(organization_id)
    if year is None:
        return None
    # A reset keeps the year id but starts the school over: only later publications count.
    reset_at = await db.scalar(
        select(models.SchedulerSchoolYearState.reset_at).where(
            models.SchedulerSchoolYearState.organization_id == organization_id,
            models.SchedulerSchoolYearState.school_year_id == year.id,
        )
    )
    published_after = [SchedulerVersionV1.approved_at > reset_at] if reset_at else []
    first_version = (
        select(SchedulerVersionV1.id)
        .where(
            SchedulerVersionV1.organization_id == organization_id,
            SchedulerVersionV1.school_year_id == year.id,
            SchedulerVersionV1.status.in_(("ACTIVE", "SUPERSEDED")),
            SchedulerVersionV1.approved_at.is_not(None),
            *published_after,
        )
        .order_by(SchedulerVersionV1.approved_at, SchedulerVersionV1.id)
        .limit(1)
        .scalar_subquery()
    )
    first_day = await db.scalar(
        select(func.min(SchedulerLessonV1.school_date)).where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.version_id == first_version,
        )
    )
    return first_day - timedelta(days=1) if first_day else None


async def _debt_room(
    db: AsyncSession, organization_id: int, assignment_ids: Collection[int]
) -> dict[int, int]:
    """Minutes an assignment can still be credited without crossing its open debt."""
    open_by_claim, claim_assignment = await load_open_debt(
        db, organization_id, sorted(assignment_ids)
    )
    debt: dict[int, int] = defaultdict(int)
    for claim, minutes in open_by_claim.items():
        debt[claim_assignment[claim]] += minutes
    if not debt:
        return {}
    planning, executed = await load_planning_requirements(db, organization_id, sorted(debt))
    return {
        assignment_id: sum(
            max(
                0,
                module.required_minutes - executed.get(assignment_id, {}).get(module.module_id, 0),
            )
            for module in planning.get(assignment_id, ())
        )
        - minutes
        for assignment_id, minutes in debt.items()
    }


async def _joint_groups(db: AsyncSession, organization_id: int) -> dict[tuple[int, int, int], int]:
    """Joint group per ``(class_id, subject_id, module_id)`` of a joint module."""
    rows = (
        await db.execute(
            select(
                models.ClassSubjectLink.class_id,
                models.ClassSubjectLink.subject_id,
                models.joint_lesson_group_module.c.module_id,
                models.joint_lesson_group_member.c.group_id,
            )
            .join(
                models.joint_lesson_group_member,
                (
                    models.joint_lesson_group_member.c.class_subject_link_id
                    == models.ClassSubjectLink.id
                )
                & (
                    models.joint_lesson_group_member.c.organization_id
                    == models.ClassSubjectLink.organization_id
                ),
            )
            .join(
                models.joint_lesson_group_module,
                (
                    models.joint_lesson_group_module.c.group_id
                    == models.joint_lesson_group_member.c.group_id
                )
                & (
                    models.joint_lesson_group_module.c.organization_id
                    == models.joint_lesson_group_member.c.organization_id
                ),
            )
            .where(models.ClassSubjectLink.organization_id == organization_id)
        )
    ).all()
    return {
        (class_id, subject_id, module_id): group for class_id, subject_id, module_id, group in rows
    }


async def load_opening_modules(
    db: AsyncSession, organization_id: int
) -> tuple[int | None, list[ExistingOpeningModule]]:
    """The active year id and every selected module of its classes, with the recorded hours."""
    year = await SchedulerStateService(db).get_active_school_year(organization_id)
    if year is None:
        return None, []
    class_modules = await load_class_modules(db, organization_id, year_start=year.start_date.year)
    if not class_modules:
        return year.id, []
    class_ids = {class_id for class_id, _ in class_modules}
    subject_ids = {subject_id for _, subject_id in class_modules}
    courses = dict(
        (
            await db.execute(
                select(models.Class.id, models.Course.abbreviation)
                .join(models.Course, models.Course.id == models.Class.course_id)
                .where(
                    models.Class.organization_id == organization_id, models.Class.id.in_(class_ids)
                )
            )
        ).all()
    )
    catalogue = {
        module.id: module
        for module in (
            await db.scalars(
                select(models.Module).where(
                    models.Module.organization_id == organization_id,
                    models.Module.subject_id.in_(subject_ids),
                )
            )
        ).all()
    }
    teacher_ids = {
        module.teacher_id or item.link_teacher_id
        for item in class_modules.values()
        for module in item.selected
    } - {None}
    teachers = dict(
        (
            await db.execute(
                select(models.Teacher.id, models.Teacher.name).where(
                    models.Teacher.organization_id == organization_id,
                    models.Teacher.id.in_(teacher_ids),
                )
            )
        ).all()
    )
    assignments = {
        (row.class_id, row.subject_id, row.teacher_id): row.id
        for row in (
            await db.scalars(
                select(CurricularAssignment).where(
                    CurricularAssignment.organization_id == organization_id,
                    CurricularAssignment.school_year_id == year.id,
                    CurricularAssignment.class_id.in_(class_ids),
                )
            )
        ).all()
    }
    pair_assignments: dict[tuple[int, int], list[int]] = defaultdict(list)
    for (class_id, subject_id, _), assignment_id in assignments.items():
        pair_assignments[(class_id, subject_id)].append(assignment_id)
    executed = await load_executed_minutes(db, organization_id, sorted(assignments.values()))
    given: dict[tuple[int, int], int] = defaultdict(int)
    for (class_id, _subject_id), ids in pair_assignments.items():
        for assignment_id in ids:
            for module_id, minutes in executed.get(assignment_id, {}).items():
                given[(class_id, module_id)] += minutes
    nets = await _opening_nets(db, organization_id, year.id)
    room = await _debt_room(db, organization_id, assignments.values())
    joint = await _joint_groups(db, organization_id)

    modules = []
    for (class_id, subject_id), item in class_modules.items():
        for module in item.selected:
            holder = module.teacher_id or item.link_teacher_id
            recorded = nets.get((class_id, module.module_id), 0)
            assignment_id = assignments.get((class_id, subject_id, holder))
            source = catalogue[module.module_id]
            modules.append(
                ExistingOpeningModule(
                    class_id=class_id,
                    subject_id=subject_id,
                    module_id=module.module_id,
                    course_abbreviation=courses[class_id],
                    class_name=item.class_name,
                    subject_name=item.subject_name,
                    module_order=module.order + 1,
                    module_code=source.code or "",
                    module_name=source.name,
                    required_minutes=module.required_minutes,
                    teacher_name=teachers.get(holder, ""),
                    has_teacher=holder is not None,
                    recorded_minutes=recorded,
                    other_minutes=max(0, given[(class_id, module.module_id)] - recorded),
                    assignment_id=assignment_id,
                    debt_room_minutes=room.get(assignment_id) if assignment_id else None,
                    joint_group_id=joint.get((class_id, subject_id, module.module_id)),
                )
            )
    return year.id, modules


def _reversals(
    entries: Sequence[ExecutionEntry], origin: str, revision: int, author_id: int, now_utc: datetime
) -> list[ExecutionEntry]:
    """Entries that annul what the origin still credits in this assignment."""
    reversed_by: dict[tuple[tuple[str, int], int], int] = defaultdict(int)
    for entry in entries:
        if entry.reversal_of is not None:
            for credit in entry.credits:
                reversed_by[(entry.reversal_of, credit.module_id)] += abs(credit.minutes)
    result = []
    for entry in entries:
        if entry.origin != origin or entry.reversal_of is not None:
            continue
        reversal_credits = tuple(
            ModuleCredit(credit.module_id, -left)
            for credit in entry.credits
            if (left := credit.minutes - reversed_by.get((entry.key, credit.module_id), 0)) > 0
        )
        if reversal_credits:
            result.append(
                ExecutionEntry(
                    origin,
                    revision + len(result),
                    author_id,
                    CORRECTION_REASON,
                    reversal_credits,
                    reversal_of=entry.key,
                    recorded_at=now_utc,
                )
            )
    return result


def _plan_item(
    item: OpeningHoursImport,
    origin: str,
    histories: dict[int, tuple[ExecutionEntry, ...]],
    holder_assignment_id: int | None,
    planned: dict[int, list[ExecutionEntry]],
    *,
    membership_id: int,
    now_utc: datetime,
) -> None:
    """Add to ``planned`` what annuls the origin's net value and writes the new one."""
    revision = (
        max(
            (
                entry.revision
                for entries in histories.values()
                for entry in entries
                if entry.origin == origin
            ),
            default=0,
        )
        + 1
    )
    for assignment_id, entries in histories.items():
        for entry in _reversals(entries, origin, revision, membership_id, now_utc):
            planned[assignment_id].append(entry)
            revision = entry.revision + 1
    if item.minutes > 0:
        planned[holder_assignment_id].append(
            ExecutionEntry(
                origin,
                revision,
                membership_id,
                OPENING_REASON,
                (ModuleCredit(item.module_id, item.minutes),),
                recorded_at=now_utc,
            )
        )


def _write_error(exc: ValueError, line: int) -> OpeningHoursWriteError:
    """The ledger refused a write: log the technical text, show the cause in Portuguese."""
    logger.warning("Opening hours refused by the ledger at line %s: %s", line, exc)
    debt = "Open debt" in str(exc)
    return OpeningHoursWriteError(
        BulkImportIssue(
            "hours_above_open_debt" if debt else "hours_refused",
            "error",
            OPENING_HOURS,
            line,
            "hours_given",
            DEBT_ROOM_MESSAGE if debt else REFUSED_MESSAGE,
        )
    )


async def _plan_changes(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    changed: Sequence[OpeningHoursImport],
    pairs: set[tuple[int, int]],
    *,
    membership_id: int,
    now_utc: datetime,
) -> tuple[dict[int, list[ExecutionEntry]], dict[int, int]]:
    """Every entry to write per assignment, and the first line behind each assignment."""
    holders = await load_class_modules(db, organization_id, keys=pairs)
    assignments: dict[tuple[int, int], dict[int | None, int]] = defaultdict(dict)
    for row in (
        await db.scalars(
            select(CurricularAssignment).where(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == year.id,
                CurricularAssignment.class_id.in_({class_id for class_id, _ in pairs}),
            )
        )
    ).all():
        if (row.class_id, row.subject_id) in pairs:
            assignments[(row.class_id, row.subject_id)][row.teacher_id] = row.id
    # One read of every history, however many assignments or modules change.
    assignment_ids = [
        assignment_id
        for by_teacher in assignments.values()
        for assignment_id in by_teacher.values()
    ]
    loaded_histories = await load_execution_entries_by_assignment(
        db, organization_id, assignment_ids
    )
    histories = {
        assignment_id: loaded_histories.get(assignment_id, ()) for assignment_id in assignment_ids
    }
    planned: dict[int, list[ExecutionEntry]] = defaultdict(list)
    first_line: dict[int, int] = {}
    for item in changed:
        pair = (item.class_id, item.subject_id)
        holder_assignment_id = None
        if item.minutes > 0:
            group = holders[pair]
            module = next(entry for entry in group.selected if entry.module_id == item.module_id)
            holder_assignment_id = assignments[pair].get(module.teacher_id or group.link_teacher_id)
            if holder_assignment_id is None:
                raise OpeningHoursWriteError(
                    BulkImportIssue(
                        "module_without_teacher",
                        "error",
                        OPENING_HOURS,
                        item.line,
                        "hours_given",
                        REFUSED_MESSAGE,
                    )
                )
        pair_histories = {aid: histories[aid] for aid in assignments[pair].values()}
        before = {aid: len(entries) for aid, entries in planned.items()}
        _plan_item(
            item,
            opening_origin(year.id, item.class_id, item.module_id),
            pair_histories,
            holder_assignment_id,
            planned,
            membership_id=membership_id,
            now_utc=now_utc,
        )
        for aid, entries in planned.items():
            if len(entries) > before.get(aid, 0):
                first_line.setdefault(aid, item.line)
    return planned, first_line


async def commit_opening_hours(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    state: models.SchedulerSchoolYearState,
    items: Sequence[OpeningHoursImport],
    *,
    membership_id: int,
    now_utc: datetime,
) -> int:
    """Write the changed lines or none of them; returns how many modules changed."""
    changed = sorted(
        (item for item in items if item.minutes != item.current_minutes),
        key=lambda item: item.line,
    )
    if not changed:
        return 0
    pairs = {(item.class_id, item.subject_id) for item in changed}
    try:
        async with db.begin_nested():
            # W24: the pair is projected in this transaction, so it works before any generation.
            await sync_curricular_projection(db, organization_id, year, keys=pairs)
            await db.flush()
            planned, first_line = await _plan_changes(
                db,
                organization_id,
                year,
                changed,
                pairs,
                membership_id=membership_id,
                now_utc=now_utc,
            )
            for assignment_id, entries in planned.items():
                try:
                    # D35: no settlements, so these hours never pay absence debt.
                    await record_executions(
                        db,
                        organization_id,
                        year.id,
                        assignment_id,
                        entries,
                        planning_relevant=True,
                        settlements=(),
                        bump_revisions=False,
                    )
                except ValueError as exc:
                    raise _write_error(exc, first_line[assignment_id]) from exc
            # I02: a holder that gave up hours must not keep their requirement.
            await sync_curricular_projection(db, organization_id, year, keys=pairs)
            state.input_revision += 1
            state.planning_revision += 1
            await db.flush()
    except OpeningHoursWriteError:
        db.expire_all()
        raise
    return len(changed)
