"""School meetings, participant resolution and affected published lessons.

A meeting change previews the published future lessons of its participating
teachers that overlap its date and time. Confirming the change turns those
lessons into absences and withdraws them in the same transaction, following
the internship flow pattern. Past lessons are never touched (I03). Every
meeting mutation records a future-impacting scheduler change (W19).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.domain.serialization import payload_digest
from app.scheduler.infrastructure import jobs as scheduler_jobs
from app.scheduler.infrastructure import occurrences as occurrences_v1
from app.scheduler.infrastructure import operations
from app.scheduler.infrastructure.group_lessons import read_group_lessons
from app.scheduler.infrastructure.models import (
    CurricularAssignment,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.planned_credit import settle_past_lessons
from app.services import building_service, grid_version_service
from app.services.internship_flow_service import AffectedLesson, remove_affected_blocks
from app.services.scheduler_state_service import SchedulerStateService, record_scheduler_change

CONFIRMATION_REQUIRED_MESSAGE = (
    "A reunião ocupa aulas publicadas. Pré-visualize e confirme a alteração."
)
STALE_MESSAGE = "As aulas afetadas mudaram desde a pré-visualização. Repita a pré-visualização."
MEETING_OCCURRENCE_REASON = "Aula retirada por reunião"
VALID_PARTICIPANT_MODES = ("ALL", "LISTED", "ALL_EXCEPT")


class MeetingError(RuntimeError):
    code = "MEETING_INVALID"


class MeetingConfirmationRequired(MeetingError):
    code = "MEETING_CONFIRMATION_REQUIRED"


class MeetingStale(MeetingError):
    code = "MEETING_STALE"


@dataclass(frozen=True)
class MeetingImpact:
    lessons: tuple[AffectedLesson, ...]
    fingerprint: str | None

    @property
    def requires_confirmation(self) -> bool:
        return bool(self.lessons)


def _meeting_not_found() -> AppError:
    return AppError(
        kind="not_found",
        code="resource_not_found",
        detail="Meeting not found",
        public_context={"resource": "meeting"},
    )


def _teacher_not_found() -> AppError:
    return AppError(
        kind="not_found",
        code="resource_not_found",
        detail="Teacher not found",
        public_context={"resource": "teacher"},
    )


def _role_type_not_found() -> AppError:
    return AppError(
        kind="not_found",
        code="resource_not_found",
        detail="Role type not found",
        public_context={"resource": "role_type"},
    )


def _invalid_value(detail: str) -> AppError:
    return AppError(kind="validation", code="validation_error", detail=detail)


async def _lock_role_catalogue(db: AsyncSession, organization_id: int) -> None:
    """Serialize meeting writes with role-type catalogue changes of the school."""
    locked = await db.scalar(
        select(models.Organization.id)
        .where(models.Organization.id == organization_id)
        .with_for_update()
    )
    if locked is None:
        raise AppError(kind="not_found", code="resource_not_found", detail="Organization not found")


async def active_teacher_ids(db: AsyncSession, organization_id: int) -> list[int]:
    """Active teacher profiles of one school, ordered by id."""
    rows = await db.scalars(
        select(models.Teacher.id)
        .join(
            models.OrganizationMembership,
            models.OrganizationMembership.id == models.Teacher.organization_membership_id,
        )
        .where(
            models.Teacher.organization_id == organization_id,
            models.OrganizationMembership.lifecycle_status
            == models.MembershipLifecycleStatus.active,
        )
        .order_by(models.Teacher.id)
    )
    return list(rows.all())


def resolve_participant_teacher_ids(
    participant_mode: str, stored_teacher_ids: list[int], all_teacher_ids: list[int]
) -> list[int]:
    """Teachers who attend a meeting for the given mode (F3-D36, F3-R15)."""
    if participant_mode == "ALL":
        return sorted(set(all_teacher_ids))
    if participant_mode == "LISTED":
        return sorted(set(stored_teacher_ids))
    if participant_mode == "ALL_EXCEPT":
        return sorted(set(all_teacher_ids) - set(stored_teacher_ids))
    raise MeetingError(f"Modo de participantes inválido: {participant_mode}")


async def _meeting_participant_ids(
    db: AsyncSession,
    organization_id: int,
    participant_mode: str,
    stored_teacher_ids: list[int],
) -> list[int]:
    if participant_mode == "LISTED":
        return resolve_participant_teacher_ids(participant_mode, stored_teacher_ids, [])
    all_teachers = await active_teacher_ids(db, organization_id)
    return resolve_participant_teacher_ids(participant_mode, stored_teacher_ids, all_teachers)


async def _validate_inputs(
    db: AsyncSession,
    organization_id: int,
    *,
    start_time: time,
    end_time: time,
    participant_mode: str,
    teacher_ids: list[int],
    building_id: int | None,
    role_type_id: int | None,
) -> None:
    if start_time >= end_time:
        raise _invalid_value("A hora de fim tem de ser depois da hora de início.")
    if participant_mode not in VALID_PARTICIPANT_MODES:
        raise _invalid_value("Modo de participantes inválido.")
    if len(set(teacher_ids)) != len(teacher_ids):
        raise _invalid_value("Os professores não podem estar duplicados.")
    if building_id is not None:
        await building_service.resolve_building(db, organization_id, building_id)
    if role_type_id is not None:
        role_type = await db.scalar(
            select(models.SchoolRoleType.id).where(
                models.SchoolRoleType.id == role_type_id,
                models.SchoolRoleType.organization_id == organization_id,
                models.SchoolRoleType.is_archived.is_(False),
            )
        )
        if role_type is None:
            raise _role_type_not_found()
    if teacher_ids:
        found = set(
            (
                await db.scalars(
                    select(models.Teacher.id).where(
                        models.Teacher.organization_id == organization_id,
                        models.Teacher.id.in_(set(teacher_ids)),
                    )
                )
            ).all()
        )
        if len(found) != len(set(teacher_ids)):
            raise _teacher_not_found()


async def _stored_teacher_links(
    db: AsyncSession, organization_id: int, meeting_ids: list[int]
) -> dict[int, list[int]]:
    if not meeting_ids:
        return {}
    links: dict[int, list[int]] = {}
    rows = await db.execute(
        select(
            models.SchoolMeetingTeacher.meeting_id,
            models.SchoolMeetingTeacher.teacher_id,
        )
        .where(
            models.SchoolMeetingTeacher.organization_id == organization_id,
            models.SchoolMeetingTeacher.meeting_id.in_(meeting_ids),
        )
        .order_by(models.SchoolMeetingTeacher.meeting_id, models.SchoolMeetingTeacher.teacher_id)
    )
    for meeting_id, teacher_id in rows.all():
        links.setdefault(meeting_id, []).append(teacher_id)
    return links


def _meeting_snapshot(meeting: models.SchoolMeeting, teacher_ids: list[int]) -> dict[str, Any]:
    return {
        "title": meeting.title,
        "date": meeting.date,
        "start_time": meeting.start_time,
        "end_time": meeting.end_time,
        "building_id": meeting.building_id,
        "role_type_id": meeting.role_type_id,
        "participant_mode": meeting.participant_mode,
        "teacher_ids": sorted(teacher_ids),
    }


async def _meeting_reads(
    db: AsyncSession, organization_id: int, meetings: list[models.SchoolMeeting]
) -> list[schemas.SchoolMeetingRead]:
    if not meetings:
        return []
    links = await _stored_teacher_links(db, organization_id, [meeting.id for meeting in meetings])
    all_teachers: list[int] | None = None
    reads = []
    for meeting in meetings:
        stored = links.get(meeting.id, [])
        if meeting.participant_mode == "LISTED":
            participants = resolve_participant_teacher_ids("LISTED", stored, [])
        else:
            if all_teachers is None:
                all_teachers = await active_teacher_ids(db, organization_id)
            participants = resolve_participant_teacher_ids(
                meeting.participant_mode, stored, all_teachers
            )
        reads.append(
            schemas.SchoolMeetingRead(
                id=meeting.id,
                organization_id=meeting.organization_id,
                title=meeting.title,
                date=meeting.date,
                start_time=meeting.start_time,
                end_time=meeting.end_time,
                building_id=meeting.building_id,
                role_type_id=meeting.role_type_id,
                participant_mode=meeting.participant_mode,
                teacher_ids=stored,
                participant_teacher_ids=participants,
            )
        )
    return reads


async def _load_meeting(
    db: AsyncSession, organization_id: int, meeting_id: int, *, for_update: bool = False
) -> models.SchoolMeeting:
    query = select(models.SchoolMeeting).where(
        models.SchoolMeeting.id == meeting_id,
        models.SchoolMeeting.organization_id == organization_id,
    )
    if for_update:
        query = query.with_for_update()
    meeting = await db.scalar(query)
    if meeting is None:
        raise _meeting_not_found()
    return meeting


async def list_meetings(
    db: AsyncSession,
    organization_id: int,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[schemas.SchoolMeetingRead]:
    query = select(models.SchoolMeeting).where(
        models.SchoolMeeting.organization_id == organization_id
    )
    if date_from is not None:
        query = query.where(models.SchoolMeeting.date >= date_from)
    if date_to is not None:
        query = query.where(models.SchoolMeeting.date <= date_to)
    meetings = list(
        (
            await db.scalars(
                query.order_by(
                    models.SchoolMeeting.date,
                    models.SchoolMeeting.start_time,
                    models.SchoolMeeting.id,
                )
            )
        ).all()
    )
    return await _meeting_reads(db, organization_id, meetings)


# ============================================================
# AFFECTED PUBLISHED LESSONS (W23, F3-R15, I03)
# ============================================================


async def _compute_impact(
    db: AsyncSession,
    organization_id: int,
    *,
    meeting_date: date,
    start_time: time,
    end_time: time,
    participant_ids: list[int],
    now_utc: datetime,
) -> MeetingImpact:
    if not participant_ids:
        return MeetingImpact(lessons=(), fingerprint=None)
    today = await grid_version_service.school_today(db, organization_id)
    if meeting_date < today:
        return MeetingImpact(lessons=(), fingerprint=None)

    given_substitute = (
        select(models.LessonLog.id)
        .join(
            models.OperationalScheduleBlock,
            models.OperationalScheduleBlock.id == models.LessonLog.operational_block_id,
        )
        .where(
            models.LessonLog.organization_id == organization_id,
            models.LessonLog.status == models.LessonLogStatus.COMPLETED,
            models.OperationalScheduleBlock.organization_id == organization_id,
            models.OperationalScheduleBlock.source_v1_lesson_log_id == SchedulerLessonLogV1.id,
        )
        .exists()
    )
    substitute_log = aliased(SchedulerLessonLogV1)
    active_substitute = (
        select(models.OperationalScheduleBlock.id)
        .select_from(models.OperationalScheduleBlock)
        .join(
            substitute_log,
            (substitute_log.organization_id == models.OperationalScheduleBlock.organization_id)
            & (substitute_log.id == models.OperationalScheduleBlock.source_v1_lesson_log_id),
        )
        .where(
            models.OperationalScheduleBlock.organization_id == organization_id,
            models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
            substitute_log.organization_id == organization_id,
            substitute_log.lesson_id == SchedulerLessonV1.id,
        )
        .exists()
    )
    lessons_query = (
        select(
            SchedulerLessonV1,
            CurricularAssignment,
            models.Class.name,
            models.Subject.name,
            models.SchedulerSchoolYear.timezone,
            SchedulerLessonLogV1,
        )
        .join(
            SchedulerVersionV1,
            (SchedulerVersionV1.id == SchedulerLessonV1.version_id)
            & (SchedulerVersionV1.organization_id == organization_id),
        )
        .join(
            models.SchedulerSchoolYear,
            (models.SchedulerSchoolYear.id == SchedulerLessonV1.school_year_id)
            & (models.SchedulerSchoolYear.organization_id == organization_id),
        )
        .join(
            CurricularAssignment,
            (CurricularAssignment.id == SchedulerLessonV1.assignment_id)
            & (CurricularAssignment.organization_id == organization_id),
        )
        .join(
            models.Class,
            (models.Class.id == CurricularAssignment.class_id)
            & (models.Class.organization_id == organization_id),
        )
        .join(
            models.Subject,
            (models.Subject.id == CurricularAssignment.subject_id)
            & (models.Subject.organization_id == organization_id),
        )
        .outerjoin(
            SchedulerLessonLogV1,
            (SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id)
            & (SchedulerLessonLogV1.organization_id == organization_id),
        )
        .where(
            SchedulerLessonV1.organization_id == organization_id,
            SchedulerVersionV1.status == "ACTIVE",
            models.SchedulerSchoolYear.is_active.is_(True),
            SchedulerLessonV1.school_date == meeting_date,
            SchedulerLessonV1.teacher_id.in_(participant_ids),
            SchedulerLessonLogV1.withdrawn_at.is_(None),
            (SchedulerLessonLogV1.id.is_(None) | (SchedulerLessonLogV1.status != "COMPLETED")),
            ~given_substitute,
            ~active_substitute,
        )
    )
    if meeting_date == today:
        # I03: same-day lessons that already started are never withdrawn.
        lessons_query = lessons_query.where(SchedulerLessonV1.starts_at > now_utc)
    rows = (
        await db.execute(lessons_query.order_by(SchedulerLessonV1.starts_at, SchedulerLessonV1.id))
    ).all()

    slot_cache: dict[tuple[int, date], dict[tuple[int, Any], int]] = {}
    lessons: list[AffectedLesson] = []
    seen: set[tuple[int, int]] = set()
    for lesson, assignment, class_name, subject_name, timezone_name, log in rows:
        zone = ZoneInfo(timezone_name)
        lesson_start_local = lesson.starts_at.astimezone(zone)
        meeting_start = datetime.combine(meeting_date, start_time, tzinfo=zone)
        meeting_end = datetime.combine(meeting_date, end_time, tzinfo=zone)
        if lesson.starts_at >= meeting_end or lesson.ends_at <= meeting_start:
            continue
        cache_key = (assignment.class_id, lesson.school_date)
        if cache_key not in slot_cache:
            grid_slots = await operations.class_grid_timeslot_ids(
                db, organization_id, assignment.class_id, lesson.school_date
            )
            slot_cache[cache_key] = {
                (day_of_week, slot_start): slot_id
                for (day_of_week, slot_start, _slot_end), slot_id in grid_slots.items()
            }
        slot_id = slot_cache[cache_key].get(
            (
                lesson.school_date.weekday(),
                lesson_start_local.time().replace(tzinfo=None),
            ),
            0,
        )
        lessons.append(
            AffectedLesson(
                lesson_id=lesson.id,
                class_id=assignment.class_id,
                class_name=class_name,
                subject_id=assignment.subject_id,
                subject_name=subject_name,
                date=lesson.school_date,
                timeslot_id=slot_id,
                duration_minutes=lesson.physical_minutes,
                log_id=log.id if log else None,
                log_status=log.status if log else None,
                occurrence_id=log.id if log and log.status == "OCCURRENCE" else None,
                occurrence_status=log.decision if log else None,
            )
        )
        seen.add((lesson.id, assignment.class_id))

    block_rows = (
        await db.execute(
            select(
                models.OperationalScheduleBlock,
                models.Timeslot,
                SchedulerLessonLogV1,
                SchedulerLessonV1,
                models.Class.name,
                models.Subject.name,
                models.SchedulerSchoolYear.timezone,
            )
            .join(
                models.Timeslot,
                (models.Timeslot.id == models.OperationalScheduleBlock.timeslot_id)
                & (models.Timeslot.organization_id == organization_id),
            )
            .join(
                SchedulerLessonLogV1,
                (SchedulerLessonLogV1.id == models.OperationalScheduleBlock.source_v1_lesson_log_id)
                & (SchedulerLessonLogV1.organization_id == organization_id),
            )
            .join(
                SchedulerLessonV1,
                (SchedulerLessonV1.id == SchedulerLessonLogV1.lesson_id)
                & (SchedulerLessonV1.organization_id == organization_id),
            )
            .join(
                SchedulerVersionV1,
                (SchedulerVersionV1.id == SchedulerLessonV1.version_id)
                & (SchedulerVersionV1.organization_id == organization_id),
            )
            .join(
                models.SchedulerSchoolYear,
                (models.SchedulerSchoolYear.id == SchedulerLessonV1.school_year_id)
                & (models.SchedulerSchoolYear.organization_id == organization_id),
            )
            .join(
                models.Class,
                (models.Class.id == models.OperationalScheduleBlock.class_id)
                & (models.Class.organization_id == organization_id),
            )
            .join(
                models.Subject,
                (models.Subject.id == models.OperationalScheduleBlock.subject_id)
                & (models.Subject.organization_id == organization_id),
            )
            .where(
                models.OperationalScheduleBlock.organization_id == organization_id,
                models.OperationalScheduleBlock.date == meeting_date,
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
                models.OperationalScheduleBlock.execution_status
                != models.OperationalBlockExecutionStatus.COMPLETED,
                models.OperationalScheduleBlock.teacher_id.in_(participant_ids),
                SchedulerVersionV1.status == "ACTIVE",
                models.SchedulerSchoolYear.is_active.is_(True),
                SchedulerLessonLogV1.withdrawn_at.is_(None),
            )
            .order_by(
                models.OperationalScheduleBlock.timeslot_id,
                models.OperationalScheduleBlock.id,
            )
        )
    ).all()
    for block, timeslot, source_log, lesson, class_name, subject_name, timezone_name in block_rows:
        if timeslot.start_time >= end_time or timeslot.end_time <= start_time:
            continue
        zone = ZoneInfo(timezone_name)
        block_start = datetime.combine(meeting_date, timeslot.start_time, tzinfo=zone)
        if meeting_date == today and block_start <= now_utc:
            continue
        key = (lesson.id, block.class_id)
        if key in seen:
            continue
        seen.add(key)
        duration = (timeslot.end_time.hour * 60 + timeslot.end_time.minute) - (
            timeslot.start_time.hour * 60 + timeslot.start_time.minute
        )
        lessons.append(
            AffectedLesson(
                lesson_id=lesson.id,
                class_id=block.class_id,
                class_name=class_name,
                subject_id=block.subject_id,
                subject_name=subject_name,
                date=block.date,
                timeslot_id=block.timeslot_id,
                duration_minutes=duration if duration > 0 else lesson.physical_minutes,
                log_id=source_log.id,
                log_status=source_log.status,
                occurrence_id=source_log.id if source_log.status == "OCCURRENCE" else None,
                occurrence_status=source_log.decision,
            )
        )

    if not lessons:
        return MeetingImpact(lessons=(), fingerprint=None)
    result = tuple(lessons)
    return MeetingImpact(
        lessons=result,
        fingerprint=payload_digest(
            {"lessons": [lesson.fingerprint_payload() for lesson in result]}
        ),
    )


async def _compute_group_impact(
    db: AsyncSession,
    organization_id: int,
    *,
    meeting_date: date,
    start_time: time,
    end_time: time,
    participant_ids: list[int],
    now_utc: datetime,
) -> list[schemas.AffectedGroupLessonRead]:
    """Group lessons of participating teachers at the meeting hour, informative only."""
    if not participant_ids:
        return []
    today = await grid_version_service.school_today(db, organization_id)
    if meeting_date < today:
        return []
    year = await SchedulerStateService(db).get_active_school_year(organization_id)
    if year is None:
        return []
    version_id = await db.scalar(
        select(SchedulerVersionV1.id)
        .where(
            SchedulerVersionV1.organization_id == organization_id,
            SchedulerVersionV1.school_year_id == year.id,
            SchedulerVersionV1.status == "ACTIVE",
        )
        .order_by(SchedulerVersionV1.id.desc())
        .limit(1)
    )
    if version_id is None:
        return []
    zone = ZoneInfo(year.timezone)
    meeting_start = datetime.combine(meeting_date, start_time, tzinfo=zone)
    meeting_end = datetime.combine(meeting_date, end_time, tzinfo=zone)
    participants = set(participant_ids)
    rows = await read_group_lessons(
        db, organization_id, year.id, version_id, dates=(meeting_date, meeting_date, zone)
    )
    result = []
    for row in rows:
        if row.teacher_id not in participants:
            continue
        if row.starts_at >= meeting_end or row.ends_at <= meeting_start:
            continue
        if meeting_date == today and row.starts_at <= now_utc:
            continue
        start_local = row.starts_at.astimezone(zone)
        result.append(
            schemas.AffectedGroupLessonRead(
                group_id=row.group_id,
                group_name=row.group_name,
                class_names=[name for _class_id, name in row.classes],
                teacher_name=row.teacher_name,
                date=start_local.date(),
                start_time=start_local.time(),
                end_time=row.ends_at.astimezone(zone).time(),
            )
        )
    return result


def _require_confirmation(impact: MeetingImpact, fingerprint: str | None) -> None:
    if fingerprint is not None:
        if fingerprint != impact.fingerprint:
            raise MeetingStale(STALE_MESSAGE)
        return
    if impact.requires_confirmation:
        raise MeetingConfirmationRequired(CONFIRMATION_REQUIRED_MESSAGE)


async def _lock_scheduler_state(
    db: AsyncSession, organization_id: int
) -> models.SchedulerSchoolYear | None:
    state_service = SchedulerStateService(db)
    school_year = await state_service.get_active_school_year(organization_id, for_update=True)
    if school_year is None:
        return None
    await state_service.get_or_create_state(organization_id, school_year.id)
    await state_service.get_state(organization_id, school_year.id, for_update=True)
    return school_year


async def _lock_affected_occurrences(
    db: AsyncSession, organization_id: int, lesson_ids: list[int]
) -> None:
    ids = sorted(set(lesson_ids))
    if not ids:
        return
    await db.execute(
        select(SchedulerLessonLogV1.id)
        .where(
            SchedulerLessonLogV1.organization_id == organization_id,
            SchedulerLessonLogV1.lesson_id.in_(ids),
        )
        .order_by(SchedulerLessonLogV1.id)
        .with_for_update()
    )


async def _stable_impact(
    db: AsyncSession,
    organization_id: int,
    *,
    meeting_date: date,
    start_time: time,
    end_time: time,
    participant_ids: list[int],
    now_utc: datetime,
) -> MeetingImpact:
    """Recompute the impact while holding the affected logs so confirmation stays exact."""
    impact = await _compute_impact(
        db,
        organization_id,
        meeting_date=meeting_date,
        start_time=start_time,
        end_time=end_time,
        participant_ids=participant_ids,
        now_utc=now_utc,
    )
    for _ in range(3):
        ids = [lesson.lesson_id for lesson in impact.lessons]
        await _lock_affected_occurrences(db, organization_id, ids)
        refreshed = await _compute_impact(
            db,
            organization_id,
            meeting_date=meeting_date,
            start_time=start_time,
            end_time=end_time,
            participant_ids=participant_ids,
            now_utc=now_utc,
        )
        if [lesson.lesson_id for lesson in refreshed.lessons] == ids:
            return refreshed
        impact = refreshed
    raise MeetingStale(STALE_MESSAGE)


async def _record_meeting_occurrences(
    db: AsyncSession,
    organization_id: int,
    lessons: tuple[AffectedLesson, ...],
    changed_by_membership_id: int | None,
) -> None:
    if not lessons:
        return
    if changed_by_membership_id is None:
        raise MeetingError("A reunião que retira aulas exige um membro responsável.")
    for lesson in lessons:
        await operations.record_lesson_log(
            db,
            organization_id,
            membership_id=changed_by_membership_id,
            lesson_id=lesson.lesson_id,
            status="OCCURRENCE",
            summary=None,
            notes=MEETING_OCCURRENCE_REASON,
            now_utc=datetime.now(UTC),
            include_siblings=False,
        )
        log = await db.scalar(
            select(SchedulerLessonLogV1).where(
                SchedulerLessonLogV1.organization_id == organization_id,
                SchedulerLessonLogV1.lesson_id == lesson.lesson_id,
            )
        )
        if log is None:
            continue
        await occurrences_v1.update_occurrence(
            db,
            organization_id,
            log.id,
            schemas.LessonOccurrenceUpdate(
                status=models.LessonOccurrenceStatus.GAP, version=log.revision
            ),
            decided_by_membership_id=changed_by_membership_id,
        )


def _preview_response(
    impact: MeetingImpact,
    participant_ids: list[int],
    group_lessons: list[schemas.AffectedGroupLessonRead] | None = None,
) -> schemas.MeetingChangePreviewRead:
    lessons = [
        schemas.AffectedLessonRead(
            lesson_id=lesson.lesson_id,
            class_id=lesson.class_id,
            class_name=lesson.class_name,
            subject_id=lesson.subject_id,
            subject_name=lesson.subject_name,
            date=lesson.date,
            timeslot_id=lesson.timeslot_id,
            duration_minutes=lesson.duration_minutes,
        )
        for lesson in impact.lessons
    ]
    group_lessons = group_lessons or []
    if lessons:
        message = (
            f"{len(lessons)} aula(s) serão retiradas do horário ativo. "
            "As aulas já dadas e os registos existentes são preservados."
        )
    elif group_lessons:
        message = ""
    else:
        message = "Sem aulas afetadas: o horário publicado não muda."
    if group_lessons:
        group_message = (
            f"A reunião coincide com {len(group_lessons)} aula(s) de grupo, "
            "que continuam no horário."
        )
        message = f"{message} {group_message}" if message else group_message
    return schemas.MeetingChangePreviewRead(
        requires_confirmation=impact.requires_confirmation,
        confirmation_fingerprint=impact.fingerprint,
        affected_lessons=lessons,
        affected_group_lessons=group_lessons,
        participant_teacher_ids=participant_ids,
        message=message,
    )


async def preview_change(
    db: AsyncSession, organization_id: int, data: schemas.MeetingChangePreviewRequest
) -> schemas.MeetingChangePreviewRead:
    if data.operation == "delete":
        meeting = await _load_meeting(db, organization_id, data.meeting_id)
        links = await _stored_teacher_links(db, organization_id, [meeting.id])
        participants = await _meeting_participant_ids(
            db, organization_id, meeting.participant_mode, links.get(meeting.id, [])
        )
        return schemas.MeetingChangePreviewRead(
            requires_confirmation=False,
            affected_lessons=[],
            participant_teacher_ids=participants,
            message="Eliminar uma reunião não repõe aulas. Nenhuma aula será retirada do horário.",
        )

    if data.operation == "update":
        meeting = await _load_meeting(db, organization_id, data.meeting_id)
        stored = (await _stored_teacher_links(db, organization_id, [meeting.id])).get(
            meeting.id, []
        )
        fields = data.model_fields_set
        date_value = data.date
        start_time = data.start_time
        end_time = data.end_time
        participant_mode = data.participant_mode
        teacher_ids = data.teacher_ids if "teacher_ids" in fields else stored
        building_id = data.building_id if "building_id" in fields else meeting.building_id
        role_type_id = data.role_type_id if "role_type_id" in fields else meeting.role_type_id
    else:
        date_value = data.date
        start_time = data.start_time
        end_time = data.end_time
        participant_mode = data.participant_mode
        teacher_ids = data.teacher_ids
        building_id = data.building_id
        role_type_id = data.role_type_id
    assert date_value is not None and start_time is not None and end_time is not None
    assert participant_mode is not None
    effective_teacher_ids = [] if participant_mode == "ALL" else teacher_ids
    await _validate_inputs(
        db,
        organization_id,
        start_time=start_time,
        end_time=end_time,
        participant_mode=participant_mode,
        teacher_ids=teacher_ids,
        building_id=building_id,
        role_type_id=role_type_id,
    )
    participants = await _meeting_participant_ids(
        db, organization_id, participant_mode, effective_teacher_ids
    )
    now_utc = scheduler_jobs.scheduler_now()
    impact = await _compute_impact(
        db,
        organization_id,
        meeting_date=date_value,
        start_time=start_time,
        end_time=end_time,
        participant_ids=participants,
        now_utc=now_utc,
    )
    group_lessons = await _compute_group_impact(
        db,
        organization_id,
        meeting_date=date_value,
        start_time=start_time,
        end_time=end_time,
        participant_ids=participants,
        now_utc=now_utc,
    )
    return _preview_response(impact, participants, group_lessons)


async def create_meeting(
    db: AsyncSession,
    organization_id: int,
    data: schemas.SchoolMeetingCreate,
    changed_by_membership_id: int | None = None,
) -> schemas.SchoolMeetingRead:
    await _lock_role_catalogue(db, organization_id)
    await _validate_inputs(
        db,
        organization_id,
        start_time=data.start_time,
        end_time=data.end_time,
        participant_mode=data.participant_mode,
        teacher_ids=data.teacher_ids,
        building_id=data.building_id,
        role_type_id=data.role_type_id,
    )
    year = await _lock_scheduler_state(db, organization_id)
    now_utc = scheduler_jobs.scheduler_now()
    if year is not None:
        await settle_past_lessons(db, organization_id, year, now_utc)
    stored_teacher_ids = [] if data.participant_mode == "ALL" else data.teacher_ids
    participants = await _meeting_participant_ids(
        db, organization_id, data.participant_mode, stored_teacher_ids
    )
    impact = await _stable_impact(
        db,
        organization_id,
        meeting_date=data.date,
        start_time=data.start_time,
        end_time=data.end_time,
        participant_ids=participants,
        now_utc=now_utc,
    )
    _require_confirmation(impact, data.confirmation_fingerprint)

    meeting = models.SchoolMeeting(
        organization_id=organization_id,
        title=data.title,
        date=data.date,
        start_time=data.start_time,
        end_time=data.end_time,
        building_id=data.building_id,
        role_type_id=data.role_type_id,
        participant_mode=data.participant_mode,
    )
    db.add(meeting)
    await db.flush()
    for teacher_id in stored_teacher_ids:
        db.add(
            models.SchoolMeetingTeacher(
                organization_id=organization_id,
                meeting_id=meeting.id,
                teacher_id=teacher_id,
            )
        )
    await db.flush()
    await _record_meeting_occurrences(db, organization_id, impact.lessons, changed_by_membership_id)
    await remove_affected_blocks(db, organization_id, impact.lessons)
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="MEETING",
        entity_id=meeting.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=_meeting_snapshot(meeting, stored_teacher_ids),
        changed_by_membership_id=changed_by_membership_id,
        metadata={"removed_lesson_count": len(impact.lessons), "title": meeting.title},
    )
    await db.flush()
    return (await _meeting_reads(db, organization_id, [meeting]))[0]


async def update_meeting(
    db: AsyncSession,
    organization_id: int,
    meeting_id: int,
    data: schemas.SchoolMeetingUpdate,
    changed_by_membership_id: int | None = None,
) -> schemas.SchoolMeetingRead:
    await _lock_role_catalogue(db, organization_id)
    year = await _lock_scheduler_state(db, organization_id)
    now_utc = scheduler_jobs.scheduler_now()
    if year is not None:
        await settle_past_lessons(db, organization_id, year, now_utc)
    meeting = await _load_meeting(db, organization_id, meeting_id, for_update=True)
    stored_before = (await _stored_teacher_links(db, organization_id, [meeting.id])).get(
        meeting.id, []
    )
    before = _meeting_snapshot(meeting, stored_before)
    fields = data.model_fields_set

    title = data.title if data.title is not None else meeting.title
    meeting_date = data.date if data.date is not None else meeting.date
    start_time = data.start_time if data.start_time is not None else meeting.start_time
    end_time = data.end_time if data.end_time is not None else meeting.end_time
    participant_mode = (
        data.participant_mode if data.participant_mode is not None else meeting.participant_mode
    )
    requested_teacher_ids = data.teacher_ids if data.teacher_ids is not None else stored_before
    teacher_ids = [] if participant_mode == "ALL" else requested_teacher_ids
    building_id = data.building_id if "building_id" in fields else meeting.building_id
    role_type_id = data.role_type_id if "role_type_id" in fields else meeting.role_type_id
    await _validate_inputs(
        db,
        organization_id,
        start_time=start_time,
        end_time=end_time,
        participant_mode=participant_mode,
        teacher_ids=requested_teacher_ids,
        building_id=building_id,
        role_type_id=role_type_id,
    )
    participants = await _meeting_participant_ids(
        db, organization_id, participant_mode, teacher_ids
    )
    impact = await _stable_impact(
        db,
        organization_id,
        meeting_date=meeting_date,
        start_time=start_time,
        end_time=end_time,
        participant_ids=participants,
        now_utc=now_utc,
    )
    _require_confirmation(impact, data.confirmation_fingerprint)

    meeting.title = title
    meeting.date = meeting_date
    meeting.start_time = start_time
    meeting.end_time = end_time
    meeting.participant_mode = participant_mode
    if "building_id" in fields:
        meeting.building_id = data.building_id
    if "role_type_id" in fields:
        meeting.role_type_id = data.role_type_id
    replace_links = (
        participant_mode == "ALL" or "teacher_ids" in fields or "participant_mode" in fields
    )
    if replace_links:
        await db.execute(
            delete(models.SchoolMeetingTeacher).where(
                models.SchoolMeetingTeacher.organization_id == organization_id,
                models.SchoolMeetingTeacher.meeting_id == meeting.id,
            )
        )
        for teacher_id in teacher_ids:
            db.add(
                models.SchoolMeetingTeacher(
                    organization_id=organization_id,
                    meeting_id=meeting.id,
                    teacher_id=teacher_id,
                )
            )
    await db.flush()
    await _record_meeting_occurrences(db, organization_id, impact.lessons, changed_by_membership_id)
    await remove_affected_blocks(db, organization_id, impact.lessons)
    after_links = (await _stored_teacher_links(db, organization_id, [meeting.id])).get(
        meeting.id, []
    )
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="MEETING",
        entity_id=meeting.id,
        operation=models.SchedulerStateChangeOperation.UPDATE,
        before=before,
        after=_meeting_snapshot(meeting, after_links),
        changed_by_membership_id=changed_by_membership_id,
        metadata={"removed_lesson_count": len(impact.lessons), "title": meeting.title},
    )
    await db.flush()
    return (await _meeting_reads(db, organization_id, [meeting]))[0]


async def delete_meeting(
    db: AsyncSession,
    organization_id: int,
    meeting_id: int,
    changed_by_membership_id: int | None = None,
) -> None:
    await _lock_role_catalogue(db, organization_id)
    await _lock_scheduler_state(db, organization_id)
    meeting = await _load_meeting(db, organization_id, meeting_id, for_update=True)
    stored = (await _stored_teacher_links(db, organization_id, [meeting.id])).get(meeting.id, [])
    before = _meeting_snapshot(meeting, stored)
    await db.execute(
        delete(models.SchoolMeetingTeacher).where(
            models.SchoolMeetingTeacher.organization_id == organization_id,
            models.SchoolMeetingTeacher.meeting_id == meeting.id,
        )
    )
    await db.delete(meeting)
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="MEETING",
        entity_id=meeting_id,
        operation=models.SchedulerStateChangeOperation.DELETE,
        before=before,
        after=None,
        changed_by_membership_id=changed_by_membership_id,
        metadata={"removed_lesson_count": 0, "title": before["title"]},
    )
    await db.flush()
