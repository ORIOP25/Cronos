"""Administrator review of the lessons teachers submit (LESSON_APPROVAL_TECH_SPEC).

A submitted lesson is approved, which makes it ``COMPLETED`` and credits it, or
rejected with a reason, which makes it ``REJECTED`` until the teacher sends it
again. One item is one logical lesson: every class of a joint lesson moves
together (D10). A decision request is all or nothing: the endpoint's session
rolls back when any item fails.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.scheduler.infrastructure import operations
from app.scheduler.infrastructure.models import (
    LESSON_TEACHER_ID,
    CurricularAssignment,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
)
from app.scheduler.infrastructure.operations import OperationsError

TIME_FORMAT = "%H:%M"


async def list_pending(db: AsyncSession, organization_id: int) -> list[schemas.LessonApprovalRead]:
    """Submitted lessons of the active version, one row per logical lesson, in school order."""
    year, version = await operations.active_year_and_version(db, organization_id)
    if year is None or version is None:
        return []
    zone = ZoneInfo(year.timezone)
    items = [
        *await _pending_lessons(db, organization_id, year.id, version.id, zone),
        *await _pending_blocks(db, organization_id, year.id, version.id, zone),
    ]
    return sorted(items, key=lambda item: (item.date, item.start_time, item.teacher_name))


async def _pending_lessons(
    db: AsyncSession, organization_id: int, year_id: int, version_id: int, zone: ZoneInfo
) -> list[schemas.LessonApprovalRead]:
    rows = (
        await db.execute(
            select(
                SchedulerLessonLogV1,
                SchedulerLessonV1,
                models.Teacher,
                models.Subject,
                models.Class,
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
                models.Teacher,
                and_(
                    models.Teacher.organization_id == organization_id,
                    models.Teacher.id == LESSON_TEACHER_ID,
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
                models.Class,
                and_(
                    models.Class.organization_id == organization_id,
                    models.Class.id == CurricularAssignment.class_id,
                ),
            )
            .where(
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.school_year_id == year_id,
                SchedulerLessonLogV1.status == "SUBMITTED",
                SchedulerLessonLogV1.withdrawn_at.is_(None),
                SchedulerLessonV1.version_id == version_id,
            )
            .order_by(SchedulerLessonV1.id)
        )
    ).all()
    groups: dict[str, list] = defaultdict(list)
    for row in rows:
        groups[row[1].stable_key].append(row)
    return [_lesson_item(members, zone) for members in groups.values()]


def _lesson_item(
    members: list[
        tuple[SchedulerLessonLogV1, SchedulerLessonV1, models.Teacher, models.Subject, models.Class]
    ],
    zone: ZoneInfo,
) -> schemas.LessonApprovalRead:
    first_log, first_lesson, teacher, subject, _class = members[0]
    start, end = operations.local_times(first_lesson, zone)
    return schemas.LessonApprovalRead(
        kind="lesson",
        id=first_lesson.id,
        teacher_id=teacher.id,
        teacher_name=teacher.name,
        date=first_lesson.school_date,
        start_time=start.strftime(TIME_FORMAT),
        end_time=end.strftime(TIME_FORMAT),
        subject_name=subject.name,
        class_names=sorted(row[4].name for row in members),
        summary=first_log.summary,
        notes=first_log.notes,
        submitted_at=first_log.logged_at,
    )


async def _pending_blocks(
    db: AsyncSession, organization_id: int, year_id: int, version_id: int, zone: ZoneInfo
) -> list[schemas.LessonApprovalRead]:
    rows = (
        await db.execute(
            select(
                models.LessonLog,
                models.OperationalScheduleBlock,
                SchedulerLessonV1,
                models.Teacher,
                models.Subject,
                models.Class,
            )
            .join(
                models.OperationalScheduleBlock,
                and_(
                    models.OperationalScheduleBlock.organization_id
                    == models.LessonLog.organization_id,
                    models.OperationalScheduleBlock.id == models.LessonLog.operational_block_id,
                ),
            )
            .join(
                SchedulerLessonLogV1,
                and_(
                    SchedulerLessonLogV1.organization_id
                    == models.OperationalScheduleBlock.organization_id,
                    SchedulerLessonLogV1.id
                    == models.OperationalScheduleBlock.source_v1_lesson_log_id,
                ),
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
                models.Teacher,
                and_(
                    models.Teacher.organization_id == organization_id,
                    models.Teacher.id == models.OperationalScheduleBlock.teacher_id,
                ),
            )
            .join(
                models.Subject,
                and_(
                    models.Subject.organization_id == organization_id,
                    models.Subject.id == models.OperationalScheduleBlock.subject_id,
                ),
            )
            .join(
                models.Class,
                and_(
                    models.Class.organization_id == organization_id,
                    models.Class.id == models.OperationalScheduleBlock.class_id,
                ),
            )
            .where(
                models.LessonLog.organization_id == organization_id,
                models.LessonLog.status == models.LessonLogStatus.SUBMITTED,
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
                models.OperationalScheduleBlock.origin_kind == models.OperationalBlockOrigin.V1,
                SchedulerLessonLogV1.school_year_id == year_id,
                SchedulerLessonV1.version_id == version_id,
            )
            .order_by(models.OperationalScheduleBlock.id)
        )
    ).all()
    groups: dict[str, list] = defaultdict(list)
    for row in rows:
        groups[row[2].stable_key].append(row)
    return [_block_item(members, zone) for members in groups.values()]


def _block_item(
    members: list[
        tuple[
            models.LessonLog,
            models.OperationalScheduleBlock,
            SchedulerLessonV1,
            models.Teacher,
            models.Subject,
            models.Class,
        ]
    ],
    zone: ZoneInfo,
) -> schemas.LessonApprovalRead:
    first_log, first_block, source_lesson, teacher, subject, _class = members[0]
    start, end = operations.local_times(source_lesson, zone)
    return schemas.LessonApprovalRead(
        kind="operational_block",
        id=first_block.id,
        teacher_id=teacher.id,
        teacher_name=teacher.name,
        date=first_block.date,
        start_time=start.strftime(TIME_FORMAT),
        end_time=end.strftime(TIME_FORMAT),
        subject_name=subject.name,
        class_names=sorted(row[5].name for row in members),
        summary=first_log.summary,
        notes=first_log.notes,
        submitted_at=first_log.logged_at,
    )


async def decide(
    db: AsyncSession,
    organization_id: int,
    *,
    membership_id: int,
    request: schemas.LessonApprovalDecisionRequest,
    now_utc: datetime,
) -> int:
    """Approve or reject every item of the request in the caller's transaction."""
    reason = _rejection_reason(request)
    for item in request.items:
        if item.kind == "lesson":
            await _decide_lesson(
                db,
                organization_id,
                lesson_id=item.id,
                membership_id=membership_id,
                decision=request.decision,
                reason=reason,
                now_utc=now_utc,
            )
        else:
            await _decide_block(
                db,
                organization_id,
                block_id=item.id,
                membership_id=membership_id,
                decision=request.decision,
                reason=reason,
                now_utc=now_utc,
            )
    return len(request.items)


def _rejection_reason(request: schemas.LessonApprovalDecisionRequest) -> str | None:
    if request.decision == "APPROVE":
        return None
    reason = (request.reason or "").strip()
    if not reason:
        raise OperationsError(
            "rejection_reason_required",
            "Indique o motivo da rejeição.",
            status_code=422,
        )
    return reason


async def _decide_lesson(
    db: AsyncSession,
    organization_id: int,
    *,
    lesson_id: int,
    membership_id: int,
    decision: str,
    reason: str | None,
    now_utc: datetime,
) -> None:
    context = await operations.lesson_context(db, organization_id, lesson_id)
    await operations.lock_school_year_state(db, organization_id, context.year.id)
    siblings = await operations.lesson_siblings(db, organization_id, context.lesson)
    logs = await _locked_lesson_logs(db, organization_id, [row.id for row in siblings])
    submitted = [row for row in siblings if _is_submitted(logs.get(row.id))]
    if not submitted:
        raise _not_pending(context.lesson.school_date, context.lesson, context.year)
    if decision == "REJECT":
        for row in submitted:
            _reject(logs[row.id], "REJECTED", reason, membership_id, now_utc)
        return
    first_log = logs[submitted[0].id]
    class_by_lesson = await _class_ids_by_lesson(db, organization_id, siblings)
    submitted_ids = {row.id for row in submitted}
    await operations.record_lesson_log(
        db,
        organization_id,
        membership_id=first_log.logged_by_membership_id,
        lesson_id=submitted[0].id,
        status="COMPLETED",
        summary=first_log.summary,
        notes=first_log.notes,
        now_utc=now_utc,
        absent_class_ids=sorted(
            class_by_lesson[row.id] for row in siblings if row.id not in submitted_ids
        ),
    )
    for row in submitted:
        _approve(logs[row.id], membership_id, now_utc)


async def _decide_block(
    db: AsyncSession,
    organization_id: int,
    *,
    block_id: int,
    membership_id: int,
    decision: str,
    reason: str | None,
    now_utc: datetime,
) -> None:
    block = await db.scalar(
        select(models.OperationalScheduleBlock).where(
            models.OperationalScheduleBlock.id == block_id,
            models.OperationalScheduleBlock.organization_id == organization_id,
            models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
            models.OperationalScheduleBlock.origin_kind == models.OperationalBlockOrigin.V1,
        )
    )
    if block is None or block.source_v1_lesson_log_id is None:
        raise OperationsError(
            "operational_block_not_found", "Bloco operacional não encontrado.", status_code=404
        )
    source_log = await db.scalar(
        select(SchedulerLessonLogV1).where(
            SchedulerLessonLogV1.id == block.source_v1_lesson_log_id,
            SchedulerLessonLogV1.organization_id == organization_id,
        )
    )
    lesson = await db.get(SchedulerLessonV1, source_log.lesson_id) if source_log else None
    if lesson is None:
        raise OperationsError(
            "scheduler_lesson_not_found", "Aula de origem não encontrada.", status_code=404
        )
    year = await db.get(models.SchedulerSchoolYear, lesson.school_year_id)
    await operations.lock_school_year_state(db, organization_id, lesson.school_year_id)
    blocks = await operations.joint_substitute_blocks(db, organization_id, lesson)
    logs = await _locked_block_logs(db, organization_id, [row.id for row in blocks])
    submitted = [row for row in blocks if _is_submitted(logs.get(row.id))]
    if not submitted:
        raise _not_pending(block.date, lesson, year)
    if decision == "REJECT":
        for row in submitted:
            _reject(logs[row.id], models.LessonLogStatus.REJECTED, reason, membership_id, now_utc)
        return
    first_log = logs[submitted[0].id]
    submitted_ids = {row.id for row in submitted}
    await operations.record_operational_lesson_log(
        db,
        organization_id,
        membership_id=first_log.logged_by_membership_id,
        operational_block_id=submitted[0].id,
        payload=schemas.LessonLogCreate(
            status=models.LessonLogStatus.COMPLETED,
            summary=first_log.summary,
            notes=first_log.notes,
            absent_class_ids=sorted(row.class_id for row in blocks if row.id not in submitted_ids),
        ),
        now_utc=now_utc,
    )
    for row in submitted:
        _approve(logs[row.id], membership_id, now_utc)


async def _locked_lesson_logs(
    db: AsyncSession, organization_id: int, lesson_ids: list[int]
) -> dict[int, SchedulerLessonLogV1]:
    rows = await db.scalars(
        select(SchedulerLessonLogV1)
        .where(
            SchedulerLessonLogV1.organization_id == organization_id,
            SchedulerLessonLogV1.lesson_id.in_(lesson_ids),
        )
        .order_by(SchedulerLessonLogV1.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {row.lesson_id: row for row in rows.all()}


async def _locked_block_logs(
    db: AsyncSession, organization_id: int, block_ids: list[int]
) -> dict[int, models.LessonLog]:
    rows = await db.scalars(
        select(models.LessonLog)
        .where(
            models.LessonLog.organization_id == organization_id,
            models.LessonLog.operational_block_id.in_(block_ids),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {row.operational_block_id: row for row in rows.all()}


async def _class_ids_by_lesson(
    db: AsyncSession, organization_id: int, lessons: list[SchedulerLessonV1]
) -> dict[int, int]:
    rows = await db.execute(
        select(SchedulerLessonV1.id, CurricularAssignment.class_id)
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
            SchedulerLessonV1.id.in_([row.id for row in lessons]),
        )
    )
    return dict(rows.all())


def _is_submitted(log) -> bool:
    return log is not None and log.status == "SUBMITTED"


def _approve(log, membership_id: int, now_utc: datetime) -> None:
    log.reviewed_at = now_utc
    log.reviewed_by_membership_id = membership_id
    log.rejection_reason = None


def _reject(log, status, reason: str | None, membership_id: int, now_utc: datetime) -> None:
    log.status = status
    log.rejection_reason = reason
    log.reviewed_at = now_utc
    log.reviewed_by_membership_id = membership_id
    log.updated_at = now_utc


def _not_pending(
    lesson_date: date, lesson: SchedulerLessonV1, year: models.SchedulerSchoolYear
) -> OperationsError:
    start, _end = operations.local_times(lesson, ZoneInfo(year.timezone))
    return OperationsError(
        "lesson_not_pending",
        f"A aula de {lesson_date:%d/%m/%Y} {start:%H:%M} já não está a aguardar aprovação.",
        status_code=409,
    )
