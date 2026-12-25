"""Occurrence consumer over the scheduler v1 ledger.

When a v1 version is active, this module is the single source of truth for the
administrative page: registration, consultation, decision and reversal.
An occurrence is a lesson log with status OCCURRENCE plus an audited debt
claim. Deciding GIVEN executes the lesson (settling debt), SUBSTITUTED credits
the subject actually taught, and reversal revises the debt and revokes the log.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from fractions import Fraction
from functools import partial
from zoneinfo import ZoneInfo

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.domain.availability_marks import AvailabilityMark, alternation_week, mark_at
from app.scheduler.domain.calendar import (
    INTERNSHIP_FLOW_EVENT_TYPE,
    event_dates,
    normalize_period,
)
from app.scheduler.domain.candidate import (
    ClassBuildingDayRule,
    LunchRule,
    building_of_class_on,
)
from app.scheduler.domain.constraint_policy import (
    SchoolConstraintPolicy,
    assess_room_eligibility,
)
from app.scheduler.domain.debt import (
    DebtOrigin,
    debt_to_annul_for_retired_modules,
    debt_to_move_to_owners,
)
from app.scheduler.domain.demand import (
    ExecutionEntry,
    ModuleCredit,
    frontier_credit,
    remaining_minutes,
)
from app.scheduler.domain.grid_versions import GridVersionRef, select_effective_grid_version
from app.scheduler.domain.home_rooms import room_choice_rank
from app.scheduler.domain.lesson_time import execution_allowed
from app.scheduler.domain.projection import (
    FutureLesson,
    ModuleRequirement,
    project_module_slices,
)
from app.scheduler.domain.role_capacity import (
    DEFAULT_ROLE_MARGIN_PERCENT,
    DEFAULT_ROLE_WEEKS_PER_YEAR,
    ProtectedRoleSlot,
    TeacherMeeting,
    TeacherRole,
    iso_week_of,
    non_yielding_minutes,
    period_forbidden,
    union_minutes,
)
from app.scheduler.domain.role_capacity import (
    available_minutes as role_available_minutes,
)
from app.scheduler.domain.school_rules import RuleKind, SchoolRule, TargetKind
from app.scheduler.domain.teacher_limits import TeacherWeeks
from app.scheduler.domain.travel import teacher_day_lunch_complies, travel_violation_for_placements
from app.scheduler.infrastructure.group_lessons import StoredGroupLesson, read_group_lessons
from app.scheduler.infrastructure.models import (
    LESSON_TEACHER_ID,
    CurricularAssignment,
    CurricularDebt,
    CurricularDebtRevision,
    CurricularDebtSettlement,
    CurricularExecution,
    CurricularExecutionCredit,
    CurricularRequirement,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.operations import (
    LESSON_OCCURRENCE_ORIGIN,
    SUBSTITUTION_LIKE,
    class_grid_building_id,
    class_grid_timeslot_ids,
    grid_timeslot_ids,
    lesson_context,
    lesson_lineage_ids,
    lesson_switches,
    local_times,
    lock_school_year_state,
    record_lesson_log,
    reverse_lesson_execution,
)
from app.scheduler.infrastructure.progress import (
    ModuleOwners,
    load_active_version_id,
    load_execution_entries,
    load_module_owners,
    load_open_debt,
    load_planning_requirements,
    record_debt,
    record_execution,
    release_excess_reservations,
    revise_debt,
)
from app.scheduler.infrastructure.rule_translation import (
    LessonScope,
    RuleEffects,
    RuleScope,
    SwappedDays,
    load_school_rules,
    load_target_directory,
    translate_rules,
)
from app.scheduler.infrastructure.snapshot import (
    lesson_not_taught,
    load_class_building_days,
    load_shared_room_ids,
)

OCCURRENCE_NOT_FOUND = "Ocorrência não encontrada"
OCCURRENCE_WITHOUT_LESSON = "Ocorrência sem aula publicada."


DEBT_ORIGIN = "occurrence-debt:{occurrence_id}"
DEBT_LIKE = "occurrence-debt:%"
RETIRED_MODULE_ORIGIN = "module-retired:{module_ids}"
RETIRED_MODULE_REASON = "Módulo retirado da turma: dívida anulada."
MOVED_MODULE_ORIGIN = "module-moved:{claim_id}"
MOVED_MODULE_REASON = "Módulo passou para outro professor: dívida acompanha o módulo."

OP_STATE_OPEN = "OPEN_PENDING"
OP_STATE_GAP = "DECIDED_GAP"
OP_STATE_SUBSTITUTED = "DECIDED_SUBSTITUTED"
OP_STATE_REVOKED = "REVOKED"
OP_STATE_GIVEN = "DECIDED_GIVEN"


def _error(status_code: int, detail: str) -> AppError:
    kind = {400: "bad_request", 404: "not_found", 409: "conflict", 422: "validation"}.get(
        status_code, "unexpected_error"
    )
    code = {
        404: "resource_not_found",
        409: "conflict",
        422: "validation_error",
    }.get(status_code, "bad_request")
    return AppError(kind=kind, code=code, detail=detail)


async def _active_context(
    db: AsyncSession, organization_id: int
) -> tuple[models.SchedulerSchoolYear, SchedulerVersionV1, ZoneInfo] | None:
    year = await db.scalar(
        select(models.SchedulerSchoolYear).where(
            models.SchedulerSchoolYear.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
    )
    if year is None:
        return None
    version = await db.scalar(
        select(SchedulerVersionV1).where(
            SchedulerVersionV1.organization_id == organization_id,
            SchedulerVersionV1.school_year_id == year.id,
            SchedulerVersionV1.status == "ACTIVE",
        )
    )
    if version is None:
        return None
    return year, version, ZoneInfo(year.timezone)


async def is_active(db: AsyncSession, organization_id: int) -> bool:
    return await _active_context(db, organization_id) is not None


async def _log_rows(
    db: AsyncSession,
    organization_id: int,
    context: tuple[models.SchedulerSchoolYear, SchedulerVersionV1, ZoneInfo],
    *,
    class_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
):
    year, version, _ = context
    query = (
        select(
            SchedulerLessonLogV1,
            SchedulerLessonV1,
            CurricularAssignment,
            models.Subject,
            models.Teacher,
            models.Class,
            models.Room,
        )
        .join(
            SchedulerLessonV1,
            and_(
                SchedulerLessonV1.organization_id == SchedulerLessonLogV1.organization_id,
                SchedulerLessonV1.school_year_id == SchedulerLessonLogV1.school_year_id,
                SchedulerLessonV1.id == SchedulerLessonLogV1.lesson_id,
            ),
        )
        .join(
            CurricularAssignment,
            and_(
                CurricularAssignment.organization_id == SchedulerLessonV1.organization_id,
                CurricularAssignment.school_year_id == SchedulerLessonV1.school_year_id,
                CurricularAssignment.id == SchedulerLessonV1.assignment_id,
            ),
        )
        .join(
            models.Subject,
            and_(
                models.Subject.organization_id == organization_id,
                models.Subject.id == CurricularAssignment.subject_id,
            ),
        )
        .join(
            models.Teacher,
            and_(
                models.Teacher.organization_id == organization_id,
                models.Teacher.id == LESSON_TEACHER_ID,
            ),
        )
        .join(
            models.Class,
            and_(
                models.Class.organization_id == organization_id,
                models.Class.id == CurricularAssignment.class_id,
            ),
        )
        .join(
            models.Room,
            and_(
                models.Room.organization_id == organization_id,
                models.Room.id == SchedulerLessonV1.room_id,
            ),
        )
        .where(
            SchedulerLessonLogV1.organization_id == organization_id,
            SchedulerLessonLogV1.school_year_id == year.id,
            # Withdrawn lessons are never carried into a new version, so their
            # absence history stays on the version that withdrew them.
            or_(
                SchedulerLessonV1.version_id == version.id,
                SchedulerLessonLogV1.withdrawn_at.is_not(None),
            ),
            or_(
                SchedulerLessonLogV1.status.in_(("OCCURRENCE", "REVOKED")),
                SchedulerLessonLogV1.decision.is_not(None),
                and_(
                    SchedulerLessonLogV1.status == "COMPLETED",
                    SchedulerLessonLogV1.logged_at < SchedulerLessonV1.ends_at,
                ),
            ),
        )
        .order_by(
            SchedulerLessonV1.school_date,
            SchedulerLessonV1.starts_at,
            SchedulerLessonV1.id,
            SchedulerLessonLogV1.id,
        )
    )
    if class_id is not None:
        query = query.where(CurricularAssignment.class_id == class_id)
    if date_from is not None:
        query = query.where(SchedulerLessonV1.school_date >= date_from)
    if date_to is not None:
        query = query.where(SchedulerLessonV1.school_date <= date_to)
    return (await db.execute(query)).all()


async def _open_minutes_by_claim(
    db: AsyncSession, claims: Sequence[CurricularDebt]
) -> dict[int, int]:
    """Open minutes per claim, even when decision cycles share one origin."""
    if not claims:
        return {}
    claim_ids = [row.id for row in claims]
    revisions = dict(
        (
            await db.execute(
                select(
                    CurricularDebtRevision.debt_id,
                    func.coalesce(func.sum(CurricularDebtRevision.delta_minutes), 0),
                )
                .where(CurricularDebtRevision.debt_id.in_(claim_ids))
                .group_by(CurricularDebtRevision.debt_id)
            )
        ).all()
    )
    settlements = dict(
        (
            await db.execute(
                select(
                    CurricularDebtSettlement.debt_id,
                    func.coalesce(func.sum(CurricularDebtSettlement.minutes), 0),
                )
                .where(CurricularDebtSettlement.debt_id.in_(claim_ids))
                .group_by(CurricularDebtSettlement.debt_id)
            )
        ).all()
    )
    return {
        claim.id: max(
            0,
            claim.created_minutes
            + int(revisions.get(claim.id, 0))
            - int(settlements.get(claim.id, 0)),
        )
        for claim in claims
    }


async def _executions_for_occurrences(
    db: AsyncSession, organization_id: int, occurrence_ids: Sequence[int]
) -> tuple[list[CurricularExecution], dict[int, dict[int, int]]]:
    if not occurrence_ids:
        return [], {}
    conditions = [
        CurricularExecution.origin.like(SUBSTITUTION_LIKE.format(occurrence_id=occurrence_id))
        for occurrence_id in occurrence_ids
    ]
    executions = (
        await db.scalars(
            select(CurricularExecution).where(
                CurricularExecution.organization_id == organization_id,
                or_(*conditions),
            )
        )
    ).all()
    if not executions:
        return [], {}
    execution_credits = (
        await db.scalars(
            select(CurricularExecutionCredit).where(
                CurricularExecutionCredit.organization_id == organization_id,
                CurricularExecutionCredit.execution_id.in_([row.id for row in executions]),
            )
        )
    ).all()
    totals: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for row in execution_credits:
        totals[row.execution_id][row.module_id] += row.delta_minutes
    return list(executions), {key: dict(value) for key, value in totals.items()}


def _substitution_summary(
    executions: Sequence[CurricularExecution],
    credits_by_execution: Mapping[int, Mapping[int, int]],
) -> dict[int, dict]:
    """Net substitution credits per occurrence, keyed by the log identity."""
    net: dict[tuple[int, int], int] = defaultdict(int)
    teacher_by_occurrence: dict[int, int] = {}
    assignment_by_occurrence: dict[int, int] = {}
    for execution in executions:
        try:
            _, occurrence_token, teacher_token = execution.origin.split(":")
            occurrence_id = int(occurrence_token)
            teacher_id = int(teacher_token)
        except (TypeError, ValueError):
            continue
        teacher_by_occurrence[occurrence_id] = teacher_id
        execution_total = sum(credits_by_execution.get(execution.id, {}).values())
        if execution_total > 0:
            assignment_by_occurrence[occurrence_id] = execution.assignment_id
        net[(occurrence_id, execution.assignment_id)] += execution_total
    result: dict[int, dict] = {}
    for occurrence_id, teacher_id in teacher_by_occurrence.items():
        minutes = sum(
            value
            for (_occurrence, _assignment), value in net.items()
            if _occurrence == occurrence_id
        )
        if minutes <= 0:
            continue
        result[occurrence_id] = {
            "minutes": minutes,
            "teacher_id": teacher_id,
            "assignment_id": assignment_by_occurrence.get(occurrence_id),
        }
    return result


async def _timeslot_ids(
    db: AsyncSession,
    organization_id: int,
    *,
    class_id: int | None = None,
    on_date: date | None = None,
) -> dict[tuple[int, time, time], int]:
    """Timeslot ids of the class's grid building on a date (F3-R26)."""
    if class_id is not None and on_date is not None:
        return await class_grid_timeslot_ids(db, organization_id, class_id, on_date)
    return await grid_timeslot_ids(db, organization_id, on_date=on_date)


async def _first_modules(
    db: AsyncSession, organization_id: int, lesson_ids: Sequence[int]
) -> dict[int, int]:
    if not lesson_ids:
        return {}
    rows = (
        await db.execute(
            select(SchedulerLessonSliceV1.lesson_id, SchedulerLessonSliceV1.module_id)
            .where(
                SchedulerLessonSliceV1.organization_id == organization_id,
                SchedulerLessonSliceV1.lesson_id.in_(lesson_ids),
            )
            .order_by(SchedulerLessonSliceV1.lesson_id, SchedulerLessonSliceV1.offset_minutes)
        )
    ).all()
    result: dict[int, int] = {}
    for lesson_id, module_id in rows:
        result.setdefault(lesson_id, module_id)
    return result


async def _active_blocks_for_logs(
    db: AsyncSession, organization_id: int, log_ids: Sequence[int]
) -> dict[int, models.OperationalScheduleBlock]:
    if not log_ids:
        return {}
    rows = (
        await db.scalars(
            select(models.OperationalScheduleBlock).where(
                models.OperationalScheduleBlock.organization_id == organization_id,
                models.OperationalScheduleBlock.source_v1_lesson_log_id.in_(log_ids),
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
            )
        )
    ).all()
    return {row.source_v1_lesson_log_id: row for row in rows}


async def _lock_member_logs(
    db: AsyncSession, organization_id: int, log_ids: Iterable[int]
) -> dict[int, SchedulerLessonLogV1]:
    """Lock member logs by ``id`` and refresh their facts (tenant scoped)."""
    identifiers = sorted(set(log_ids))
    if not identifiers:
        return {}
    rows = (
        await db.scalars(
            select(SchedulerLessonLogV1)
            .where(
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.id.in_(identifiers),
            )
            .order_by(SchedulerLessonLogV1.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    return {row.id: row for row in rows}


def _log_state(log) -> tuple[str, str]:
    """Public status and operational state of a lesson log, or a pending line."""
    if log is None:
        return "GAP", OP_STATE_OPEN
    if log.status == "REVOKED":
        return "REVOKED", OP_STATE_REVOKED
    if log.decision == "GIVEN" or log.status == "COMPLETED":
        return "GIVEN", OP_STATE_GIVEN
    if log.decision == "SUBSTITUTED":
        return "SUBSTITUTED", OP_STATE_SUBSTITUTED
    if log.decision == "GAP":
        return "GAP", OP_STATE_GAP
    return "GAP", OP_STATE_OPEN


async def _joint_members_for_keys(
    db: AsyncSession,
    organization_id: int,
    year_id: int,
    version_id: int,
    stable_keys: set[str],
) -> dict[str, list[dict]]:
    """Every member class of the given stable keys with its class and log (J13)."""
    if not stable_keys:
        return {}
    rows = (
        await db.execute(
            select(SchedulerLessonV1, models.Class.id, models.Class.name, SchedulerLessonLogV1)
            .join(
                CurricularAssignment,
                and_(
                    CurricularAssignment.organization_id == SchedulerLessonV1.organization_id,
                    CurricularAssignment.school_year_id == SchedulerLessonV1.school_year_id,
                    CurricularAssignment.id == SchedulerLessonV1.assignment_id,
                ),
            )
            .join(
                models.Class,
                and_(
                    models.Class.organization_id == organization_id,
                    models.Class.id == CurricularAssignment.class_id,
                ),
            )
            .outerjoin(
                SchedulerLessonLogV1,
                and_(
                    SchedulerLessonLogV1.organization_id == organization_id,
                    SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id,
                ),
            )
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.school_year_id == year_id,
                SchedulerLessonV1.version_id == version_id,
                SchedulerLessonV1.stable_key.in_(stable_keys),
            )
            .order_by(SchedulerLessonV1.id)
        )
    ).all()
    groups: dict[str, list[dict]] = defaultdict(list)
    for lesson, class_id, class_name, log in rows:
        status_value, operational_state = _log_state(log)
        groups[lesson.stable_key].append(
            {
                "class_id": class_id,
                "class_name": class_name,
                "lesson_db_id": lesson.id,
                "log": log,
                "status": status_value,
                "operational_state": operational_state,
            }
        )
    return groups


async def _items(
    db: AsyncSession,
    organization_id: int,
    context: tuple[models.SchedulerSchoolYear, SchedulerVersionV1, ZoneInfo],
    *,
    class_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    now_utc: datetime | None = None,
) -> list[dict]:
    _, _, zone = context
    moment = now_utc or datetime.now(UTC)
    rows = await _log_rows(
        db, organization_id, context, class_id=class_id, date_from=date_from, date_to=date_to
    )
    if not rows:
        return []
    joint_members = await _joint_members_for_keys(
        db, organization_id, context[0].id, context[1].id, {row[1].stable_key for row in rows}
    )
    log_ids = [row[0].id for row in rows]
    blocks = await _active_blocks_for_logs(db, organization_id, log_ids)
    executions, credits_by_execution = await _executions_for_occurrences(
        db, organization_id, log_ids
    )
    substitutions = _substitution_summary(executions, credits_by_execution)
    first_modules = await _first_modules(db, organization_id, [row[1].id for row in rows])
    timeslot_cache: dict[tuple[int, date], dict[tuple[int, time, time], int]] = {}

    async def _timeslots_for(class_db_id: int, on_date: date) -> dict[tuple[int, time, time], int]:
        key = (class_db_id, on_date)
        if key not in timeslot_cache:
            timeslot_cache[key] = await _timeslot_ids(
                db, organization_id, class_id=class_db_id, on_date=on_date
            )
        return timeslot_cache[key]

    block_subjects = await _subject_names(
        db, organization_id, {block.subject_id for block in blocks.values()}
    )
    block_teachers = await _teacher_names(
        db, organization_id, {block.teacher_id for block in blocks.values()}
    )
    items: list[dict] = []
    for log, lesson, assignment, subject, teacher, class_model, _room in rows:
        local_start, local_end = local_times(lesson, zone)
        timeslots = await _timeslots_for(class_model.id, lesson.school_date)
        block = blocks.get(log.id)
        substitution = substitutions.get(log.id)
        lesson_finished = execution_allowed(moment, lesson.ends_at)
        status_value, operational_state = _log_state(log)
        members = joint_members.get(lesson.stable_key, [])
        joint_lesson = None
        if len(members) > 1:
            joint_lesson = {
                "classes": [
                    {
                        "class_id": member["class_id"],
                        "class_name": member["class_name"],
                        "operational_state": member["operational_state"],
                        "status": member["status"],
                        "version": member["log"].revision if member["log"] else None,
                        "id": member["log"].id if member["log"] else None,
                    }
                    for member in members
                ]
            }
        substitute_completed = (
            block is not None
            and block.execution_status == models.OperationalBlockExecutionStatus.COMPLETED
        )
        can_complete = (
            block is not None
            and block.execution_status == models.OperationalBlockExecutionStatus.PENDING_LOG
            and lesson_finished
        )
        blocked_reason = (
            "lesson_not_finished" if block is not None and not lesson_finished else None
        )
        items.append(
            {
                "id": log.id,
                "organization_id": organization_id,
                "date": lesson.school_date,
                "status": status_value,
                "operational_state": operational_state,
                "revision": 1,
                "is_active": log.status != "REVOKED",
                "version": log.revision,
                "class_id": class_model.id,
                "class_name": class_model.name,
                "subject_id": subject.id,
                "subject_name": subject.name,
                "timeslot_id": timeslots.get(
                    (lesson.school_date.weekday(), local_start, local_end), 0
                ),
                "timeslot_start_time": local_start,
                "timeslot_end_time": local_end,
                "planned_hours": lesson.credit_minutes / 60,
                "planned_teacher_id": teacher.id,
                "planned_teacher_name": teacher.name,
                "executed_teacher_id": block.teacher_id if substitute_completed else None,
                "executed_teacher_name": (
                    block_teachers.get(block.teacher_id) if substitute_completed else None
                ),
                "planned_module_id": first_modules.get(lesson.id),
                "executed_module_id": block.module_id if substitute_completed else None,
                "substitute_teacher_id": block.teacher_id if block is not None else None,
                "substitute_subject_id": block.subject_id if block is not None else None,
                "substitute_subject_name": (
                    block_subjects.get(block.subject_id) if block is not None else None
                ),
                "substitute_block_id": block.id if block is not None else None,
                "substitute_execution_status": (
                    block.execution_status.value if block is not None else None
                ),
                "hours_given": (
                    substitution["minutes"] / 60
                    if substitute_completed and substitution is not None
                    else 0.0
                ),
                "decided_by_membership_id": log.decided_by_membership_id,
                "decided_by_membership_name": None,
                "decided_at": log.decided_at
                or (log.logged_at if log.decision is not None else None),
                "revoked_at": log.revoked_at
                or (log.updated_at if log.status == "REVOKED" else None),
                "revoked_by_membership_id": (
                    log.revoked_by_membership_id if log.status == "REVOKED" else None
                ),
                "revoked_reason": log.revoked_reason,
                "lesson_log_summary": log.summary,
                "lesson_log_notes": log.notes,
                "reason": None,
                "creation_source": "scheduler_v1",
                "created_at": log.created_at,
                "ends_at": lesson.ends_at,
                "can_complete": can_complete,
                "blocked_reason": blocked_reason,
                # WBS 5.2 (J13): joint lesson grouping for the occurrences page.
                "joint_lesson": joint_lesson,
                "_group_key": lesson.stable_key,
                # Internal context used by the commands; the response model drops it.
                "lesson_db_id": lesson.id,
                "assignment_db_id": assignment.id,
            }
        )
    return items


async def _subject_names(
    db: AsyncSession, organization_id: int, subject_ids: set[int]
) -> dict[int, str]:
    if not subject_ids:
        return {}
    return dict(
        (
            await db.execute(
                select(models.Subject.id, models.Subject.name).where(
                    models.Subject.organization_id == organization_id,
                    models.Subject.id.in_(subject_ids),
                )
            )
        ).all()
    )


async def _teacher_names(
    db: AsyncSession, organization_id: int, teacher_ids: set[int]
) -> dict[int, str]:
    if not teacher_ids:
        return {}
    return dict(
        (
            await db.execute(
                select(models.Teacher.id, models.Teacher.name).where(
                    models.Teacher.organization_id == organization_id,
                    models.Teacher.id.in_(teacher_ids),
                )
            )
        ).all()
    )


def _matches_status(item: Mapping, status_filter: str | None) -> bool:
    if not status_filter:
        return True
    normalized = status_filter.upper()
    if normalized in ("OPEN", OP_STATE_OPEN):
        return item["operational_state"] == OP_STATE_OPEN
    if normalized == "GIVEN":
        return item["operational_state"] == OP_STATE_GIVEN
    if normalized == "GAP":
        return item["operational_state"] == OP_STATE_GAP
    if normalized == "SUBSTITUTED":
        return item["operational_state"] == OP_STATE_SUBSTITUTED
    if normalized == "REVOKED":
        return item["operational_state"] == OP_STATE_REVOKED
    raise _error(422, f"Estado de ocorrência inválido: {status_filter}")


async def list_occurrences(
    db: AsyncSession,
    organization_id: int,
    *,
    class_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    status_filter: str | None = None,
    skip: int = 0,
    limit: int = 100,
) -> dict:
    context = await _active_context(db, organization_id)
    if context is None:
        return {"items": [], "total": 0, "limit": limit, "offset": skip}
    if date_from is not None and date_to is not None and date_from > date_to:
        raise _error(422, "O intervalo de datas é inválido.")
    items = await _items(
        db, organization_id, context, class_id=class_id, date_from=date_from, date_to=date_to
    )
    # A joint lesson is one card. Filter first, then collapse the sibling logs to
    # the stable first line (min lesson id) so any matching class keeps the
    # card, while the per-class state travels inside ``joint_lesson`` (J13).
    seen_groups: set[str] = set()
    grouped: list[dict] = []
    for item in items:
        if not _matches_status(item, status_filter):
            continue
        group_key = item.pop("_group_key", None)
        if group_key is not None:
            if group_key in seen_groups:
                continue
            seen_groups.add(group_key)
        grouped.append(item)
    return {
        "items": grouped[skip : skip + limit],
        "total": len(grouped),
        "limit": limit,
        "offset": skip,
    }


async def _find_item(
    db: AsyncSession,
    organization_id: int,
    occurrence_id: int,
    now_utc: datetime | None = None,
) -> tuple[dict, models.SchedulerSchoolYear, SchedulerVersionV1] | None:
    context = await _active_context(db, organization_id)
    if context is None:
        return None
    items = await _items(db, organization_id, context, now_utc=now_utc)
    match = next((item for item in items if item["id"] == occurrence_id), None)
    if match is None:
        return None
    match.pop("_group_key", None)
    return match, context[0], context[1]


async def get_occurrence(
    db: AsyncSession,
    organization_id: int,
    occurrence_id: int,
    now_utc: datetime | None = None,
):
    found = await _find_item(db, organization_id, occurrence_id, now_utc)
    if found is None:
        raise _error(404, OCCURRENCE_NOT_FOUND)
    return found[0]


async def get_debts(db: AsyncSession, organization_id: int, *, class_id: int | None = None) -> dict:
    moment = datetime.now(UTC)
    today = moment.date()
    context = await _active_context(db, organization_id)
    if context is None:
        return {
            "total_gaps": 0,
            "total_hours_owed": 0.0,
            "total_gaps_overdue": 0,
            "total_hours_owed_overdue": 0.0,
            "as_of_date": today,
            "items": [],
        }
    year, _, tz = context
    today = moment.astimezone(tz).date()
    claims = (
        await db.scalars(
            select(CurricularDebt).where(
                CurricularDebt.organization_id == organization_id,
                or_(
                    CurricularDebt.origin.like("lesson-occurrence:%"),
                    CurricularDebt.origin.like(DEBT_LIKE),
                ),
            )
        )
    ).all()
    open_by_claim = await _open_minutes_by_claim(db, claims)
    assignments = {
        row.id: row
        for row in (
            await db.scalars(
                select(CurricularAssignment).where(
                    CurricularAssignment.organization_id == organization_id,
                    CurricularAssignment.school_year_id == year.id,
                )
            )
        ).all()
    }
    grouped: dict[tuple[int, int, int], dict] = {}
    for claim in claims:
        minutes = open_by_claim.get(claim.id, 0)
        assignment = assignments.get(claim.assignment_id)
        if minutes <= 0 or assignment is None:
            continue
        if class_id is not None and assignment.class_id != class_id:
            continue
        key = (assignment.class_id, assignment.subject_id, assignment.teacher_id)
        entry = grouped.setdefault(
            key,
            {
                "class_id": assignment.class_id,
                "subject_id": assignment.subject_id,
                "teacher_id": assignment.teacher_id,
                "gap_occurrences": 0,
                "minutes": 0,
                "overdue_minutes": 0,
                "overdue_gaps": 0,
            },
        )
        entry["gap_occurrences"] += 1
        entry["minutes"] += minutes
        if claim.origin_date <= today:
            entry["overdue_gaps"] += 1
            entry["overdue_minutes"] += minutes
    classes = {
        row.id: row.name
        for row in (
            await db.scalars(
                select(models.Class).where(models.Class.organization_id == organization_id)
            )
        ).all()
    }
    subjects = {
        row.id: row.name
        for row in (
            await db.scalars(
                select(models.Subject).where(models.Subject.organization_id == organization_id)
            )
        ).all()
    }
    teachers = {
        row.id: row.name
        for row in (
            await db.scalars(
                select(models.Teacher).where(models.Teacher.organization_id == organization_id)
            )
        ).all()
    }
    items = [
        {
            "class_id": entry["class_id"],
            "class_name": classes.get(entry["class_id"], ""),
            "subject_id": entry["subject_id"],
            "subject_name": subjects.get(entry["subject_id"], ""),
            "teacher_id": entry["teacher_id"],
            "teacher_name": teachers.get(entry["teacher_id"]),
            "gap_occurrences": entry["gap_occurrences"],
            "hours_owed": entry["minutes"] / 60,
            "gap_occurrences_overdue": entry["overdue_gaps"],
            "hours_owed_overdue": entry["overdue_minutes"] / 60,
        }
        for entry in grouped.values()
    ]
    return {
        "total_gaps": sum(entry["gap_occurrences"] for entry in grouped.values()),
        "total_hours_owed": sum(entry["minutes"] for entry in grouped.values()) / 60,
        "total_gaps_overdue": sum(entry["overdue_gaps"] for entry in grouped.values()),
        "total_hours_owed_overdue": (
            sum(entry["overdue_minutes"] for entry in grouped.values()) / 60
        ),
        "as_of_date": today,
        "items": items,
    }


def _reversal_credits(
    executions: Sequence[CurricularExecution],
    credits_by_execution: Mapping[int, Mapping[int, int]],
) -> list[tuple[CurricularExecution, tuple[ModuleCredit, ...]]]:
    """Remaining positive balance per execution, oldest first."""
    key_by_db_id = {row.id: (row.origin, row.revision) for row in executions}
    reversed_by_source: dict[tuple[tuple[str, int], int], int] = defaultdict(int)
    for execution in executions:
        if execution.reversal_of_id is None:
            continue
        source_key = key_by_db_id.get(execution.reversal_of_id)
        if source_key is None:
            continue
        for module_id, minutes in credits_by_execution.get(execution.id, {}).items():
            reversed_by_source[(source_key, module_id)] += abs(minutes)
    pending: list[tuple[CurricularExecution, tuple[ModuleCredit, ...]]] = []
    for execution in sorted(executions, key=lambda row: row.id):
        if execution.reversal_of_id is not None:
            continue
        key = (execution.origin, execution.revision)
        execution_credits = tuple(
            ModuleCredit(
                module_id,
                -(minutes - reversed_by_source.get((key, module_id), 0)),
            )
            for module_id, minutes in sorted(credits_by_execution.get(execution.id, {}).items())
            if minutes - reversed_by_source.get((key, module_id), 0) > 0
        )
        if execution_credits:
            pending.append((execution, execution_credits))
    return pending


async def _reverse_substitutions(
    db: AsyncSession,
    organization_id: int,
    *,
    occurrence_id: int,
    membership_id: int,
    now_utc: datetime,
) -> None:
    executions, credits_by_execution = await _executions_for_occurrences(
        db, organization_id, [occurrence_id]
    )
    if not executions:
        return
    next_revisions: dict[str, int] = defaultdict(int)
    for execution in executions:
        next_revisions[execution.origin] = max(next_revisions[execution.origin], execution.revision)
    for execution, execution_credits in _reversal_credits(executions, credits_by_execution):
        next_revisions[execution.origin] += 1
        await record_execution(
            db,
            organization_id,
            await _year_id_for_assignment(db, organization_id, execution.assignment_id),
            execution.assignment_id,
            ExecutionEntry(
                execution.origin,
                next_revisions[execution.origin],
                membership_id,
                "Substituição revertida",
                execution_credits,
                reversal_of=(execution.origin, execution.revision),
                recorded_at=now_utc,
            ),
            planning_relevant=True,
        )


async def _year_id_for_assignment(
    db: AsyncSession, organization_id: int, assignment_id: int
) -> int:
    year_id = await db.scalar(
        select(CurricularAssignment.school_year_id).where(
            CurricularAssignment.id == assignment_id,
            CurricularAssignment.organization_id == organization_id,
        )
    )
    if year_id is None:
        raise _error(422, "Disciplina sem ano letivo válido.")
    return year_id


async def _requirements(
    db: AsyncSession, organization_id: int, assignment_id: int
) -> tuple[ModuleRequirement, ...]:
    planning, _ = await load_planning_requirements(db, organization_id, [assignment_id])
    return planning.get(assignment_id, ())


def _substitution_exclusion(code: str, message: str, setup: str) -> dict:
    return {"code": code, "message": message, "setup": setup}


_ROOM_RULE_KINDS = frozenset(
    {
        RuleKind.ROOM_REQUIRED,
        RuleKind.ROOM_PREFERRED,
        RuleKind.ROOM_RESERVED,
        RuleKind.ROOM_FORBIDDEN,
        RuleKind.ROOM_EXCEPTION,
    }
)


def _is_activity(
    lesson: SchedulerLessonV1,
    class_ids: Sequence[int],
    week_context: _SubstituteWeekContext,
) -> bool:
    """A lesson outside the class building that is no ordinary lesson of its room (S20).

    Its room is not of the type of the planned subject, or it is the room of a place that
    another published lesson uses at the same time.
    """
    if not week_context.has_buildings:
        return False
    room = next((row for row in week_context.rooms if row.id == lesson.room_id), None)
    homes = {
        building_of_class_on(
            week_context.class_building_days,
            week_context.class_building_ids,
            class_id,
            lesson.school_date,
        )
        for class_id in class_ids
    }
    if room is None or room.building_id is None or None in homes or room.building_id in homes:
        return False
    return room.room_type_id != week_context.planned_room_type_id or (
        room.id in week_context.shared_room_ids & week_context.occupied_rooms
    )


def _substitute_room(
    item: Mapping,
    lesson: SchedulerLessonV1,
    subject: models.Subject,
    class_ids: Sequence[int],
    teacher_id: int,
    week_context: _SubstituteWeekContext,
    *,
    member_log_ids: Sequence[int],
) -> tuple[int | None, str]:
    """The room the substitute lesson may use on its date, or None and the rule sentence."""
    # An activity stays where it is, whatever the room type (S20).
    if _is_activity(lesson, class_ids, week_context):
        return lesson.room_id, ""
    original = next((room for room in week_context.rooms if room.id == lesson.room_id), None)
    home_ids = {
        week_context.class_home_rooms[class_id]
        for class_id in class_ids
        if class_id in week_context.class_home_rooms
    }
    subject_is_normal = subject.room_type_id in week_context.normal_room_types
    original_fits = original is not None and (
        original.room_type_id == subject.room_type_id
        or (subject_is_normal and original.id in home_ids)
    )
    if not week_context.room_rules and not subject.requires_computers:
        # No room rule and no computers: keep the old room judgment unchanged (F4-R42).
        if original is None:
            return lesson.room_id, ""
        if original.room_type_id == subject.room_type_id or (
            subject_is_normal and original.id in home_ids
        ):
            return lesson.room_id, ""
        return None, ""
    if any(class_id not in week_context.class_sizes for class_id in class_ids):
        return lesson.room_id, ""
    active_rooms = tuple(room for room in week_context.rooms if not room.archived)
    specific = week_context.specific_rooms
    restricted = [
        specific[(class_id, subject.id)]
        for class_id in class_ids
        if (class_id, subject.id) in specific
    ]
    allowed_specific = (
        frozenset.intersection(*(frozenset(value) for value in restricted)) if restricted else None
    )
    eligibility = assess_room_eligibility(
        [(room.id, room.room_type_id, room.capacity) for room in active_rooms],
        required_room_type=subject.room_type_id,
        required_capacity=sum(week_context.class_sizes[class_id] for class_id in class_ids),
        allowed_room_ids=allowed_specific,
        home_room_ids=[
            week_context.class_home_rooms[class_id]
            for class_id in class_ids
            if class_id in week_context.class_home_rooms
        ],
        subject_is_normal=subject_is_normal,
    )
    eligible = eligibility.eligible_room_ids
    ruled_rooms = frozenset(eligible | ({original.id} if original_fits else frozenset()))
    scope = RuleScope(
        timezone_name=week_context.timezone_name,
        dates=(lesson.school_date,),
        assignments=(
            LessonScope(
                0,
                teacher_id,
                subject.id,
                tuple(class_ids),
                ruled_rooms,
            ),
        ),
        building_on=partial(
            building_of_class_on,
            week_context.class_building_days,
            week_context.class_building_ids,
        ),
        has_buildings=week_context.has_buildings,
        names=dict(week_context.rule_names),
        class_sizes=week_context.class_sizes,
        class_courses=week_context.class_courses,
        technological_subjects=frozenset({subject.id} if subject.is_technological else ()),
        computer_subjects=frozenset({subject.id} if subject.requires_computers else ()),
        room_capacities={room.id: room.capacity for room in active_rooms},
        room_computers={room.id: room.computers for room in active_rooms},
        room_courses=week_context.room_courses,
    )
    translated = translate_rules(week_context.room_rules, scope).school_rules
    choice = translated.rooms_on(0, lesson.school_date) if translated is not None else None
    sentence = choice.sentence if choice is not None else ""
    buildings = {
        building_of_class_on(
            week_context.class_building_days,
            week_context.class_building_ids,
            class_id,
            lesson.school_date,
        )
        for class_id in class_ids
    }
    known = {building for building in buildings if building is not None}
    if len(known) > 1:
        return None, sentence
    if week_context.has_buildings and None not in buildings and known:
        room_buildings = {
            room.id: room.building_id for room in active_rooms if room.building_id is not None
        }
        if room_buildings:
            building_id = next(iter(known))
            eligible = frozenset(
                room_id for room_id in eligible if room_buildings.get(room_id) == building_id
            )
    allowed = eligible
    if choice is not None and choice.allowed is not None:
        allowed = allowed & choice.allowed
    excluded_logs = set(member_log_ids)
    excluded_logs.add(item["id"])
    occupied = set(week_context.occupied_rooms)
    occupied.update(
        room_id
        for timeslot_id, room_id, source_log_id in week_context.lesson_blocks
        if timeslot_id == item["timeslot_id"]
        and (source_log_id is None or source_log_id not in excluded_logs)
    )
    if (
        original_fits
        and (choice is None or choice.allowed is None or lesson.room_id in choice.allowed)
        and lesson.room_id not in occupied
    ):
        return lesson.room_id, ""
    free = [room_id for room_id in allowed if room_id not in occupied]
    if not free:
        return None, sentence
    chosen = min(
        free,
        key=lambda room_id: (
            room_choice_rank(week_context.class_home_rooms, class_ids, room_id, choice),
            room_id,
        ),
    )
    return chosen, ""


async def _class_ids_for_item(
    db: AsyncSession,
    organization_id: int,
    context: tuple[models.SchedulerSchoolYear, SchedulerVersionV1, ZoneInfo],
    item: Mapping,
) -> tuple[int, ...]:
    """Member classes of the item's logical lesson, ``item`` class for plain ones."""
    lesson = await db.get(SchedulerLessonV1, item["lesson_db_id"])
    if lesson is None:
        return (item["class_id"],)
    year, version, _ = context
    members = (
        await _joint_members_for_keys(db, organization_id, year.id, version.id, {lesson.stable_key})
    ).get(lesson.stable_key, [])
    class_ids = tuple(sorted(member["class_id"] for member in members))
    return class_ids or (item["class_id"],)


async def _link_class_rows(
    db: AsyncSession, organization_id: int, subject_id: int, class_ids: Sequence[int]
) -> list:
    rows = await db.execute(
        select(models.ClassSubjectLink.id, models.ClassSubjectLink.class_id)
        .join(
            models.Class,
            and_(
                models.Class.organization_id == organization_id,
                models.Class.id == models.ClassSubjectLink.class_id,
            ),
        )
        .where(
            models.ClassSubjectLink.organization_id == organization_id,
            models.ClassSubjectLink.subject_id == subject_id,
            models.ClassSubjectLink.class_id.in_(sorted(set(class_ids))),
            models.ClassSubjectLink.grade_level == models.Class.grade_level,
        )
    )
    return rows.all()


async def _joint_group_modules(db: AsyncSession, organization_id: int, group_id: int) -> set[int]:
    rows = await db.scalars(
        select(models.joint_lesson_group_module.c.module_id).where(
            models.joint_lesson_group_module.c.organization_id == organization_id,
            models.joint_lesson_group_module.c.group_id == group_id,
        )
    )
    return set(rows.all())


async def _joint_group_for_classes(
    db: AsyncSession, organization_id: int, subject_id: int, class_ids: Sequence[int]
) -> int | None:
    """A joint group of the subject with exactly these member classes (J14)."""
    link_rows = await _link_class_rows(db, organization_id, subject_id, class_ids)
    link_class = {row.id: row.class_id for row in link_rows}
    if not link_class:
        return None
    member_rows = (
        await db.execute(
            select(
                models.joint_lesson_group_member.c.group_id,
                models.joint_lesson_group_member.c.class_subject_link_id,
            ).where(
                models.joint_lesson_group_member.c.organization_id == organization_id,
                models.joint_lesson_group_member.c.class_subject_link_id.in_(list(link_class)),
            )
        )
    ).all()
    groups: dict[int, set[int]] = defaultdict(set)
    for group_id, link_id in member_rows:
        groups[group_id].add(link_class[link_id])
    target = set(class_ids)
    for group_id, classes in groups.items():
        if classes != target:
            continue
        group = await db.get(models.JointLessonGroup, group_id)
        if (
            group is not None
            and group.organization_id == organization_id
            and group.subject_id == subject_id
        ):
            return group_id
    return None


async def _joint_group_containing_class(
    db: AsyncSession, organization_id: int, subject_id: int, class_id: int
) -> int | None:
    """A joint group of the subject that contains this class (J15)."""
    link_rows = await _link_class_rows(db, organization_id, subject_id, (class_id,))
    link_class = {row.id: row.class_id for row in link_rows}
    if not link_class:
        return None
    member_rows = (
        await db.execute(
            select(models.joint_lesson_group_member.c.group_id).where(
                models.joint_lesson_group_member.c.organization_id == organization_id,
                models.joint_lesson_group_member.c.class_subject_link_id.in_(list(link_class)),
            )
        )
    ).all()
    for (group_id,) in member_rows:
        group = await db.get(models.JointLessonGroup, group_id)
        if (
            group is not None
            and group.organization_id == organization_id
            and group.subject_id == subject_id
        ):
            return group_id
    return None


async def _next_residual_is_joint(
    db: AsyncSession,
    organization_id: int,
    year_id: int,
    subject_id: int,
    class_id: int,
    teacher_id: int,
    joint_module_ids: set[int],
) -> bool:
    """True when the next module with missing minutes of this teacher in the class is joint.

    A class subject has one assignment per teacher, and a substitute takes the
    minutes of its own assignment only.
    """
    assignment = await db.scalar(
        select(CurricularAssignment).where(
            CurricularAssignment.organization_id == organization_id,
            CurricularAssignment.school_year_id == year_id,
            CurricularAssignment.class_id == class_id,
            CurricularAssignment.subject_id == subject_id,
            CurricularAssignment.teacher_id == teacher_id,
        )
    )
    if assignment is None:
        return False
    planning, executed = await load_planning_requirements(db, organization_id, [assignment.id])
    modules = planning.get(assignment.id, ())
    completed = executed.get(assignment.id, {})
    target = next(
        (
            module.module_id
            for module in modules
            if completed.get(module.module_id, 0) < module.required_minutes
        ),
        None,
    )
    return target is not None and target in joint_module_ids


async def _joint_residual_minutes(
    db: AsyncSession,
    organization_id: int,
    year_id: int,
    subject_id: int,
    class_ids: Sequence[int],
    teacher_id: int,
    joint_module_ids: set[int],
) -> int:
    """Joint residual of the group: requirement minus the joint progress (J14).

    Only the assignments of the substitute teacher count, one per member class.
    """
    assignments = (
        await db.scalars(
            select(CurricularAssignment).where(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == year_id,
                CurricularAssignment.class_id.in_(sorted(set(class_ids))),
                CurricularAssignment.subject_id == subject_id,
                CurricularAssignment.teacher_id == teacher_id,
            )
        )
    ).all()
    if not assignments:
        return 0
    planning, executed = await load_planning_requirements(
        db, organization_id, [assignment.id for assignment in assignments]
    )
    required: dict[int, int] = {}
    for assignment in assignments:
        for module in planning.get(assignment.id, ()):
            if module.module_id in joint_module_ids:
                required.setdefault(module.module_id, module.required_minutes)
    progress = {
        module_id: max(
            (executed.get(assignment.id, {}).get(module_id, 0) for assignment in assignments),
            default=0,
        )
        for module_id in joint_module_ids
    }
    return sum(
        max(0, required.get(module_id, 0) - progress.get(module_id, 0))
        for module_id in joint_module_ids
    )


async def _availability_exclusions(
    db: AsyncSession,
    organization_id: int,
    teacher: models.Teacher,
    lesson: SchedulerLessonV1,
    item: Mapping,
    zone: ZoneInfo,
    week_context: _SubstituteWeekContext,
) -> list[dict]:
    """A submitted teacher is excluded on a blank cell or over their own lunch (W06, W08).

    Adicionais and Cargos do not exclude, and a teacher who did not submit is free.
    """
    week = alternation_week(lesson.school_date, teacher.availability_alternation_start)
    swapped_days = week_context.rule_effects(
        week_context.school_rules,
        LessonScope(0, teacher.id, None, ()),
        (lesson.school_date,),
    ).swapped_days
    building_id = next(
        (
            block.building_id
            for block in week_context.grid_by_day.get(lesson.school_date, ())
            if block.timeslot_id == item["timeslot_id"]
        ),
        None,
    )
    mark_day, mark_timeslot_id = week_context.marked_cell(
        swapped_days, teacher.id, lesson.school_date, item["timeslot_id"], building_id
    )
    score = await db.scalar(
        select(models.Availability.score).where(
            models.Availability.organization_id == organization_id,
            models.Availability.teacher_id == teacher.id,
            models.Availability.timeslot_id == mark_timeslot_id,
            models.Availability.week
            == alternation_week(mark_day, teacher.availability_alternation_start),
        )
    )
    exclusions: list[dict] = []
    if mark_at(teacher.availability_submitted, score) is AvailabilityMark.BLANK:
        exclusions.append(
            _substitution_exclusion(
                "unavailable",
                "O professor deixou este bloco em branco na sua disponibilidade.",
                "availability",
            )
        )
    lunch_start = await db.scalar(
        select(models.TeacherLunchPreference.start_time).where(
            models.TeacherLunchPreference.organization_id == organization_id,
            models.TeacherLunchPreference.teacher_id == teacher.id,
            models.TeacherLunchPreference.weekday == lesson.school_date.weekday(),
            models.TeacherLunchPreference.week == week,
        )
    )
    minimum = await _school_lunch_minimum(db, organization_id)
    if lunch_start is not None and minimum is not None:
        local_start, local_end = local_times(lesson, zone)
        begin = lunch_start.hour * 60 + lunch_start.minute
        if (
            local_start.hour * 60 + local_start.minute < begin + minimum
            and begin < local_end.hour * 60 + local_end.minute
        ):
            exclusions.append(
                _substitution_exclusion(
                    "teacher_lunch",
                    "A aula sobrepõe-se ao almoço escolhido pelo professor.",
                    "availability",
                )
            )
    return exclusions


async def _school_lunch_minimum(db: AsyncSession, organization_id: int) -> int | None:
    """The school lunch rule's minimum, or None when the rule is off."""
    row = (
        await db.execute(
            select(
                models.OrganizationGridSettings.lunch_window_start,
                models.OrganizationGridSettings.lunch_window_end,
                models.OrganizationGridSettings.lunch_min_duration_minutes,
            ).where(models.OrganizationGridSettings.organization_id == organization_id)
        )
    ).first()
    if row is None or any(value is None for value in row):
        return None
    return row.lunch_min_duration_minutes


async def _week_blocked_dates(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    monday: date,
    sunday: date,
) -> frozenset[date]:
    events = (
        await db.scalars(
            select(models.SchoolCalendarEvent).where(
                models.SchoolCalendarEvent.organization_id == organization_id,
                models.SchoolCalendarEvent.end_date >= monday,
                models.SchoolCalendarEvent.start_date <= sunday,
                models.SchoolCalendarEvent.applies_to_school_year(year.start_date.year),
            )
        )
    ).all()
    blocked: set[date] = set()
    for event in events:
        if str(getattr(event.event_type, "value", event.event_type)) == (
            INTERNSHIP_FLOW_EVENT_TYPE
        ):
            continue
        blocked.update(
            day
            for day in event_dates({"start_date": event.start_date, "end_date": event.end_date})
            if monday <= day <= sunday
        )
    return frozenset(blocked)


@dataclass(frozen=True)
class _WeekGridBlock:
    timeslot_id: int
    building_id: int | None
    day_of_week: int
    start_minute: int
    end_minute: int


@dataclass(frozen=True)
class _RoomFact:
    id: int
    room_type_id: int
    capacity: int
    computers: int
    building_id: int | None
    archived: bool


@dataclass(frozen=True)
class _SubstituteWeekContext:
    """Week-level data loaded once for every candidate of one substitute lookup."""

    monday: date
    sunday: date
    iso_year: int
    iso_week: int
    timezone_name: str
    week_start: date
    week_end: date
    weeks_per_year: int
    margin_percent: int
    lunch_minimum: int | None
    grid_by_day: Mapping[date, tuple[_WeekGridBlock, ...]]
    blocked_dates: frozenset[date]
    meetings: tuple[tuple[date, time, time, int | None, str, frozenset[int]], ...]
    role_rows_by_teacher: Mapping[int, tuple[TeacherRole, ...]]
    slot_templates_by_teacher: Mapping[int, tuple[tuple[int, int, time, time], ...]]
    availability_by_teacher: Mapping[int, frozenset[tuple[int, int]]]
    lunch_preferences_by_teacher: Mapping[int, Mapping[tuple[int, int], time]]
    constraint_days: Mapping[int, frozenset[int]]
    constraint_dates: Mapping[int, frozenset[date]]
    constraint_timeslots: Mapping[int, frozenset[int]]
    constraint_date_timeslots: Mapping[int, frozenset[tuple[date, int]]]
    published_intervals_by_teacher: Mapping[int, tuple[tuple[date, int, int], ...]]
    block_intervals_by_teacher: Mapping[int, tuple[tuple[date, int, int], ...]]
    school_rules: tuple[SchoolRule, ...]
    has_buildings: bool
    class_building_ids: Mapping[int, int]
    class_building_days: tuple[ClassBuildingDayRule, ...]
    # id -> (grid version, start, end), and (grid version, weekday, start, end) -> id.
    timeslot_keys: Mapping[int, tuple[int | None, time, time]]
    timeslot_by_key: Mapping[tuple[int | None, int, time, time], int]
    # teacher -> (class ids, date, minutes, local start) of each lesson of the week (W11).
    teaching_by_teacher: Mapping[int, tuple[tuple[tuple[int, ...], date, int, time], ...]] = field(
        default_factory=dict
    )
    # Candidate-independent room facts loaded once per request (S14b).
    rooms: tuple[_RoomFact, ...] = ()
    room_courses: Mapping[int, frozenset[int]] = field(default_factory=dict)
    class_sizes: Mapping[int, int] = field(default_factory=dict)
    class_courses: Mapping[int, int] = field(default_factory=dict)
    class_home_rooms: Mapping[int, int] = field(default_factory=dict)
    specific_rooms: Mapping[tuple[int, int], frozenset[int]] = field(default_factory=dict)
    normal_room_types: frozenset[int] = frozenset()
    room_rules: tuple[SchoolRule, ...] = ()
    rule_names: Mapping[tuple[TargetKind, int], str] = field(default_factory=dict)
    occupied_rooms: frozenset[int] = frozenset()
    group_lessons: tuple[StoredGroupLesson, ...] = ()
    shared_room_ids: frozenset[int] = frozenset()
    # The room type of the subject that the published lesson was planned for.
    planned_room_type_id: int | None = None
    lesson_blocks: tuple[tuple[int, int, int | None], ...] = ()
    joint_member_log_ids: tuple[int, ...] = ()
    joint_member_class_ids: tuple[int, ...] = ()
    # (subject, date) -> (stable key, local start minute, local end minute) of its lessons.
    subject_intervals_by_day: Mapping[tuple[int, date], tuple[tuple[str | None, int, int], ...]] = (
        field(default_factory=dict)
    )
    version_id: int = 0

    def rule_effects(
        self, rules: Iterable[SchoolRule], lesson: LessonScope, dates: tuple[date, ...]
    ) -> RuleEffects:
        """The school rules applied to one hypothetical lesson, as the snapshot does."""
        return translate_rules(
            rules,
            RuleScope(
                timezone_name=self.timezone_name,
                dates=dates,
                assignments=(lesson,),
                building_on=partial(
                    building_of_class_on, self.class_building_days, self.class_building_ids
                ),
                has_buildings=self.has_buildings,
            ),
        )

    def marked_cell(
        self,
        swapped_days: SwappedDays,
        teacher_id: int,
        day: date,
        timeslot_id: int,
        building_id: int | None,
    ) -> tuple[date, int | None]:
        """Date and timeslot whose availability mark counts for ``timeslot_id`` on ``day``."""
        source = swapped_days.get(
            (teacher_id, day, building_id), swapped_days.get((teacher_id, day, None))
        )
        if source is None:
            return day, timeslot_id
        key = self.timeslot_keys.get(timeslot_id)
        if key is None:
            return source, None
        grid_version_id, start, end = key
        return source, self.timeslot_by_key.get((grid_version_id, source.weekday(), start, end))


async def _substitute_week_context(
    db: AsyncSession,
    organization_id: int,
    context: tuple[models.SchedulerSchoolYear, SchedulerVersionV1, ZoneInfo],
    lesson: SchedulerLessonV1,
) -> _SubstituteWeekContext:
    year, version, zone = context
    iso_year, iso_week = iso_week_of(lesson.school_date)
    monday = date.fromisocalendar(iso_year, iso_week, 1)
    sunday = monday + timedelta(days=6)
    buildings = (
        await db.scalars(
            select(models.SchoolBuilding)
            .where(models.SchoolBuilding.organization_id == organization_id)
            .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
        )
    ).all()
    grid_versions = (
        await db.scalars(
            select(models.GridVersion)
            .where(models.GridVersion.organization_id == organization_id)
            .order_by(models.GridVersion.effective_date, models.GridVersion.id)
        )
    ).all()
    timeslots = (
        await db.scalars(
            select(models.Timeslot)
            .where(models.Timeslot.organization_id == organization_id)
            .order_by(models.Timeslot.day_of_week, models.Timeslot.start_time, models.Timeslot.id)
        )
    ).all()
    settings = await db.scalar(
        select(models.OrganizationGridSettings).where(
            models.OrganizationGridSettings.organization_id == organization_id
        )
    )
    weeks_per_year = (
        DEFAULT_ROLE_WEEKS_PER_YEAR if settings is None else settings.role_weeks_per_year
    )
    margin_percent = (
        DEFAULT_ROLE_MARGIN_PERCENT if settings is None else settings.role_margin_percent
    )
    lunch_minimum = (
        settings.lunch_min_duration_minutes
        if settings is not None
        and settings.lunch_window_start is not None
        and settings.lunch_window_end is not None
        and settings.lunch_min_duration_minutes is not None
        else None
    )
    slots_by_version: dict[int, list[models.Timeslot]] = defaultdict(list)
    for slot in timeslots:
        if slot.grid_version_id is not None:
            slots_by_version[slot.grid_version_id].append(slot)
    legacy_slots = [slot for slot in timeslots if slot.grid_version_id is None]
    references_by_building: dict[int, list[GridVersionRef]] = defaultdict(list)
    version_by_id = {row.id: row for row in grid_versions}
    for row in grid_versions:
        if row.building_id is not None:
            references_by_building[row.building_id].append(
                GridVersionRef(
                    id=row.id,
                    effective_date=row.effective_date,
                    state=row.state.value,
                )
            )

    def active_version(building_id: int, day: date) -> models.GridVersion | None:
        selected_id = select_effective_grid_version(
            references_by_building.get(building_id, ()), day
        )
        return version_by_id.get(selected_id) if selected_id is not None else None

    def blocks_for_day(day: date) -> tuple[_WeekGridBlock, ...]:
        chosen: list[tuple[models.Timeslot, int | None]] = []
        if len(buildings) <= 1:
            building = buildings[0] if buildings else None
            version_row = active_version(building.id, day) if building is not None else None
            version_slots = (
                slots_by_version.get(version_row.id, []) if version_row is not None else []
            )
            for slot in version_slots or legacy_slots:
                chosen.append((slot, None))
        else:
            for index, building in enumerate(buildings):
                if not building.has_own_grid:
                    continue
                version_row = active_version(building.id, day)
                version_slots = (
                    slots_by_version.get(version_row.id, []) if version_row is not None else []
                )
                if not version_slots and index == 0:
                    version_slots = legacy_slots
                chosen.extend((slot, building.id) for slot in version_slots)
        return tuple(
            _WeekGridBlock(
                timeslot_id=slot.id,
                building_id=building_id,
                day_of_week=slot.day_of_week,
                start_minute=slot.start_time.hour * 60 + slot.start_time.minute,
                end_minute=slot.end_time.hour * 60 + slot.end_time.minute,
            )
            for slot, building_id in chosen
            if slot.day_of_week == day.weekday()
        )

    grid_by_day = {
        monday + timedelta(days=offset): blocks_for_day(monday + timedelta(days=offset))
        for offset in range(7)
    }
    blocked_dates = await _week_blocked_dates(db, organization_id, year, monday, sunday)
    meeting_rows = (
        await db.scalars(
            select(models.SchoolMeeting)
            .where(
                models.SchoolMeeting.organization_id == organization_id,
                models.SchoolMeeting.date >= monday,
                models.SchoolMeeting.date <= sunday,
            )
            .order_by(
                models.SchoolMeeting.date,
                models.SchoolMeeting.start_time,
                models.SchoolMeeting.id,
            )
        )
    ).all()
    listed_by_meeting: dict[int, set[int]] = defaultdict(set)
    if meeting_rows:
        attendee_rows = (
            await db.execute(
                select(
                    models.SchoolMeetingTeacher.meeting_id,
                    models.SchoolMeetingTeacher.teacher_id,
                ).where(
                    models.SchoolMeetingTeacher.organization_id == organization_id,
                    models.SchoolMeetingTeacher.meeting_id.in_([row.id for row in meeting_rows]),
                )
            )
        ).all()
        for meeting_id, teacher_id in attendee_rows:
            listed_by_meeting[meeting_id].add(teacher_id)
    meetings = tuple(
        (
            row.date,
            row.start_time,
            row.end_time,
            row.role_type_id,
            row.participant_mode,
            frozenset(listed_by_meeting.get(row.id, set())),
        )
        for row in meeting_rows
    )
    role_rows = (
        await db.scalars(
            select(models.TeacherRole)
            .where(models.TeacherRole.organization_id == organization_id)
            .order_by(models.TeacherRole.id)
        )
    ).all()
    role_rows_by_teacher: dict[int, list[TeacherRole]] = defaultdict(list)
    for row in role_rows:
        role_rows_by_teacher[row.teacher_id].append(
            TeacherRole(
                teacher_id=row.teacher_id,
                role_type_id=row.role_type_id,
                annual_minutes=row.annual_minutes,
                protected=row.protected,
            )
        )
    slot_rows = (
        (
            await db.execute(
                select(
                    models.TeacherRole.teacher_id,
                    models.TeacherRoleSlot.week,
                    models.Timeslot.day_of_week,
                    models.Timeslot.start_time,
                    models.Timeslot.end_time,
                )
                .join(
                    models.TeacherRole,
                    and_(
                        models.TeacherRole.organization_id == organization_id,
                        models.TeacherRole.id == models.TeacherRoleSlot.teacher_role_id,
                    ),
                )
                .join(
                    models.Timeslot,
                    and_(
                        models.Timeslot.organization_id == organization_id,
                        models.Timeslot.id == models.TeacherRoleSlot.timeslot_id,
                    ),
                )
                .where(
                    models.TeacherRoleSlot.organization_id == organization_id,
                    models.TeacherRole.protected.is_(True),
                )
                .order_by(models.TeacherRoleSlot.id)
            )
        ).all()
        if role_rows
        else []
    )
    slot_templates_by_teacher: dict[int, list[tuple[int, int, time, time]]] = defaultdict(list)
    for teacher_id, week, weekday, start_time, end_time in slot_rows:
        slot_templates_by_teacher[teacher_id].append((week, weekday, start_time, end_time))
    availability_rows = (
        await db.execute(
            select(
                models.Availability.teacher_id,
                models.Availability.week,
                models.Availability.timeslot_id,
            ).where(models.Availability.organization_id == organization_id)
        )
    ).all()
    availability_by_teacher: dict[int, set[tuple[int, int]]] = defaultdict(set)
    for teacher_id, week, timeslot_id in availability_rows:
        availability_by_teacher[teacher_id].add((week, timeslot_id))
    lunch_rows = (
        await db.execute(
            select(
                models.TeacherLunchPreference.teacher_id,
                models.TeacherLunchPreference.weekday,
                models.TeacherLunchPreference.week,
                models.TeacherLunchPreference.start_time,
            ).where(models.TeacherLunchPreference.organization_id == organization_id)
        )
    ).all()
    lunch_preferences_by_teacher: dict[int, dict[tuple[int, int], time]] = defaultdict(dict)
    for teacher_id, weekday, week, start_time in lunch_rows:
        lunch_preferences_by_teacher[teacher_id][(weekday, week)] = start_time
    constraint_days: dict[int, set[int]] = defaultdict(set)
    constraint_dates: dict[int, set[date]] = defaultdict(set)
    constraint_timeslots: dict[int, set[int]] = defaultdict(set)
    constraint_date_timeslots: dict[int, set[tuple[date, int]]] = defaultdict(set)
    constraint_rows = (
        await db.scalars(
            select(models.Constraint).where(models.Constraint.organization_id == organization_id)
        )
    ).all()
    parsed_constraints = SchoolConstraintPolicy.parse(constraint_rows)
    policy = parsed_constraints.policy
    specific_rooms = {} if policy is None else dict(policy.specific_rooms)
    if policy is not None:
        for teacher_id, weekday in policy.teacher_unavailable_days:
            constraint_days[teacher_id].add(weekday)
        for teacher_id, blocked_date in policy.teacher_unavailable_dates:
            constraint_dates[teacher_id].add(blocked_date)
        for teacher_id, timeslot_id in policy.teacher_unavailable_timeslots:
            constraint_timeslots[teacher_id].add(timeslot_id)
        for teacher_id, blocked_date, timeslot_id in policy.teacher_unavailable_date_slots:
            constraint_date_timeslots[teacher_id].add((blocked_date, timeslot_id))
    class_rows = (
        await db.execute(
            select(
                models.Class.id,
                models.Class.building_id,
                models.Class.size,
                models.Class.course_id,
                models.Class.home_room_id,
            ).where(models.Class.organization_id == organization_id)
        )
    ).all()
    class_building_ids = {
        row.id: row.building_id for row in class_rows if row.building_id is not None
    }
    class_sizes = {row.id: row.size for row in class_rows}
    class_courses = {row.id: row.course_id for row in class_rows if row.course_id is not None}
    class_home_rooms = {
        row.id: row.home_room_id for row in class_rows if row.home_room_id is not None
    }
    room_rows = (
        await db.scalars(
            select(models.Room)
            .where(models.Room.organization_id == organization_id)
            .order_by(models.Room.id)
        )
    ).all()
    rooms = tuple(
        _RoomFact(
            row.id,
            row.room_type_id,
            row.capacity,
            row.computers,
            row.building_id,
            row.is_archived,
        )
        for row in room_rows
    )
    room_course_rows = (
        await db.execute(
            select(models.RoomCourse.room_id, models.RoomCourse.course_id).where(
                models.RoomCourse.organization_id == organization_id
            )
        )
    ).all()
    room_course_map: dict[int, set[int]] = defaultdict(set)
    for room_id, course_id in room_course_rows:
        room_course_map[room_id].add(course_id)
    room_courses = {room_id: frozenset(values) for room_id, values in room_course_map.items()}
    normal_room_types = frozenset(
        (
            await db.scalars(
                select(models.SchoolRoomType.id).where(
                    models.SchoolRoomType.organization_id == organization_id,
                    models.SchoolRoomType.is_normal.is_(True),
                )
            )
        ).all()
    )
    joint_members = (
        await _joint_members_for_keys(db, organization_id, year.id, version.id, {lesson.stable_key})
    ).get(lesson.stable_key, [])
    joint_member_log_ids = tuple(
        member["log"].id for member in joint_members if member["log"] is not None
    )
    joint_member_class_ids = tuple(sorted({member["class_id"] for member in joint_members}))
    school_rules = await load_school_rules(db, organization_id)
    room_rules = tuple(rule for rule in school_rules if rule.kind in _ROOM_RULE_KINDS)
    rule_names = (
        {
            key: info.name
            for key, info in (await load_target_directory(db, organization_id, room_rules)).items()
        }
        if room_rules
        else {}
    )
    group_lessons = await read_group_lessons(
        db, organization_id, year.id, version.id, dates=(monday, sunday, zone)
    )
    occupied_rooms = frozenset(
        row.room_id
        for row in group_lessons
        if row.starts_at < lesson.ends_at and row.ends_at > lesson.starts_at
    ) | frozenset(
        (
            await db.scalars(
                select(SchedulerLessonV1.room_id).where(
                    SchedulerLessonV1.organization_id == organization_id,
                    SchedulerLessonV1.version_id == version.id,
                    SchedulerLessonV1.school_date == lesson.school_date,
                    SchedulerLessonV1.starts_at < lesson.ends_at,
                    SchedulerLessonV1.ends_at > lesson.starts_at,
                    SchedulerLessonV1.stable_key != lesson.stable_key,
                )
            )
        ).all()
    )
    planned_room_type_id = await db.scalar(
        select(models.Subject.room_type_id)
        .join(CurricularAssignment, CurricularAssignment.subject_id == models.Subject.id)
        .where(
            models.Subject.organization_id == organization_id,
            CurricularAssignment.organization_id == organization_id,
            CurricularAssignment.id == lesson.assignment_id,
        )
    )
    lesson_block_rows = (
        await db.execute(
            select(
                models.OperationalScheduleBlock.timeslot_id,
                models.OperationalScheduleBlock.room_id,
                models.OperationalScheduleBlock.source_v1_lesson_log_id,
            ).where(
                models.OperationalScheduleBlock.organization_id == organization_id,
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
                models.OperationalScheduleBlock.date == lesson.school_date,
            )
        )
    ).all()
    lesson_blocks = tuple(
        (row.timeslot_id, row.room_id, row.source_v1_lesson_log_id) for row in lesson_block_rows
    )
    withdrawn = select(SchedulerLessonLogV1.lesson_id).where(
        SchedulerLessonLogV1.organization_id == organization_id,
        SchedulerLessonLogV1.withdrawn_at.is_not(None),
    )
    substituted_stable_keys = (
        select(SchedulerLessonV1.stable_key)
        .join(
            SchedulerLessonLogV1,
            and_(
                SchedulerLessonLogV1.organization_id == organization_id,
                or_(
                    SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id,
                    SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.source_lesson_id,
                ),
            ),
        )
        .join(
            models.OperationalScheduleBlock,
            and_(
                models.OperationalScheduleBlock.organization_id == organization_id,
                models.OperationalScheduleBlock.source_v1_lesson_log_id == SchedulerLessonLogV1.id,
            ),
        )
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.school_year_id == year.id,
            SchedulerLessonV1.version_id == version.id,
            models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
        )
    )
    lesson_rows = (
        await db.execute(
            select(
                SchedulerLessonV1.stable_key,
                SchedulerLessonV1.teacher_id,
                SchedulerLessonV1.school_date,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.ends_at,
                CurricularAssignment.subject_id,
                CurricularAssignment.class_id,
            )
            .join(
                CurricularAssignment,
                and_(
                    CurricularAssignment.organization_id == organization_id,
                    CurricularAssignment.id == SchedulerLessonV1.assignment_id,
                ),
            )
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.school_year_id == year.id,
                SchedulerLessonV1.version_id == version.id,
                SchedulerLessonV1.school_date >= monday,
                SchedulerLessonV1.school_date <= sunday,
                SchedulerLessonV1.id.not_in(withdrawn),
                SchedulerLessonV1.stable_key.not_in(substituted_stable_keys),
                ~lesson_not_taught(organization_id),
            )
        )
    ).all()
    published_intervals_by_teacher: dict[int, list[tuple[date, int, int]]] = defaultdict(list)
    seen_stable_keys: set[str] = set()
    classes_by_key: dict[str, set[int]] = defaultdict(set)
    for stable_key, *_, class_id in lesson_rows:
        classes_by_key[stable_key].add(class_id)
    teaching_by_teacher: dict[int, list[tuple[tuple[int, ...], date, int]]] = defaultdict(list)
    subject_intervals_by_day: dict[tuple[int, date], list[tuple[str | None, int, int]]] = (
        defaultdict(list)
    )
    for (
        stable_key,
        teacher_id,
        school_date,
        starts_at,
        ends_at,
        subject_id,
        _class_id,
    ) in lesson_rows:
        if stable_key in seen_stable_keys:
            continue
        seen_stable_keys.add(stable_key)
        start_local = starts_at.astimezone(zone)
        end_local = ends_at.astimezone(zone)
        teaching_by_teacher[teacher_id].append(
            (
                tuple(sorted(classes_by_key[stable_key])),
                school_date,
                int((ends_at - starts_at).total_seconds() // 60),
                start_local.time(),
            )
        )
        published_intervals_by_teacher[teacher_id].append(
            (
                school_date,
                start_local.hour * 60 + start_local.minute,
                end_local.hour * 60 + end_local.minute,
            )
        )
        subject_intervals_by_day[(subject_id, school_date)].append(
            (
                stable_key,
                start_local.hour * 60 + start_local.minute,
                end_local.hour * 60 + end_local.minute,
            )
        )
    block_rows = (
        await db.execute(
            select(
                models.OperationalScheduleBlock.teacher_id,
                models.OperationalScheduleBlock.subject_id,
                models.OperationalScheduleBlock.date,
                models.Timeslot.start_time,
                models.Timeslot.end_time,
                models.OperationalScheduleBlock.class_id,
                SchedulerLessonV1.stable_key,
            )
            .join(
                models.Timeslot,
                and_(
                    models.Timeslot.organization_id == organization_id,
                    models.Timeslot.id == models.OperationalScheduleBlock.timeslot_id,
                ),
            )
            .outerjoin(
                SchedulerLessonLogV1,
                and_(
                    SchedulerLessonLogV1.organization_id == organization_id,
                    SchedulerLessonLogV1.id
                    == models.OperationalScheduleBlock.source_v1_lesson_log_id,
                ),
            )
            .outerjoin(
                SchedulerLessonV1,
                and_(
                    SchedulerLessonV1.organization_id == organization_id,
                    SchedulerLessonV1.id == SchedulerLessonLogV1.lesson_id,
                ),
            )
            .where(
                models.OperationalScheduleBlock.organization_id == organization_id,
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
                models.OperationalScheduleBlock.date >= monday,
                models.OperationalScheduleBlock.date <= sunday,
            )
        )
    ).all()
    block_intervals_by_teacher: dict[int, list[tuple[date, int, int]]] = defaultdict(list)
    # A joint substitution has one block per class and counts once.
    block_classes: dict[tuple[int, int, date, time, time, str | None], set[int]] = defaultdict(set)
    for (
        teacher_id,
        subject_id,
        block_date,
        start_time,
        end_time,
        class_id,
        stable_key,
    ) in block_rows:
        block_classes[(teacher_id, subject_id, block_date, start_time, end_time, stable_key)].add(
            class_id
        )
    for (
        teacher_id,
        subject_id,
        block_date,
        start_time,
        end_time,
        stable_key,
    ), classes in block_classes.items():
        teaching_by_teacher[teacher_id].append(
            (
                tuple(sorted(classes)),
                block_date,
                (end_time.hour - start_time.hour) * 60 + end_time.minute - start_time.minute,
                start_time,
            )
        )
        interval = (
            start_time.hour * 60 + start_time.minute,
            end_time.hour * 60 + end_time.minute,
        )
        block_intervals_by_teacher[teacher_id].append((block_date, *interval))
        subject_intervals_by_day[(subject_id, block_date)].append((stable_key, *interval))
    # A group lesson counts for its teacher and its subject like any other lesson.
    for row in group_lessons:
        start_local, end_local = row.starts_at.astimezone(zone), row.ends_at.astimezone(zone)
        school_date = start_local.date()
        interval = (
            start_local.hour * 60 + start_local.minute,
            end_local.hour * 60 + end_local.minute,
        )
        teaching_by_teacher[row.teacher_id].append(
            (row.class_ids, school_date, interval[1] - interval[0], start_local.time())
        )
        published_intervals_by_teacher[row.teacher_id].append((school_date, *interval))
        if row.subject_id is not None:
            subject_intervals_by_day[(row.subject_id, school_date)].append(
                (row.stable_key, *interval)
            )
    return _SubstituteWeekContext(
        group_lessons=tuple(group_lessons),
        teaching_by_teacher={key: tuple(rows) for key, rows in teaching_by_teacher.items()},
        subject_intervals_by_day={
            key: tuple(rows) for key, rows in subject_intervals_by_day.items()
        },
        version_id=version.id,
        monday=monday,
        sunday=sunday,
        iso_year=iso_year,
        iso_week=iso_week,
        timezone_name=year.timezone,
        week_start=year.start_date,
        week_end=year.hard_end_date,
        weeks_per_year=weeks_per_year,
        margin_percent=margin_percent,
        lunch_minimum=lunch_minimum,
        grid_by_day=grid_by_day,
        blocked_dates=blocked_dates,
        meetings=meetings,
        role_rows_by_teacher={
            teacher_id: tuple(rows) for teacher_id, rows in role_rows_by_teacher.items()
        },
        slot_templates_by_teacher={
            teacher_id: tuple(rows) for teacher_id, rows in slot_templates_by_teacher.items()
        },
        availability_by_teacher={
            teacher_id: frozenset(rows) for teacher_id, rows in availability_by_teacher.items()
        },
        lunch_preferences_by_teacher={
            teacher_id: dict(rows) for teacher_id, rows in lunch_preferences_by_teacher.items()
        },
        constraint_days={key: frozenset(rows) for key, rows in constraint_days.items()},
        constraint_dates={key: frozenset(rows) for key, rows in constraint_dates.items()},
        constraint_timeslots={key: frozenset(rows) for key, rows in constraint_timeslots.items()},
        constraint_date_timeslots={
            key: frozenset(rows) for key, rows in constraint_date_timeslots.items()
        },
        published_intervals_by_teacher={
            key: tuple(rows) for key, rows in published_intervals_by_teacher.items()
        },
        block_intervals_by_teacher={
            key: tuple(rows) for key, rows in block_intervals_by_teacher.items()
        },
        school_rules=school_rules,
        has_buildings=len(buildings) > 1,
        class_building_ids=class_building_ids,
        class_building_days=await load_class_building_days(db, organization_id),
        rooms=rooms,
        room_courses=room_courses,
        class_sizes=class_sizes,
        class_courses=class_courses,
        class_home_rooms=class_home_rooms,
        specific_rooms=specific_rooms,
        normal_room_types=normal_room_types,
        room_rules=room_rules,
        rule_names=rule_names,
        occupied_rooms=occupied_rooms,
        shared_room_ids=await load_shared_room_ids(db, organization_id),
        planned_room_type_id=planned_room_type_id,
        lesson_blocks=lesson_blocks,
        joint_member_log_ids=joint_member_log_ids,
        joint_member_class_ids=joint_member_class_ids,
        timeslot_keys={
            slot.id: (slot.grid_version_id, slot.start_time, slot.end_time) for slot in timeslots
        },
        timeslot_by_key={
            (slot.grid_version_id, slot.day_of_week, slot.start_time, slot.end_time): slot.id
            for slot in timeslots
        },
    )


def _teacher_week_meetings(
    week_context: _SubstituteWeekContext, teacher_id: int
) -> tuple[TeacherMeeting, ...]:
    meetings: list[TeacherMeeting] = []
    for (
        school_date,
        start_time,
        end_time,
        role_type_id,
        participant_mode,
        listed,
    ) in week_context.meetings:
        if participant_mode == "ALL":
            participates = True
        elif participant_mode == "LISTED":
            participates = teacher_id in listed
        elif participant_mode == "ALL_EXCEPT":
            participates = teacher_id not in listed
        else:
            participates = False
        if participates:
            meetings.append(
                TeacherMeeting(
                    teacher_id=teacher_id,
                    school_date=school_date,
                    start_local=start_time,
                    end_local=end_time,
                    role_type_id=role_type_id,
                )
            )
    return tuple(meetings)


def _school_rule_exclusions(
    week_context: _SubstituteWeekContext,
    teacher: models.Teacher,
    lesson: SchedulerLessonV1,
    subject_id: int,
    class_ids: Sequence[int],
    zone: ZoneInfo,
) -> list[dict]:
    """A school rule forbids this teacher or this subject at the time of the lesson."""
    # A class-only unavailability is about the lesson itself, not about who gives it.
    effects = week_context.rule_effects(
        (
            rule
            for rule in week_context.school_rules
            if rule.kind is not RuleKind.UNAVAILABLE or rule.ids(TargetKind.TEACHER)
        ),
        LessonScope(0, teacher.id, subject_id, tuple(class_ids)),
        (lesson.school_date,),
    )
    period = normalize_period(
        lesson.school_date, *local_times(lesson, zone), week_context.timezone_name
    )
    blocked = effects.school_rules is not None and effects.school_rules.blocks(0, period)
    if not blocked and not any(row.overlaps(period) for row in effects.unavailable):
        return []
    return [
        _substitution_exclusion(
            "school_rule",
            "Uma regra da escola não permite esta substituição neste horário.",
            "availability",
        )
    ]


def _teacher_limit_exclusions(
    week_context: _SubstituteWeekContext,
    teacher: models.Teacher,
    lesson: SchedulerLessonV1,
    class_ids: Sequence[int],
) -> list[dict]:
    """The lesson must not take the teacher above the week's hours or days (W11)."""
    rules = [
        rule
        for rule in week_context.school_rules
        if rule.kind in (RuleKind.TEACHER_HOURS, RuleKind.TEACHER_DAYS)
    ]
    if not rules:
        return []
    school_days = tuple(
        day
        for day, blocks in week_context.grid_by_day.items()
        if blocks
        and day.weekday() < 5
        and day not in week_context.blocked_dates
        and week_context.week_start <= day <= week_context.week_end
    )
    minutes = int((lesson.ends_at - lesson.starts_at).total_seconds() // 60)
    # Proportional values round to the school's common lesson length, as the snapshot does.
    lengths = Counter(
        block.end_minute - block.start_minute
        for blocks in week_context.grid_by_day.values()
        for block in blocks
    )
    start = lesson.starts_at.astimezone(ZoneInfo(week_context.timezone_name)).time()
    effects = translate_rules(
        rules,
        RuleScope(
            timezone_name=week_context.timezone_name,
            dates=school_days,
            assignments=(),
            building_on=lambda class_id, day: None,
            has_buildings=False,
            lesson_minutes=lengths.most_common(1)[0][0] if lengths else minutes,
        ),
    )
    weeks = TeacherWeeks.of(effects.school_rules)
    if weeks is None:
        return []
    for classes, day, taught, begins in week_context.teaching_by_teacher.get(teacher.id, ()):
        # The block of this very lesson: confirming it again adds nothing.
        if (day, begins) == (lesson.school_date, start) and set(classes) & set(class_ids):
            continue
        weeks.add(teacher.id, classes, day, taught)
    if weeks.refusing(teacher.id, tuple(class_ids), lesson.school_date, minutes) is None:
        return []
    return [
        _substitution_exclusion(
            "school_rule",
            "Uma regra da escola limita as horas ou os dias de aulas deste professor.",
            "availability",
        )
    ]


async def _published_lessons_before(
    db: AsyncSession,
    organization_id: int,
    version_id: int,
    assignment_id: int,
    lesson: SchedulerLessonV1,
) -> tuple[tuple[int, int | None, date, datetime, datetime, int], ...]:
    """Published lessons of an assignment before the replaced lesson, not yet executed."""
    if not version_id:
        return ()
    rows = (
        await db.execute(
            select(
                SchedulerLessonV1.id,
                SchedulerLessonV1.source_lesson_id,
                SchedulerLessonV1.school_date,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.ends_at,
                SchedulerLessonV1.credit_minutes,
            ).where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.version_id == version_id,
                SchedulerLessonV1.assignment_id == assignment_id,
                or_(
                    SchedulerLessonV1.school_date < lesson.school_date,
                    and_(
                        SchedulerLessonV1.school_date == lesson.school_date,
                        SchedulerLessonV1.starts_at < lesson.starts_at,
                    ),
                ),
            )
        )
    ).all()
    if not rows:
        return ()
    lineage = {row[0] for row in rows} | {row[1] for row in rows if row[1] is not None}
    settled = set(
        await db.scalars(
            select(SchedulerLessonLogV1.lesson_id).where(
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.lesson_id.in_(lineage),
                or_(
                    SchedulerLessonLogV1.status.in_(("COMPLETED", "OCCURRENCE")),
                    SchedulerLessonLogV1.withdrawn_at.is_not(None),
                ),
            )
        )
    )
    return tuple(
        row for row in rows if row[0] not in settled and (row[1] is None or row[1] not in settled)
    )


def _future_lesson_from_row(
    lesson_id: int,
    school_date: date,
    starts_at: datetime,
    ends_at: datetime,
    credit_minutes: int,
    zone: ZoneInfo,
) -> FutureLesson:
    start_local = starts_at.astimezone(zone)
    return FutureLesson(
        lesson_id,
        school_date,
        start_local.hour * 60 + start_local.minute,
        int((ends_at - starts_at).total_seconds() // 60),
        credit_minutes,
    )


async def _lesson_module_ids(
    db: AsyncSession,
    organization_id: int,
    version_id: int,
    timezone_name: str,
    assignment_id: int,
    lesson: SchedulerLessonV1,
    modules: Sequence[ModuleRequirement],
    executed: Mapping[int, int],
) -> tuple[int, ...]:
    """Modules a substitute lesson gives, after executed and earlier published credit."""
    zone = ZoneInfo(timezone_name)
    earlier = await _published_lessons_before(
        db, organization_id, version_id, assignment_id, lesson
    )
    futures = [
        _future_lesson_from_row(row[0], row[2], row[3], row[4], row[5], zone)
        for row in earlier
        if row[5] > 0
    ]
    futures.append(
        _future_lesson_from_row(
            lesson.id,
            lesson.school_date,
            lesson.starts_at,
            lesson.ends_at,
            lesson.credit_minutes,
            zone,
        )
    )
    try:
        slices = project_module_slices(
            modules,
            completed_minutes=executed,
            lessons=tuple(futures),
            require_complete=False,
        )
    except ValueError:
        return ()
    return tuple(row.module_id for row in slices if row.lesson_id == lesson.id)


async def _subject_rule_exclusions(
    db: AsyncSession,
    organization_id: int,
    week_context: _SubstituteWeekContext,
    teacher: models.Teacher,
    lesson: SchedulerLessonV1,
    subject_id: int,
    assignments: Sequence[CurricularAssignment],
) -> list[dict]:
    """A substitute neither teaches a held module nor breaks a simultaneous limit."""
    rules = [
        rule
        for rule in week_context.school_rules
        if (rule.kind is RuleKind.NO_LESSONS and rule.ids(TargetKind.MODULE))
        or rule.kind is RuleKind.MAX_SIMULTANEOUS
    ]
    if not rules or not assignments:
        return []
    effects = translate_rules(
        rules,
        RuleScope(
            timezone_name=week_context.timezone_name,
            dates=(lesson.school_date,),
            assignments=tuple(
                LessonScope(row.id, teacher.id, subject_id, (row.class_id,)) for row in assignments
            ),
            building_on=partial(
                building_of_class_on,
                week_context.class_building_days,
                week_context.class_building_ids,
            ),
            has_buildings=week_context.has_buildings,
        ),
    )
    translated = effects.school_rules
    if translated is None:
        return []
    if translated.module_holds:
        required, executed_by_assignment = await load_planning_requirements(
            db, organization_id, [row.id for row in assignments]
        )
        for row in assignments:
            modules = required.get(row.id, ())
            if not modules:
                continue
            holds = [
                hold
                for hold in translated.module_holds
                if hold.assignment_id == row.id and lesson.school_date in hold.days
            ]
            if not holds:
                continue
            module_ids = await _lesson_module_ids(
                db,
                organization_id,
                week_context.version_id,
                week_context.timezone_name,
                row.id,
                lesson,
                modules,
                executed_by_assignment.get(row.id, {}),
            )
            if any(hold.module_id in module_ids for hold in holds):
                return [
                    _substitution_exclusion(
                        "school_rule",
                        "Uma regra da escola não permite dar este módulo neste dia.",
                        "availability",
                    )
                ]
    local_start, local_end = local_times(lesson, ZoneInfo(week_context.timezone_name))
    start_minute = local_start.hour * 60 + local_start.minute
    end_minute = local_end.hour * 60 + local_end.minute
    for limit in translated.simultaneous_limits:
        if not limit.assignment_ids:
            continue
        # MAX_SIMULTANEOUS reaches every assignment of the subject in the
        # organization, and a joint lesson counts once in the week map.
        intervals = [
            (start, end)
            for stable_key, start, end in week_context.subject_intervals_by_day.get(
                (subject_id, lesson.school_date), ()
            )
            if stable_key != lesson.stable_key
        ]
        overlapping = [
            (start, end) for start, end in intervals if start < end_minute and start_minute < end
        ]
        points = {
            start_minute,
            *(start for start, _end in overlapping if start > start_minute),
        }
        for point in sorted(points):
            count = 1 + sum(1 for start, end in overlapping if start <= point < end)
            if count > limit.maximum:
                return [
                    _substitution_exclusion(
                        "school_rule",
                        "Uma regra da escola limita o número de professores desta "
                        "disciplina em simultâneo.",
                        "availability",
                    )
                ]
    return []


def _role_margin(week_context: _SubstituteWeekContext, teacher_id: int) -> int | Fraction:
    """The margin of the teacher's roles this week, as the snapshot computes it."""
    rules = [rule for rule in week_context.school_rules if rule.kind is RuleKind.ROLE_MARGIN]
    if not rules:
        return week_context.margin_percent
    effects = week_context.rule_effects(
        rules,
        LessonScope(0, teacher_id, None, ()),
        tuple(week_context.monday + timedelta(days=offset) for offset in range(5)),
    )
    if effects.school_rules is None:
        return week_context.margin_percent
    return effects.school_rules.margin_percent(
        teacher_id, week_context.iso_year, week_context.iso_week, week_context.margin_percent
    )


def _role_meeting_exclusions(
    week_context: _SubstituteWeekContext,
    teacher: models.Teacher,
    lesson: SchedulerLessonV1,
    zone: ZoneInfo,
) -> list[dict]:
    """Exclude a candidate over a protected role slot, a meeting or the weekly cap (W22)."""
    local_start, local_end = local_times(lesson, zone)
    lesson_period = normalize_period(
        lesson.school_date, local_start, local_end, week_context.timezone_name
    )
    role_rows = week_context.role_rows_by_teacher.get(teacher.id, ())
    slot_templates = week_context.slot_templates_by_teacher.get(teacher.id, ())
    slots = tuple(
        ProtectedRoleSlot(
            teacher_id=teacher.id,
            weekday=weekday,
            start_local=start_time,
            end_local=end_time,
            week=week,
            alternation_start=teacher.availability_alternation_start,
        )
        for week, weekday, start_time, end_time in slot_templates
    )
    meetings = _teacher_week_meetings(week_context, teacher.id)
    exclusions: list[dict] = []
    if any(meeting.overlaps(lesson_period) for meeting in meetings):
        exclusions.append(
            _substitution_exclusion(
                "meeting",
                "O professor participa numa reunião neste horário.",
                "availability",
            )
        )
    role_blocked = False
    if period_forbidden(teacher.id, lesson_period, slots=slots):
        role_blocked = True
        exclusions.append(
            _substitution_exclusion(
                "role",
                "O professor tem um cargo protegido neste horário.",
                "availability",
            )
        )
    if not role_rows or role_blocked:
        return exclusions
    reserved = non_yielding_minutes(
        teacher.id,
        role_rows,
        meetings,
        week_context.iso_year,
        week_context.iso_week,
        weeks_per_year=week_context.weeks_per_year,
        margin_percent=_role_margin(week_context, teacher.id),
    )
    if reserved is None:
        return exclusions
    grid_by_weekday: dict[int, tuple[tuple[int, int, int | None], ...]] = {}
    for offset in range(7):
        day = week_context.monday + timedelta(days=offset)
        grid_by_weekday[day.weekday()] = tuple(
            (block.start_minute, block.end_minute, block.building_id)
            for block in week_context.grid_by_day.get(day, ())
        )
    availability_marks = week_context.availability_by_teacher.get(teacher.id, frozenset())
    lunch_preferences = week_context.lunch_preferences_by_teacher.get(teacher.id, {})
    blocked_days = week_context.constraint_days.get(teacher.id, frozenset())
    constraint_blocked_dates = week_context.constraint_dates.get(teacher.id, frozenset())
    blocked_timeslots = week_context.constraint_timeslots.get(teacher.id, frozenset())
    blocked_date_timeslots = week_context.constraint_date_timeslots.get(teacher.id, frozenset())
    forbidden_by_day: dict[date, tuple[tuple[int, int, int | None], ...]] = {}
    effects = week_context.rule_effects(
        week_context.school_rules,
        LessonScope(0, teacher.id, None, ()),
        tuple(week_context.monday + timedelta(days=offset) for offset in range(7)),
    )
    for offset in range(7):
        day = week_context.monday + timedelta(days=offset)
        week = alternation_week(day, teacher.availability_alternation_start)
        blocks = week_context.grid_by_day.get(day, ())
        intervals: list[tuple[int, int, int | None]] = []
        if teacher.availability_submitted:
            for block in blocks:
                mark_day, timeslot_id = week_context.marked_cell(
                    effects.swapped_days, teacher.id, day, block.timeslot_id, block.building_id
                )
                mark_week = alternation_week(mark_day, teacher.availability_alternation_start)
                if (mark_week, timeslot_id) not in availability_marks:
                    intervals.append((block.start_minute, block.end_minute, block.building_id))
        if week_context.lunch_minimum is not None:
            lunch_start = lunch_preferences.get((day.weekday(), week))
            if lunch_start is not None:
                start_minutes = lunch_start.hour * 60 + lunch_start.minute
                if start_minutes + week_context.lunch_minimum <= 24 * 60:
                    intervals.append(
                        (start_minutes, start_minutes + week_context.lunch_minimum, None)
                    )
        intervals.extend(
            (slot.interval[0], slot.interval[1], None) for slot in slots if slot.applies_on(day)
        )
        intervals.extend(
            (meeting.interval[0], meeting.interval[1], None)
            for meeting in meetings
            if meeting.school_date == day
        )
        intervals.extend(
            (
                row.period.start_local.hour * 60 + row.period.start_local.minute,
                row.period.end_local.hour * 60 + row.period.end_local.minute,
                None,
            )
            for row in effects.unavailable
            if row.period.school_date == day
        )
        if day.weekday() in blocked_days or day in constraint_blocked_dates:
            intervals.append((0, 24 * 60, None))
        for block in blocks:
            if (
                block.timeslot_id in blocked_timeslots
                or (
                    day,
                    block.timeslot_id,
                )
                in blocked_date_timeslots
            ):
                # A constraint is a physical fact: it counts in every building.
                intervals.append((block.start_minute, block.end_minute, None))
        forbidden_by_day[day] = tuple(intervals)
    available = role_available_minutes(
        week_context.iso_year,
        week_context.iso_week,
        grid_intervals_by_weekday=grid_by_weekday,
        blocked_dates=week_context.blocked_dates,
        origin=week_context.week_start,
        hard_end_date=week_context.week_end,
        forbidden_intervals=lambda day: forbidden_by_day.get(day, ()),
    )
    cap = max(0, available - reserved)
    intervals_by_day: dict[date, list[tuple[int, int]]] = defaultdict(list)
    for day, start_minute, end_minute in week_context.published_intervals_by_teacher.get(
        teacher.id, ()
    ):
        intervals_by_day[day].append((start_minute, end_minute))
    for day, start_minute, end_minute in week_context.block_intervals_by_teacher.get(
        teacher.id, ()
    ):
        intervals_by_day[day].append((start_minute, end_minute))
    intervals_by_day[lesson.school_date].append(
        (
            local_start.hour * 60 + local_start.minute,
            local_end.hour * 60 + local_end.minute,
        )
    )
    spent = sum(union_minutes(rows) for rows in intervals_by_day.values())
    if spent > cap:
        exclusions.append(
            _substitution_exclusion(
                "role",
                "As horas de aulas semanais do professor excedem a capacidade reservada para cargos.",
                "availability",
            )
        )
    return exclusions


@dataclass(frozen=True)
class _TravelSnapshot:
    """The slice of a planning snapshot the travel rules read (F3-R20)."""

    travel_minutes: int
    lunch_rule: LunchRule | None
    lunch_dispensed_teacher_ids: frozenset[int] = frozenset()
    teacher_lunch_days: frozenset[tuple[int, date]] = frozenset()
    own_lunch: tuple[tuple[int, int], ...] = ()

    def teacher_lunch_intervals(
        self, teacher_id: int, school_date: date
    ) -> tuple[tuple[int, int], ...]:
        return self.own_lunch


async def _travel_rule_settings(
    db: AsyncSession, organization_id: int
) -> tuple[int, LunchRule | None]:
    """The school travel minutes and lunch rule, or the defaults when absent."""
    row = (
        await db.execute(
            select(
                models.OrganizationGridSettings.travel_minutes,
                models.OrganizationGridSettings.lunch_window_start,
                models.OrganizationGridSettings.lunch_window_end,
                models.OrganizationGridSettings.lunch_min_duration_minutes,
            ).where(models.OrganizationGridSettings.organization_id == organization_id)
        )
    ).first()
    if row is None:
        return 30, None
    travel_value, window_start, window_end, minimum = row
    travel_minutes = 30 if travel_value is None else int(travel_value)
    if window_start is None or window_end is None or minimum is None:
        return travel_minutes, None
    try:
        return travel_minutes, LunchRule(window_start, window_end, minimum)
    except ValueError:
        return travel_minutes, None


def _lesson_has_active_substitution(organization_id: int):
    """A lesson replaced by an active substitute block no longer uses its teacher."""
    return exists(
        select(1)
        .select_from(models.OperationalScheduleBlock)
        .join(
            SchedulerLessonLogV1,
            and_(
                SchedulerLessonLogV1.organization_id
                == models.OperationalScheduleBlock.organization_id,
                SchedulerLessonLogV1.id == models.OperationalScheduleBlock.source_v1_lesson_log_id,
            ),
        )
        .where(
            models.OperationalScheduleBlock.organization_id == organization_id,
            models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
            SchedulerLessonLogV1.organization_id == organization_id,
            SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id,
        )
    )


async def _travel_exclusions(
    db: AsyncSession,
    organization_id: int,
    context: tuple[models.SchedulerSchoolYear, SchedulerVersionV1, ZoneInfo],
    teacher: models.Teacher,
    lesson: SchedulerLessonV1,
    item: Mapping,
    zone: ZoneInfo,
    *,
    member_log_ids: Sequence[int],
    room_id: int | None = None,
    group_lessons: Sequence[StoredGroupLesson] = (),
) -> list[dict]:
    """Exclude a substitute whose day with this lesson breaks the travel rule (F3-R20)."""
    year, version, _ = context
    school_date = lesson.school_date
    travel_minutes, lunch_rule = await _travel_rule_settings(db, organization_id)
    withdrawn = select(SchedulerLessonLogV1.lesson_id).where(
        SchedulerLessonLogV1.organization_id == organization_id,
        SchedulerLessonLogV1.withdrawn_at.is_not(None),
    )
    rows = (
        await db.execute(
            select(SchedulerLessonV1, models.Room.building_id)
            .join(
                CurricularAssignment,
                and_(
                    CurricularAssignment.organization_id == SchedulerLessonV1.organization_id,
                    CurricularAssignment.school_year_id == SchedulerLessonV1.school_year_id,
                    CurricularAssignment.id == SchedulerLessonV1.assignment_id,
                ),
            )
            .outerjoin(
                models.Room,
                and_(
                    models.Room.organization_id == organization_id,
                    models.Room.id == SchedulerLessonV1.room_id,
                ),
            )
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.school_year_id == year.id,
                SchedulerLessonV1.version_id == version.id,
                LESSON_TEACHER_ID == teacher.id,
                SchedulerLessonV1.school_date == school_date,
                SchedulerLessonV1.id.not_in(withdrawn),
                ~_lesson_has_active_substitution(organization_id),
            )
        )
    ).all()
    placements = []
    for existing, room_building_id in rows:
        start_local, end_local = local_times(existing, zone)
        period = normalize_period(school_date, start_local, end_local, year.timezone)
        placements.append((period, room_building_id))
    for group_lesson in group_lessons:
        start_local, end_local = local_times(group_lesson, zone)
        period = normalize_period(school_date, start_local, end_local, year.timezone)
        placements.append((period, group_lesson.room_building_id))
    class_building_cache: dict[int, int | None] = {}
    block_rows = (
        await db.execute(
            select(
                models.OperationalScheduleBlock,
                models.Timeslot.start_time,
                models.Timeslot.end_time,
                models.Room.building_id,
            )
            .join(
                models.Timeslot,
                and_(
                    models.Timeslot.organization_id == organization_id,
                    models.Timeslot.id == models.OperationalScheduleBlock.timeslot_id,
                ),
            )
            .outerjoin(
                models.Room,
                and_(
                    models.Room.organization_id == organization_id,
                    models.Room.id == models.OperationalScheduleBlock.room_id,
                ),
            )
            .where(
                models.OperationalScheduleBlock.organization_id == organization_id,
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
                models.OperationalScheduleBlock.teacher_id == teacher.id,
                models.OperationalScheduleBlock.date == school_date,
                or_(
                    models.OperationalScheduleBlock.source_v1_lesson_log_id.is_(None),
                    models.OperationalScheduleBlock.source_v1_lesson_log_id.not_in(member_log_ids),
                ),
            )
        )
    ).all()
    block_placements = []
    for block, slot_start, slot_end, room_building_id in block_rows:
        building_id = room_building_id
        if building_id is None:
            if block.class_id not in class_building_cache:
                class_building_cache[block.class_id] = await class_grid_building_id(
                    db, organization_id, block.class_id, school_date
                )
            building_id = class_building_cache[block.class_id]
        period = normalize_period(school_date, slot_start, slot_end, year.timezone)
        placements.append((period, building_id))
        block_placements.append((period, building_id))
    proposed_building_id = await db.scalar(
        select(models.Room.building_id).where(
            models.Room.organization_id == organization_id,
            models.Room.id == (lesson.room_id if room_id is None else room_id),
        )
    )
    if proposed_building_id is None:
        proposed_building_id = await class_grid_building_id(
            db, organization_id, item["class_id"], school_date
        )
    start_local, end_local = local_times(lesson, zone)
    proposed_period = normalize_period(
        school_date,
        start_local,
        end_local,
        year.timezone,
        building_id=proposed_building_id,
    )
    if any(period.overlaps(proposed_period) for period, _building_id in block_placements):
        return [
            _substitution_exclusion(
                "operational_conflict",
                "Candidato em conflito com uma substituição já planeada.",
                "availability",
            )
        ]
    placements.append((proposed_period, proposed_building_id))
    distinct_buildings = {
        building_id for _period, building_id in placements if building_id is not None
    }
    if len(distinct_buildings) <= 1:
        return []
    own_lunch: tuple[tuple[int, int], ...] = ()
    lunch_days: frozenset[tuple[int, date]] = frozenset()
    if lunch_rule is not None:
        week = alternation_week(school_date, teacher.availability_alternation_start)
        lunch_start = await db.scalar(
            select(models.TeacherLunchPreference.start_time).where(
                models.TeacherLunchPreference.organization_id == organization_id,
                models.TeacherLunchPreference.teacher_id == teacher.id,
                models.TeacherLunchPreference.weekday == school_date.weekday(),
                models.TeacherLunchPreference.week == week,
            )
        )
        if lunch_start is not None:
            start_minutes = lunch_start.hour * 60 + lunch_start.minute
            end_minutes = start_minutes + lunch_rule.minimum_minutes
            if end_minutes <= 24 * 60:
                own_lunch = ((start_minutes, end_minutes),)
                lunch_days = frozenset({(teacher.id, school_date)})
    snapshot = _TravelSnapshot(
        travel_minutes=travel_minutes,
        lunch_rule=lunch_rule,
        lunch_dispensed_teacher_ids=(
            frozenset() if teacher.lunch_required else frozenset({teacher.id})
        ),
        teacher_lunch_days=lunch_days,
        own_lunch=own_lunch,
    )
    if travel_violation_for_placements(snapshot, placements) is None and teacher_day_lunch_complies(
        snapshot, teacher.id, school_date, placements
    ):
        return []
    return [
        _substitution_exclusion(
            "travel",
            "O candidato não tem tempo para viajar entre edifícios.",
            "travel",
        )
    ]


async def _substitute_exclusions(
    db: AsyncSession,
    organization_id: int,
    context: tuple[models.SchedulerSchoolYear, SchedulerVersionV1, ZoneInfo],
    item: Mapping,
    *,
    teacher_id: int,
    subject_id: int,
    week_context: _SubstituteWeekContext | None = None,
) -> tuple[list[dict], int | None]:
    """The candidate's exclusions and the room chosen when it is offered."""
    year, version, zone = context
    if teacher_id == item["planned_teacher_id"]:
        return (
            [
                _substitution_exclusion(
                    "same_teacher",
                    "O docente previsto não pode ser confirmado como substituto.",
                    "teacher",
                )
            ],
            None,
        )
    if subject_id == item["subject_id"]:
        return (
            [
                _substitution_exclusion(
                    "same_subject",
                    "A disciplina substituta não pode ser igual à planeada.",
                    "assignment",
                )
            ],
            None,
        )
    lesson = await db.get(SchedulerLessonV1, item["lesson_db_id"])
    if lesson is None:
        return (
            [_substitution_exclusion("lesson_missing", OCCURRENCE_WITHOUT_LESSON, "assignment")],
            None,
        )
    if week_context is None:
        week_context = await _substitute_week_context(db, organization_id, context, lesson)
    teacher = await db.scalar(
        select(models.Teacher).where(
            models.Teacher.organization_id == organization_id,
            models.Teacher.id == teacher_id,
        )
    )
    if teacher is None:
        return (
            [
                _substitution_exclusion(
                    "teacher_unknown", "O docente não pertence a esta organização.", "teacher"
                )
            ],
            None,
        )
    class_ids = week_context.joint_member_class_ids or (item["class_id"],)
    if len(class_ids) == 1:
        assignment = await db.scalar(
            select(CurricularAssignment).where(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == year.id,
                CurricularAssignment.class_id == item["class_id"],
                CurricularAssignment.subject_id == subject_id,
                CurricularAssignment.teacher_id == teacher_id,
            )
        )
        if assignment is None:
            return (
                [
                    _substitution_exclusion(
                        "not_assigned",
                        "O docente não está associado a esta turma e disciplina no ano letivo.",
                        "assignment",
                    )
                ],
                None,
            )
        candidate_assignments = [assignment]
    else:
        member_assignments = (
            await db.scalars(
                select(CurricularAssignment).where(
                    CurricularAssignment.organization_id == organization_id,
                    CurricularAssignment.school_year_id == year.id,
                    CurricularAssignment.class_id.in_(class_ids),
                    CurricularAssignment.subject_id == subject_id,
                    CurricularAssignment.teacher_id == teacher_id,
                )
            )
        ).all()
        by_class = {row.class_id: row for row in member_assignments}
        if len(by_class) != len(class_ids):
            return (
                [
                    _substitution_exclusion(
                        "not_assigned",
                        "O docente não está associado a estas turmas e disciplina no ano letivo.",
                        "assignment",
                    )
                ],
                None,
            )
        candidate_assignments = [by_class[class_id] for class_id in class_ids]
    member_log_ids = list(week_context.joint_member_log_ids)
    if item["id"] not in member_log_ids:
        member_log_ids.append(item["id"])
    exclusions: list[dict] = []
    exclusions.extend(
        await _availability_exclusions(
            db, organization_id, teacher, lesson, item, zone, week_context
        )
    )
    exclusions.extend(
        _school_rule_exclusions(week_context, teacher, lesson, subject_id, class_ids, zone)
    )
    exclusions.extend(_teacher_limit_exclusions(week_context, teacher, lesson, class_ids))
    exclusions.extend(
        await _subject_rule_exclusions(
            db,
            organization_id,
            week_context,
            teacher,
            lesson,
            subject_id,
            candidate_assignments,
        )
    )
    exclusions.extend(_role_meeting_exclusions(week_context, teacher, lesson, zone))
    withdrawn = select(SchedulerLessonLogV1.lesson_id).where(
        SchedulerLessonLogV1.organization_id == organization_id,
        SchedulerLessonLogV1.withdrawn_at.is_not(None),
    )
    schedule_conflict = await db.scalar(
        select(SchedulerLessonV1.id)
        .join(
            CurricularAssignment,
            and_(
                CurricularAssignment.organization_id == SchedulerLessonV1.organization_id,
                CurricularAssignment.school_year_id == SchedulerLessonV1.school_year_id,
                CurricularAssignment.id == SchedulerLessonV1.assignment_id,
            ),
        )
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerLessonV1.school_year_id == year.id,
            SchedulerLessonV1.version_id == version.id,
            LESSON_TEACHER_ID == teacher_id,
            SchedulerLessonV1.school_date == lesson.school_date,
            SchedulerLessonV1.starts_at < lesson.ends_at,
            lesson.starts_at < SchedulerLessonV1.ends_at,
            SchedulerLessonV1.id.not_in(withdrawn),
            ~_lesson_has_active_substitution(organization_id),
        )
        .limit(1)
    )
    own_group_lessons = tuple(
        row
        for row in week_context.group_lessons
        if row.teacher_id == teacher_id
        and row.starts_at.astimezone(zone).date() == lesson.school_date
    )
    if schedule_conflict is not None or any(
        row.starts_at < lesson.ends_at and row.ends_at > lesson.starts_at
        for row in own_group_lessons
    ):
        exclusions.append(
            _substitution_exclusion(
                "schedule_conflict",
                "Candidato em conflito de horário com aulas publicadas.",
                "availability",
            )
        )
    subject = await db.scalar(
        select(models.Subject).where(
            models.Subject.id == subject_id,
            models.Subject.organization_id == organization_id,
        )
    )
    chosen_room = lesson.room_id
    room_sentence = ""
    if subject is not None:
        chosen_room, room_sentence = _substitute_room(
            item,
            lesson,
            subject,
            class_ids,
            teacher_id,
            week_context,
            member_log_ids=member_log_ids,
        )
    exclusions.extend(
        await _travel_exclusions(
            db,
            organization_id,
            context,
            teacher,
            lesson,
            item,
            zone,
            member_log_ids=member_log_ids,
            room_id=chosen_room,
            group_lessons=own_group_lessons,
        )
    )
    wanted_room = lesson.room_id if chosen_room is None else chosen_room
    # The room of an activity in a place is never taken by another block (S20).
    room_taken = (
        []
        if wanted_room in week_context.shared_room_ids
        and subject is not None
        and _is_activity(lesson, class_ids, week_context)
        else [models.OperationalScheduleBlock.room_id == wanted_room]
    )
    block_conflict = await db.scalar(
        select(models.OperationalScheduleBlock.id)
        .where(
            models.OperationalScheduleBlock.organization_id == organization_id,
            models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
            models.OperationalScheduleBlock.date == lesson.school_date,
            models.OperationalScheduleBlock.timeslot_id == item["timeslot_id"],
            or_(
                models.OperationalScheduleBlock.source_v1_lesson_log_id.is_(None),
                models.OperationalScheduleBlock.source_v1_lesson_log_id.not_in(member_log_ids),
            ),
            or_(
                models.OperationalScheduleBlock.teacher_id == teacher_id,
                *room_taken,
                models.OperationalScheduleBlock.class_id.in_(class_ids),
            ),
        )
        .limit(1)
    )
    if block_conflict is not None:
        exclusions.append(
            _substitution_exclusion(
                "operational_conflict",
                "Candidato em conflito com uma substituição já planeada.",
                "availability",
            )
        )
    if chosen_room is None:
        message = "A sala da aula não é compatível com a disciplina substituta."
        if room_sentence:
            message = f"{message} {room_sentence}"
        exclusions.append(_substitution_exclusion("room_mismatch", message, "room"))
    if len(class_ids) == 1:
        # J15: a single-class substitute cannot give a subject the class is
        # taking jointly, or the other classes would fall behind.
        joint_group_id = await _joint_group_containing_class(
            db, organization_id, subject_id, item["class_id"]
        )
        if joint_group_id is not None:
            joint_modules = await _joint_group_modules(db, organization_id, joint_group_id)
            if await _next_residual_is_joint(
                db,
                organization_id,
                year.id,
                subject_id,
                item["class_id"],
                teacher_id,
                joint_modules,
            ):
                exclusions.append(
                    _substitution_exclusion(
                        "joint_in_progress",
                        "A turma tem esta disciplina em conjunto. "
                        "A substituição deixaria as outras turmas para trás.",
                        "assignment",
                    )
                )
        # Planning view: a retired module is closed, so it never counts as
        # substitute capacity.
        requirements, executed_by_assignment = await load_planning_requirements(
            db, organization_id, [assignment.id]
        )
        modules = requirements.get(assignment.id, ())
        if not modules:
            exclusions.append(
                _substitution_exclusion(
                    "no_modules",
                    "A disciplina substituta não tem módulos configurados.",
                    "capacity",
                )
            )
        else:
            executed = executed_by_assignment.get(assignment.id, {})
            try:
                frontier_credit(modules, executed, lesson.credit_minutes)
            except ValueError:
                exclusions.append(
                    _substitution_exclusion(
                        "no_capacity",
                        "A disciplina substituta não tem minutos curriculares disponíveis.",
                        "capacity",
                    )
                )
        return exclusions, chosen_room
    # J14: a joint substitute gives another subject jointly to the same classes.
    joint_group_id = await _joint_group_for_classes(db, organization_id, subject_id, class_ids)
    if joint_group_id is None:
        exclusions.append(
            _substitution_exclusion(
                "joint_classes_mismatch",
                "O docente não dá esta disciplina em conjunto a estas turmas.",
                "assignment",
            )
        )
        return exclusions, chosen_room
    joint_modules = await _joint_group_modules(db, organization_id, joint_group_id)
    next_flags = [
        await _next_residual_is_joint(
            db, organization_id, year.id, subject_id, class_id, teacher_id, joint_modules
        )
        for class_id in class_ids
    ]
    if not next_flags or not all(next_flags):
        exclusions.append(
            _substitution_exclusion(
                "joint_not_in_progress",
                "As turmas não estão na parte conjunta desta disciplina.",
                "assignment",
            )
        )
        return exclusions, chosen_room
    residual = await _joint_residual_minutes(
        db, organization_id, year.id, subject_id, class_ids, teacher_id, joint_modules
    )
    if residual < lesson.credit_minutes:
        exclusions.append(
            _substitution_exclusion(
                "no_capacity",
                "A disciplina substituta não tem minutos curriculares disponíveis.",
                "capacity",
            )
        )
    return exclusions, chosen_room


def _lesson_not_finished_error() -> AppError:
    return AppError(
        kind="validation",
        code="lesson_not_finished",
        detail="Só pode concluir esta aula depois do seu término.",
    )


async def _claims_for_log(
    db: AsyncSession, organization_id: int, log: SchedulerLessonLogV1
) -> list[CurricularDebt]:
    context = await lesson_context(db, organization_id, log.lesson_id)
    origins = {
        DEBT_ORIGIN.format(occurrence_id=log.id),
        *(
            LESSON_OCCURRENCE_ORIGIN.format(lesson_id=lesson_id)
            for lesson_id in await lesson_lineage_ids(db, organization_id, context)
        ),
    }
    rows = (
        await db.scalars(
            select(CurricularDebt).where(
                CurricularDebt.organization_id == organization_id,
                CurricularDebt.origin.in_(origins),
            )
        )
    ).all()
    return list(rows)


async def _ensure_debt_claim(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    item: Mapping,
    log: SchedulerLessonLogV1,
    *,
    membership_id: int,
    reason: str,
    now_utc: datetime,
) -> None:
    """Create the audited debt claim once per decision cycle."""
    claims = await _claims_for_log(db, organization_id, log)
    open_by_claim = await _open_minutes_by_claim(db, claims)
    if any(minutes > 0 for minutes in open_by_claim.values()):
        return
    lesson = await db.get(SchedulerLessonV1, log.lesson_id)
    if lesson is None:
        raise _error(404, OCCURRENCE_WITHOUT_LESSON)
    origin = DEBT_ORIGIN.format(occurrence_id=log.id)
    revision = max(log.revision, 1 + await _latest_origin_revision(db, organization_id, origin))
    owners = await load_module_owners(db, organization_id, item["assignment_db_id"])
    by_teacher = await _slice_minutes_by_owner(db, organization_id, lesson, owners)
    for teacher_id, minutes in by_teacher.items():
        assignment_id = owners.assignment_by_teacher.get(teacher_id, item["assignment_db_id"])
        # A lesson the timetable counted in part leaves less to owe than the lesson lasts.
        minutes = min(minutes, await _debt_room(db, organization_id, assignment_id))
        if minutes <= 0:
            continue
        await record_debt(
            db,
            organization_id,
            school_year_id,
            assignment_id,
            DebtOrigin(
                origin=origin,
                revision=revision,
                origin_date=lesson.school_date,
                minutes=minutes,
                author_id=membership_id,
                reason=reason,
                recorded_at=now_utc,
            ),
        )


async def _debt_room(db: AsyncSession, organization_id: int, assignment_id: int) -> int:
    """Minutes of hour debt an assignment can still take: its residual minus its open debt."""
    modules = tuple(
        ModuleRequirement(module_id, sequence, required)
        for module_id, sequence, required in (
            await db.execute(
                select(
                    CurricularRequirement.module_id,
                    CurricularRequirement.sequence,
                    CurricularRequirement.required_minutes,
                )
                .where(
                    CurricularRequirement.organization_id == organization_id,
                    CurricularRequirement.assignment_id == assignment_id,
                )
                .order_by(CurricularRequirement.sequence)
            )
        ).all()
    )
    entries = await load_execution_entries(db, organization_id, assignment_id)
    open_by_claim, _ = await load_open_debt(db, organization_id, [assignment_id])
    return max(0, remaining_minutes(modules, entries) - sum(open_by_claim.values()))


async def _latest_origin_revision(db: AsyncSession, organization_id: int, origin: str) -> int:
    """Highest revision any claim of this origin has, in the whole school; 0 without claims."""
    return (
        await db.scalar(
            select(func.coalesce(func.max(CurricularDebt.origin_revision), 0)).where(
                CurricularDebt.organization_id == organization_id,
                CurricularDebt.origin == origin,
            )
        )
    ) or 0


async def _slice_minutes_by_owner(
    db: AsyncSession, organization_id: int, lesson: SchedulerLessonV1, owners: ModuleOwners
) -> dict[int | None, int]:
    """Minutes of one lesson per teacher that owns its modules now (W05, W07).

    A lesson planned for a former owner owes its debt to whoever owns the module
    today. One owner takes the whole credit of the lesson; a lesson whose modules
    have several owners splits by slice minutes. A lesson without slices, or whose
    module nobody owns, stays under ``None``: the caller keeps its own assignment.
    """
    rows = await db.execute(
        select(SchedulerLessonSliceV1.module_id, func.sum(SchedulerLessonSliceV1.minutes))
        .where(
            SchedulerLessonSliceV1.organization_id == organization_id,
            SchedulerLessonSliceV1.lesson_id == lesson.id,
        )
        .group_by(SchedulerLessonSliceV1.module_id)
    )
    by_owner: dict[int | None, int] = defaultdict(int)
    for module_id, minutes in rows.all():
        by_owner[owners.teacher_by_module.get(module_id)] += int(minutes)
    if len(by_owner) <= 1:
        return {next(iter(by_owner), None): lesson.credit_minutes}
    return dict(by_owner)


async def _cancel_debt_claim(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    log: SchedulerLessonLogV1,
    *,
    membership_id: int,
    reason: str,
    now_utc: datetime,
) -> None:
    claims = await _claims_for_log(db, organization_id, log)
    open_by_claim = await _open_minutes_by_claim(db, claims)
    for claim in claims:
        open_minutes = open_by_claim.get(claim.id, 0)
        if open_minutes <= 0:
            continue
        await revise_debt(
            db,
            organization_id,
            school_year_id,
            claim.id,
            origin=f"occurrence-reverse:{log.id}:{claim.id}",
            revision=log.revision + 1,
            delta_minutes=-open_minutes,
            author_id=membership_id,
            reason=reason,
            recorded_at=now_utc,
        )


async def _lesson_by_debt_origin(
    db: AsyncSession, organization_id: int, assignment_ids: Sequence[int]
) -> dict[str, int]:
    """Debt origin text -> the lesson that origin was raised on, for these assignments."""
    lesson_ids = select(SchedulerLessonV1.id).where(
        SchedulerLessonV1.organization_id == organization_id,
        SchedulerLessonV1.assignment_id.in_(assignment_ids),
    )
    logs = await db.execute(
        select(SchedulerLessonLogV1.id, SchedulerLessonLogV1.lesson_id).where(
            SchedulerLessonLogV1.organization_id == organization_id,
            SchedulerLessonLogV1.lesson_id.in_(lesson_ids),
        )
    )
    origins = {
        DEBT_ORIGIN.format(occurrence_id=log_id): lesson_id for log_id, lesson_id in logs.all()
    }
    lessons = await db.scalars(lesson_ids)
    origins.update(
        {LESSON_OCCURRENCE_ORIGIN.format(lesson_id=lesson_id): lesson_id for lesson_id in lessons}
    )
    return origins


async def _retired_minutes_by_lesson(
    db: AsyncSession,
    organization_id: int,
    lesson_ids: Iterable[int],
    module_ids: Sequence[int],
) -> dict[int, int]:
    rows = await db.execute(
        select(SchedulerLessonSliceV1.lesson_id, func.sum(SchedulerLessonSliceV1.minutes))
        .where(
            SchedulerLessonSliceV1.organization_id == organization_id,
            SchedulerLessonSliceV1.lesson_id.in_(lesson_ids),
            SchedulerLessonSliceV1.module_id.in_(module_ids),
        )
        .group_by(SchedulerLessonSliceV1.lesson_id)
    )
    return {lesson_id: int(minutes) for lesson_id, minutes in rows.all()}


@dataclass(frozen=True)
class _OpenClaims:
    """The open debt of one class and subject, with the lesson each claim was raised on."""

    year: models.SchedulerSchoolYear
    open_by_claim: dict[int, int]
    claim_assignments: dict[int, int]
    lesson_by_claim: dict[int, int]


async def _load_open_claims(
    db: AsyncSession, organization_id: int, class_id: int, subject_id: int
) -> _OpenClaims | None:
    """None when there is no school year or no open debt."""
    context = await _active_context(db, organization_id)
    if context is None:
        return None
    year, _, _ = context
    assignment_ids = (
        await db.scalars(
            select(CurricularAssignment.id).where(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == year.id,
                CurricularAssignment.class_id == class_id,
                CurricularAssignment.subject_id == subject_id,
            )
        )
    ).all()
    if not assignment_ids:
        return None
    open_by_claim, claim_assignments = await load_open_debt(db, organization_id, assignment_ids)
    if not open_by_claim:
        return None
    debts = (
        await db.scalars(
            select(CurricularDebt).where(
                CurricularDebt.organization_id == organization_id,
                CurricularDebt.id.in_(list(open_by_claim)),
            )
        )
    ).all()
    origin_lessons = await _lesson_by_debt_origin(db, organization_id, assignment_ids)
    lesson_by_claim = {
        debt.id: origin_lessons[debt.origin] for debt in debts if debt.origin in origin_lessons
    }
    return _OpenClaims(year, open_by_claim, claim_assignments, lesson_by_claim)


async def _open_debt_in_modules(
    db: AsyncSession, organization_id: int, claims: _OpenClaims, module_ids: Sequence[int]
) -> dict[int, int]:
    """Open minutes per claim that lie in the given modules, claims with none omitted."""
    in_modules_by_lesson = await _retired_minutes_by_lesson(
        db, organization_id, list(claims.lesson_by_claim.values()), module_ids
    )
    return debt_to_annul_for_retired_modules(
        claims.open_by_claim,
        {
            claim_id: in_modules_by_lesson.get(lesson_id, 0)
            for claim_id, lesson_id in claims.lesson_by_claim.items()
        },
    )


async def load_open_debt_by_module(
    db: AsyncSession,
    organization_id: int,
    class_id: int,
    subject_id: int,
    module_ids: Sequence[int],
) -> dict[int, int]:
    """Open debt minutes of one class and subject that lie in each of the given modules."""
    claims = await _load_open_claims(db, organization_id, class_id, subject_id)
    if claims is None:
        return dict.fromkeys(module_ids, 0)
    return {
        module_id: sum(
            (await _open_debt_in_modules(db, organization_id, claims, [module_id])).values()
        )
        for module_id in module_ids
    }


async def annul_retired_module_debt(
    db: AsyncSession,
    organization_id: int,
    class_id: int,
    subject_id: int,
    retired_module_ids: Sequence[int],
    *,
    membership_id: int | None,
) -> None:
    """Annul the open debt that lies in modules retired from one class and subject.

    Each claim loses only the minutes of its lesson that belong to the retired
    modules, and never more than it still owes. The annulment is an audited
    negative revision, so re-marking the module later cannot bring the debt back.
    """
    claims = await _load_open_claims(db, organization_id, class_id, subject_id)
    if claims is None:
        return
    annulled = await _open_debt_in_modules(db, organization_id, claims, retired_module_ids)
    if not annulled:
        return

    origin = RETIRED_MODULE_ORIGIN.format(
        module_ids="+".join(str(module_id) for module_id in sorted(retired_module_ids))
    )
    now_utc = datetime.now(UTC)
    for claim_id, minutes in annulled.items():
        revision = await _next_revision(db, claim_id, origin)
        await revise_debt(
            db,
            organization_id,
            claims.year.id,
            claim_id,
            origin=origin,
            revision=revision,
            delta_minutes=-minutes,
            author_id=membership_id,
            reason=RETIRED_MODULE_REASON,
            recorded_at=now_utc,
        )

    open_after = {
        claim_id: minutes - annulled.get(claim_id, 0)
        for claim_id, minutes in claims.open_by_claim.items()
    }
    active_version_id = await load_active_version_id(db, organization_id, claims.year.id)
    for assignment_id in set(claims.claim_assignments.values()):
        await release_excess_reservations(
            db, organization_id, claims.year.id, assignment_id, active_version_id, open_after
        )


async def _next_revision(db: AsyncSession, debt_id: int, origin: str) -> int:
    """Revision number for the next revision of one claim under ``origin``."""
    count = await db.scalar(
        select(func.count())
        .select_from(CurricularDebtRevision)
        .where(
            CurricularDebtRevision.debt_id == debt_id,
            CurricularDebtRevision.origin == origin,
        )
    )
    return 1 + count


@dataclass(frozen=True)
class MovedDebt:
    """Open debt released from a former module owner, to raise again on the new owner."""

    class_id: int
    subject_id: int
    teacher_id: int
    origin: str
    origin_date: date
    minutes: int


async def release_moved_debt(
    db: AsyncSession,
    organization_id: int,
    class_id: int,
    subject_id: int,
    *,
    membership_id: int | None,
) -> list[MovedDebt]:
    """Cancel the open debt of one class subject that lies in modules whose owner changed (W05).

    Call it after the new values are written and before the next sync rewrites the
    requirement rows. Each claim keeps the minutes of its lesson that its own teacher
    still owns; the rest is cancelled with an audited negative revision, validated
    against the rows as stored. ``raise_moved_debt`` raises it again after the sync.
    """
    context = await _active_context(db, organization_id)
    if context is None:
        return []
    year, _, _ = context
    assignment_ids = (
        await db.scalars(
            select(CurricularAssignment.id).where(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == year.id,
                CurricularAssignment.class_id == class_id,
                CurricularAssignment.subject_id == subject_id,
            )
        )
    ).all()
    open_by_claim, claim_assignments = await load_open_debt(db, organization_id, assignment_ids)
    if not open_by_claim:
        return []
    owners = await load_module_owners(db, organization_id, assignment_ids[0])
    teacher_by_assignment = {aid: teacher for teacher, aid in owners.assignment_by_teacher.items()}
    debts = (
        await db.scalars(
            select(CurricularDebt)
            .where(
                CurricularDebt.organization_id == organization_id,
                CurricularDebt.id.in_(list(open_by_claim)),
            )
            .order_by(CurricularDebt.id)
        )
    ).all()
    origin_lessons = await _lesson_by_debt_origin(db, organization_id, assignment_ids)
    now_utc = datetime.now(UTC)
    open_after = dict(open_by_claim)
    moved: list[MovedDebt] = []
    for debt in debts:
        lesson = await db.get(SchedulerLessonV1, origin_lessons.get(debt.origin, 0))
        claim_teacher = teacher_by_assignment.get(claim_assignments[debt.id])
        if lesson is None or claim_teacher is None:
            continue
        by_teacher = await _slice_minutes_by_owner(db, organization_id, lesson, owners)
        moves = debt_to_move_to_owners(
            open_by_claim[debt.id],
            claim_teacher,
            {teacher: minutes for teacher, minutes in by_teacher.items() if teacher is not None},
        )
        moved_origin = MOVED_MODULE_ORIGIN.format(claim_id=debt.id)
        for teacher_id, minutes in moves.items():
            await revise_debt(
                db,
                organization_id,
                year.id,
                debt.id,
                origin=moved_origin,
                revision=await _next_revision(db, debt.id, moved_origin),
                delta_minutes=-minutes,
                author_id=membership_id,
                reason=MOVED_MODULE_REASON,
                recorded_at=now_utc,
                reconcile=False,
            )
            open_after[debt.id] -= minutes
            moved.append(
                MovedDebt(class_id, subject_id, teacher_id, debt.origin, debt.origin_date, minutes)
            )
    if moved:
        active_version_id = await load_active_version_id(db, organization_id, year.id)
        for assignment_id in set(claim_assignments.values()):
            await release_excess_reservations(
                db, organization_id, year.id, assignment_id, active_version_id, open_after
            )
    return moved


async def raise_moved_debt(
    db: AsyncSession,
    organization_id: int,
    moved: Sequence[MovedDebt],
    *,
    membership_id: int | None,
) -> None:
    """Raise the released debt on the assignment of the new module owner, same origin and date."""
    context = await _active_context(db, organization_id)
    if context is None:
        return
    year, _, _ = context
    now_utc = datetime.now(UTC)
    for debt in moved:
        assignment_id = await db.scalar(
            select(CurricularAssignment.id).where(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == year.id,
                CurricularAssignment.class_id == debt.class_id,
                CurricularAssignment.subject_id == debt.subject_id,
                CurricularAssignment.teacher_id == debt.teacher_id,
            )
        )
        if assignment_id is None:
            raise ValueError("The new owner of a module with open debt has no assignment.")
        await record_debt(
            db,
            organization_id,
            year.id,
            assignment_id,
            DebtOrigin(
                origin=debt.origin,
                revision=1 + await _latest_origin_revision(db, organization_id, debt.origin),
                origin_date=debt.origin_date,
                minutes=debt.minutes,
                author_id=membership_id,
                reason=MOVED_MODULE_REASON,
                recorded_at=now_utc,
            ),
        )


async def _cancel_blocks_for_log(
    db: AsyncSession,
    organization_id: int,
    *,
    occurrence_id: int,
    membership_id: int | None = None,
    now_utc: datetime | None = None,
) -> None:
    """Cancel every active substitute block of one occurrence log."""
    del membership_id
    moment = now_utc or datetime.now(UTC)
    blocks = (
        await db.scalars(
            select(models.OperationalScheduleBlock)
            .where(
                models.OperationalScheduleBlock.organization_id == organization_id,
                models.OperationalScheduleBlock.source_v1_lesson_log_id == occurrence_id,
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
            )
            .with_for_update()
        )
    ).all()
    for block in blocks:
        block.status = models.OperationalBlockStatus.CANCELLED
        block.execution_status = models.OperationalBlockExecutionStatus.CANCELLED
        block.cancelled_at = moment


def _is_repeated_v1_decision(
    item: Mapping, log: SchedulerLessonLogV1, payload: schemas.LessonOccurrenceUpdate
) -> bool:
    if payload.version + 1 != log.revision:
        return False
    if payload.status.value != (log.decision or ""):
        return False
    if payload.status is schemas.LessonOccurrenceStatus.SUBSTITUTED:
        return (
            payload.substitute_teacher_id == item["substitute_teacher_id"]
            and payload.substitute_subject_id == item["substitute_subject_id"]
        )
    return True


async def _plan_substitution(
    db: AsyncSession,
    organization_id: int,
    context: tuple[models.SchedulerSchoolYear, SchedulerVersionV1, ZoneInfo],
    item: Mapping,
    payload: schemas.LessonOccurrenceUpdate,
    *,
    membership_id: int,
    now_utc: datetime,
    revision: int,
) -> models.OperationalScheduleBlock:
    """Plan the substitute lesson without crediting execution."""
    if payload.substitute_teacher_id is None or payload.substitute_subject_id is None:
        raise _error(422, "substitute_teacher_id e substitute_subject_id são obrigatórios.")
    lesson = await db.get(SchedulerLessonV1, item["lesson_db_id"])
    if lesson is None:
        raise _error(404, OCCURRENCE_WITHOUT_LESSON)
    week_context = await _substitute_week_context(db, organization_id, context, lesson)
    exclusions, chosen_room = await _substitute_exclusions(
        db,
        organization_id,
        context,
        item,
        teacher_id=payload.substitute_teacher_id,
        subject_id=payload.substitute_subject_id,
        week_context=week_context,
    )
    if exclusions:
        first = exclusions[0]
        status_by_code = {
            "lesson_missing": 404,
            "not_assigned": 422,
            "teacher_unknown": 422,
            "no_modules": 422,
            "no_capacity": 422,
        }
        raise _error(status_by_code.get(first["code"], 409), first["message"])
    year, version, zone = context
    assignment = await db.scalar(
        select(CurricularAssignment).where(
            CurricularAssignment.organization_id == organization_id,
            CurricularAssignment.class_id == item["class_id"],
            CurricularAssignment.subject_id == payload.substitute_subject_id,
            CurricularAssignment.teacher_id == payload.substitute_teacher_id,
        )
    )
    if assignment is None:
        raise _error(422, "Disciplina substituta inválida para esta turma.")
    planning, executed_by_assignment = await load_planning_requirements(
        db, organization_id, [assignment.id]
    )
    modules = planning.get(assignment.id, ())
    if not modules:
        raise _error(422, "A disciplina substituta não tem módulos configurados.")
    module_ids = await _lesson_module_ids(
        db,
        organization_id,
        version.id,
        year.timezone,
        assignment.id,
        lesson,
        modules,
        executed_by_assignment.get(assignment.id, {}),
    )
    module_id = module_ids[0] if module_ids else modules[0].module_id
    timeslots = await _timeslot_ids(
        db, organization_id, class_id=item["class_id"], on_date=lesson.school_date
    )
    local_start, local_end = local_times(lesson, zone)
    timeslot_id = timeslots.get((lesson.school_date.weekday(), local_start, local_end))
    if not timeslot_id:
        raise _error(422, "A aula substituta não tem um período compatível.")
    if chosen_room is None:
        raise _error(422, "A sala da aula não é compatível com a disciplina substituta.")
    await _cancel_blocks_for_log(
        db,
        organization_id,
        occurrence_id=item["id"],
        membership_id=membership_id,
        now_utc=now_utc,
    )
    block = models.OperationalScheduleBlock(
        organization_id=organization_id,
        source_occurrence_id=None,
        source_occurrence_revision=revision,
        origin_kind=models.OperationalBlockOrigin.V1,
        source_v1_lesson_log_id=item["id"],
        substitute_curricular_assignment_id=assignment.id,
        date=lesson.school_date,
        timeslot_id=timeslot_id,
        room_id=chosen_room,
        class_id=item["class_id"],
        teacher_id=payload.substitute_teacher_id,
        subject_id=payload.substitute_subject_id,
        module_id=module_id,
        status=models.OperationalBlockStatus.ACTIVE,
        execution_status=models.OperationalBlockExecutionStatus.PENDING_LOG,
        created_by_membership_id=membership_id,
        created_at=now_utc,
    )
    db.add(block)
    await db.flush()
    return block


async def update_occurrence(
    db: AsyncSession,
    organization_id: int,
    occurrence_id: int,
    payload: schemas.LessonOccurrenceUpdate,
    *,
    decided_by_membership_id: int | None = None,
    now_utc: datetime | None = None,
) -> dict:
    """Register an occurrence decision, optionally across member classes (J13)."""
    moment = now_utc or datetime.now(UTC)
    found = await _find_item(db, organization_id, occurrence_id, moment)
    if found is None:
        raise _error(404, OCCURRENCE_NOT_FOUND)
    item, year, version = found
    # Lock the school-year state row before any mutable log row (state -> logs).
    await lock_school_year_state(db, organization_id, year.id)
    target = payload.status.value
    if target == "SUBSTITUTED" and not payload.class_ids:
        # A joint substitution always covers every member class (J13): auto the
        # group instead of silently planning a single class.
        lesson = await db.get(SchedulerLessonV1, item["lesson_db_id"])
        if lesson is not None:
            members = (
                await _joint_members_for_keys(
                    db, organization_id, year.id, version.id, {lesson.stable_key}
                )
            ).get(lesson.stable_key, [])
            if len(members) > 1:
                payload = payload.model_copy(
                    update={"class_ids": [member["class_id"] for member in members]}
                )
    if payload.class_ids:
        return await _decide_joint(
            db,
            organization_id,
            occurrence_id,
            payload,
            item,
            year,
            version,
            moment,
            decided_by_membership_id,
        )
    return await _decide_line(
        db,
        organization_id,
        occurrence_id,
        payload,
        item,
        year,
        version,
        moment,
        decided_by_membership_id,
    )


async def _decide_joint(
    db: AsyncSession,
    organization_id: int,
    occurrence_id: int,
    payload: schemas.LessonOccurrenceUpdate,
    item: Mapping,
    year: models.SchedulerSchoolYear,
    version: SchedulerVersionV1,
    moment: datetime,
    decided_by_membership_id: int | None,
) -> dict:
    """Apply one decision to the selected member classes of a joint lesson.

    ``class_ids`` must name member classes and the payload version references
    the clicked line. ``SUBSTITUTED`` applies to every member and requires every
    member to be a pending occurrence, matching an absent teacher (J13). The
    sibling logs are locked by ``id`` before any decision, so a failure never
    leaves a partial set of decisions.
    """
    target = payload.status.value
    if target == "REVOKED":
        raise _error(422, "Use o cancelamento para reverter a ocorrência.")
    lesson = await db.get(SchedulerLessonV1, item["lesson_db_id"])
    if lesson is None:
        raise _error(404, OCCURRENCE_WITHOUT_LESSON)
    members = (
        await _joint_members_for_keys(db, organization_id, year.id, version.id, {lesson.stable_key})
    ).get(lesson.stable_key, [])
    if len(members) <= 1:
        raise _error(422, "A aula indicada não é conjunta.")
    member_class_ids = {member["class_id"] for member in members}
    selected = list(dict.fromkeys(payload.class_ids or []))
    if any(class_id not in member_class_ids for class_id in selected):
        raise _error(422, "Uma turma indicada não pertence a esta aula conjunta.")
    # Lock every sibling log by ``id`` and refresh its facts before validating.
    locked_logs = await _lock_member_logs(
        db, organization_id, (member["log"].id for member in members if member["log"] is not None)
    )
    clicked = locked_logs.get(item["id"])
    if clicked is None or clicked.revision != payload.version:
        raise _error(409, "OCCURRENCE_STALE_VERSION")
    for member in members:
        member["log"] = locked_logs.get(member["log"].id) if member["log"] is not None else None
    if target == "SUBSTITUTED":
        if set(selected) != member_class_ids:
            raise _error(422, "Uma substituição conjunta aplica-se a todas as turmas.")
        for member in members:
            member_log = member["log"]
            if member_log is None or member_log.status != "OCCURRENCE" or member_log.decision:
                raise _error(
                    409,
                    "Todas as turmas têm de estar com ocorrência pendente para substituir.",
                )
    for member in members:
        if member["class_id"] in selected and member["log"] is None:
            raise _error(409, "A turma indicada não tem ocorrência para decidir.")
    for member in members:
        if member["class_id"] not in selected:
            continue
        member_log = member["log"]
        if member_log is None:
            raise _error(409, "A turma indicada não tem ocorrência para decidir.")
        line_found = await _find_item(db, organization_id, member_log.id, moment)
        if line_found is None:
            raise _error(404, OCCURRENCE_NOT_FOUND)
        line_item, line_year, line_version = line_found
        await _decide_line(
            db,
            organization_id,
            member_log.id,
            payload.model_copy(update={"class_ids": None, "version": member_log.revision}),
            line_item,
            line_year,
            line_version,
            moment,
            decided_by_membership_id,
        )
    return await get_occurrence(db, organization_id, occurrence_id, moment)


async def _completed_by_hand(
    db: AsyncSession, block: models.OperationalScheduleBlock | None
) -> bool:
    """A completed substitution locks its decision, unless the timetable counted it itself."""
    if block is None or block.execution_status != models.OperationalBlockExecutionStatus.COMPLETED:
        return False
    counted_automatically = await db.scalar(
        select(models.LessonLog.counted_automatically).where(
            models.LessonLog.operational_block_id == block.id
        )
    )
    return not counted_automatically


async def _decide_line(
    db: AsyncSession,
    organization_id: int,
    occurrence_id: int,
    payload: schemas.LessonOccurrenceUpdate,
    item: Mapping,
    year: models.SchedulerSchoolYear,
    version: SchedulerVersionV1,
    moment: datetime,
    decided_by_membership_id: int | None,
) -> dict:
    if item["status"] == "REVOKED":
        raise _error(409, "Ocorrência já revertida")
    log = await db.scalar(
        select(SchedulerLessonLogV1)
        .where(
            SchedulerLessonLogV1.id == occurrence_id,
            SchedulerLessonLogV1.organization_id == organization_id,
        )
        .with_for_update()
    )
    if log is None:
        raise _error(404, OCCURRENCE_NOT_FOUND)
    if log.withdrawn_at is not None and payload.status != models.LessonOccurrenceStatus.GAP:
        raise _error(409, "A aula foi retirada por fluxo de estágio.")
    membership_id = decided_by_membership_id or log.logged_by_membership_id
    if _is_repeated_v1_decision(item, log, payload):
        return item
    if payload.version != log.revision:
        raise _error(409, "OCCURRENCE_STALE_VERSION")
    target = payload.status.value
    if target == "REVOKED":
        raise _error(422, "Use o cancelamento para reverter a ocorrência.")
    block = (await _active_blocks_for_logs(db, organization_id, [occurrence_id])).get(occurrence_id)
    context = (year, version, ZoneInfo(year.timezone))
    if target == "GIVEN":
        if log.decision == "SUBSTITUTED" or block is not None:
            raise _error(422, "Uma substituição registada não pode passar a aula dada.")
        if not execution_allowed(moment, item["ends_at"]):
            raise _lesson_not_finished_error()
        if log.decision == "GAP":
            await _cancel_debt_claim(
                db,
                organization_id,
                year.id,
                log,
                membership_id=membership_id,
                reason="Aula dada depois de furo",
                now_utc=moment,
            )
        await record_lesson_log(
            db,
            organization_id,
            membership_id=membership_id,
            lesson_id=log.lesson_id,
            status="COMPLETED",
            summary=log.summary,
            notes=log.notes,
            now_utc=moment,
            planning_relevant=True,
            allow_decision_override=True,
            include_siblings=False,
            credit_what_fits=not (await lesson_switches(db, organization_id))[0],
        )
        # record_lesson_log already advanced the revision.
        log.decision = "GIVEN"
    else:
        if log.decision == "SUBSTITUTED" and await _completed_by_hand(db, block):
            raise _error(
                409,
                "A substituição já tem execução concluída. "
                "Reverta a ocorrência com confirmação explícita.",
            )
        if log.decision == "GIVEN" or log.status == "COMPLETED":
            lesson_ctx = await lesson_context(db, organization_id, log.lesson_id)
            await reverse_lesson_execution(
                db,
                organization_id,
                lesson_ctx,
                membership_id=membership_id,
                now_utc=moment,
            )
            log.status = "OCCURRENCE"
        if log.decision == "SUBSTITUTED" or block is not None:
            await _cancel_blocks_for_log(
                db,
                organization_id,
                occurrence_id=occurrence_id,
                membership_id=membership_id,
                now_utc=moment,
            )
        await _reverse_substitutions(
            db,
            organization_id,
            occurrence_id=occurrence_id,
            membership_id=membership_id,
            now_utc=moment,
        )
        if target == "SUBSTITUTED":
            await _plan_substitution(
                db,
                organization_id,
                context,
                item,
                payload,
                membership_id=membership_id,
                now_utc=moment,
                revision=log.revision,
            )
            claim_reason = "Substituição planeada"
        else:
            claim_reason = "Furo decidido"
        await _ensure_debt_claim(
            db,
            organization_id,
            year.id,
            item,
            log,
            membership_id=membership_id,
            reason=claim_reason,
            now_utc=moment,
        )
        log.decision = target
        log.revision += 1
    log.decided_at = moment
    log.decided_by_membership_id = membership_id
    log.updated_at = moment
    log.counted_automatically = False
    await db.flush()
    return await get_occurrence(db, organization_id, occurrence_id, moment)


async def cancel_occurrence(
    db: AsyncSession,
    organization_id: int,
    occurrence_id: int,
    *,
    version: int,
    reason: str,
    cancelled_by_membership_id: int | None = None,
    cancel_completed_substitute_log: bool = False,
    now_utc: datetime | None = None,
) -> dict:
    moment = now_utc or datetime.now(UTC)
    found = await _find_item(db, organization_id, occurrence_id, moment)
    if found is None:
        raise _error(404, OCCURRENCE_NOT_FOUND)
    _, year, _ = found
    # Lock the school-year state row before any mutable log row (state -> logs).
    await lock_school_year_state(db, organization_id, year.id)
    log = await db.scalar(
        select(SchedulerLessonLogV1)
        .where(
            SchedulerLessonLogV1.id == occurrence_id,
            SchedulerLessonLogV1.organization_id == organization_id,
        )
        .with_for_update()
    )
    if log is None:
        raise _error(404, OCCURRENCE_NOT_FOUND)
    if log.status == "REVOKED":
        await _cancel_debt_claim(
            db,
            organization_id,
            year.id,
            log,
            membership_id=cancelled_by_membership_id or log.logged_by_membership_id,
            reason="Reconciliação de dívida de ocorrência revertida",
            now_utc=moment,
        )
        return {"cancelled": True, "revision": log.revision}
    if version != log.revision:
        raise _error(409, "OCCURRENCE_STALE_VERSION")
    membership_id = cancelled_by_membership_id or log.logged_by_membership_id
    block = (await _active_blocks_for_logs(db, organization_id, [occurrence_id])).get(occurrence_id)
    if not cancel_completed_substitute_log and await _completed_by_hand(db, block):
        raise _error(
            409,
            "SUBSTITUTE_LOG_LOCKED",
        )
    await _cancel_blocks_for_log(
        db,
        organization_id,
        occurrence_id=occurrence_id,
        membership_id=membership_id,
        now_utc=moment,
    )
    if block is not None or log.decision == "SUBSTITUTED":
        await _reverse_substitutions(
            db,
            organization_id,
            occurrence_id=occurrence_id,
            membership_id=membership_id,
            now_utc=moment,
        )
    if log.decision == "GIVEN" or log.status == "COMPLETED":
        context = await lesson_context(db, organization_id, log.lesson_id)
        await reverse_lesson_execution(
            db,
            organization_id,
            context,
            membership_id=membership_id,
            now_utc=moment,
        )
    # Reversing execution can reopen settlements. Cancel the resulting balance last.
    await _cancel_debt_claim(
        db,
        organization_id,
        year.id,
        log,
        membership_id=membership_id,
        reason="Ocorrência revertida",
        now_utc=moment,
    )
    log.status = "REVOKED"
    log.counted_automatically = False
    log.revoked_at = moment
    log.revoked_by_membership_id = membership_id
    log.revoked_reason = (reason or "Reversão administrativa")[:250]
    log.revision += 1
    log.updated_at = moment
    await db.flush()
    return {
        "cancelled": True,
        "revision": log.revision,
    }


async def get_substitute_recommendations(
    db: AsyncSession, organization_id: int, occurrence_id: int
) -> list[dict]:
    found = await _find_item(db, organization_id, occurrence_id)
    if found is None:
        raise _error(404, OCCURRENCE_NOT_FOUND)
    item, year, version = found
    context = (year, version, ZoneInfo(year.timezone))
    occurrence_lesson = await db.get(SchedulerLessonV1, item["lesson_db_id"])
    week_context = (
        await _substitute_week_context(db, organization_id, context, occurrence_lesson)
        if occurrence_lesson is not None
        else None
    )
    rows = (
        await db.execute(
            select(models.Teacher, models.Subject, CurricularAssignment)
            .join(
                models.Teacher,
                and_(
                    models.Teacher.organization_id == organization_id,
                    models.Teacher.id == CurricularAssignment.teacher_id,
                ),
            )
            .join(
                models.Subject,
                and_(
                    models.Subject.organization_id == organization_id,
                    models.Subject.id == CurricularAssignment.subject_id,
                ),
            )
            .where(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == year.id,
                CurricularAssignment.class_id == item["class_id"],
                CurricularAssignment.teacher_id != item["planned_teacher_id"],
                CurricularAssignment.subject_id != item["subject_id"],
            )
        )
    ).all()
    recommendations: list[dict] = []
    for teacher, subject, _assignment in rows:
        exclusions, _chosen_room = await _substitute_exclusions(
            db,
            organization_id,
            context,
            item,
            teacher_id=teacher.id,
            subject_id=subject.id,
            week_context=week_context,
        )
        if exclusions:
            continue
        recommendations.append(
            {
                "rank": len(recommendations) + 1,
                "teacher_id": teacher.id,
                "teacher_name": teacher.name,
                "subject_id": subject.id,
                "subject_name": subject.name,
                "class_id": item["class_id"],
                "class_name": item["class_name"],
                "substitutions_in_period": 0,
                "daily_load_hours": 0.0,
                "days_since_last_substitution": None,
                "justification": "Disponível para o período da aula.",
            }
        )
    return recommendations


async def get_substitute_diagnostics(
    db: AsyncSession, organization_id: int, occurrence_id: int
) -> dict:
    """Every candidate with the structured reasons that exclude them."""
    found = await _find_item(db, organization_id, occurrence_id)
    if found is None:
        raise _error(404, OCCURRENCE_NOT_FOUND)
    item, year, version = found
    context = (year, version, ZoneInfo(year.timezone))
    occurrence_lesson = await db.get(SchedulerLessonV1, item["lesson_db_id"])
    week_context = (
        await _substitute_week_context(db, organization_id, context, occurrence_lesson)
        if occurrence_lesson is not None
        else None
    )
    rows = (
        await db.execute(
            select(models.Teacher, models.Subject, CurricularAssignment)
            .join(
                models.Teacher,
                and_(
                    models.Teacher.organization_id == organization_id,
                    models.Teacher.id == CurricularAssignment.teacher_id,
                ),
            )
            .join(
                models.Subject,
                and_(
                    models.Subject.organization_id == organization_id,
                    models.Subject.id == CurricularAssignment.subject_id,
                ),
            )
            .where(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == year.id,
                CurricularAssignment.class_id == item["class_id"],
                CurricularAssignment.teacher_id != item["planned_teacher_id"],
                CurricularAssignment.subject_id != item["subject_id"],
            )
        )
    ).all()
    candidates: list[dict] = []
    for teacher, subject, _assignment in rows:
        exclusions, _chosen_room = await _substitute_exclusions(
            db,
            organization_id,
            context,
            item,
            teacher_id=teacher.id,
            subject_id=subject.id,
            week_context=week_context,
        )
        candidates.append(
            {
                "teacher_id": teacher.id,
                "teacher_name": teacher.name,
                "subject_id": subject.id,
                "subject_name": subject.name,
                "eligible": not exclusions,
                "exclusions": exclusions,
            }
        )
    eligible = [candidate for candidate in candidates if candidate["eligible"]]
    return {
        "occurrence_id": occurrence_id,
        "eligible_count": len(eligible),
        "candidates": candidates,
        "setup_actions": sorted(
            {
                exclusion["setup"]
                for candidate in candidates
                for exclusion in candidate["exclusions"]
            }
        ),
    }
