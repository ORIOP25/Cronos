"""Direction timetable exports: batch reads, PDF/ZIP rendering and history.

The pure drawing lives in ``app.exports.timetable_pdf``. This service reads the
same published data as the weekly grid (``operations.week_schedule`` and
``role_service.teachers_role_week``), renders one file at a time per process in
a worker thread, and records every export in ``schedule_export``.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.api.deps import flush_and_commit_for_export, resume_tenant_context
from app.core.exceptions import AppError
from app.exports import (
    HolidayEntry,
    SubjectTeacherEntry,
    TimetableBlock,
    TimetableEntity,
    TimetablePdfRequest,
    build_pdfs_zip,
    render_timetables_pdf,
)
from app.scheduler.infrastructure import operations, publication
from app.scheduler.infrastructure.models import CurricularAssignment
from app.services import grid_version_service, role_service

EXPORT_LOCK = threading.Lock()
EXPORT_LOCK_TIMEOUT_SECONDS_DEFAULT = 20.0
EXPORT_LOCK_TIMEOUT_SECONDS = EXPORT_LOCK_TIMEOUT_SECONDS_DEFAULT
MAX_EXPORT_DAYS = 83
CONTEXT_HISTORY_LIMIT = 10
DEFAULT_RANGE_DAYS = 27

NO_LESSONS_DETAIL = "Não há aulas nessas datas."
BUSY_DETAIL = "Tente dentro de momentos."
INVALID_RANGE_DETAIL = "A data final tem de ser depois da data inicial."
TOO_LONG_DETAIL = "Escolha um período até 12 semanas."

EXPORT_KINDS = {
    "classes": "PDF_CLASSES",
    "teachers": "PDF_TEACHERS",
    "zip": "PDF_ZIP",
}


@dataclass(frozen=True)
class ExportFile:
    content: bytes
    media_type: str
    file_name: str
    revision_number: int
    sha256: str
    unpublished_warning: bool


def _no_lessons_error() -> AppError:
    return AppError(kind="validation", code="export_no_lessons", detail=NO_LESSONS_DETAIL)


def _busy_error() -> AppError:
    return AppError(
        kind="unavailable",
        code="export_busy",
        detail=BUSY_DETAIL,
        public_retryable=True,
    )


def _range_error(detail: str) -> AppError:
    return AppError(kind="validation", code="validation_error", detail=detail)


def _not_found_error(detail: str) -> AppError:
    return AppError(kind="not_found", code="resource_not_found", detail=detail)


def _render_pdf(request: TimetablePdfRequest) -> bytes:
    return render_timetables_pdf(request)


def _render_zip_bundle(jobs: list[tuple[str, TimetablePdfRequest]]) -> bytes:
    return build_pdfs_zip([(name, _render_pdf(request)) for name, request in jobs])


def _validate_dates(date_from: date, date_to: date) -> None:
    if date_to < date_from:
        raise _range_error(INVALID_RANGE_DETAIL)
    if (date_to - date_from).days > MAX_EXPORT_DAYS:
        raise _range_error(TOO_LONG_DETAIL)


def _mondays(date_from: date, date_to: date) -> list[date]:
    current = publication.monday_of(date_from)
    last = publication.monday_of(date_to)
    mondays: list[date] = []
    while current <= last:
        mondays.append(current)
        current += timedelta(days=7)
    return mondays


def _date_span(start: date, end: date, date_from: date, date_to: date) -> set[date]:
    first = max(start, date_from)
    last = min(end, date_to)
    if last < first:
        return set()
    return {first + timedelta(days=offset) for offset in range((last - first).days + 1)}


def _slot_date(slot: dict) -> date | None:
    value = slot.get("date")
    if value is None:
        return None
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _slot_times(slot: dict) -> tuple[time, time] | None:
    info = slot.get("timeslot") or {}
    start = info.get("start_time")
    end = info.get("end_time")
    if not start or not end:
        return None
    return time.fromisoformat(str(start)), time.fromisoformat(str(end))


def _slot_cancelled(slot: dict) -> bool:
    return slot.get("occurrence_status") == "GAP" and slot.get("lesson_log_status") == "OCCURRENCE"


def _slot_subject(slot: dict) -> str:
    if slot.get("block_source") == "group":
        group = slot.get("student_group") or {}
        return str(group.get("name") or "Grupo")
    subject = slot.get("subject") or {}
    return str(subject.get("name") or "")


def _slot_building_name(slot: dict) -> str | None:
    building = slot.get("building")
    return building.get("name") if isinstance(building, dict) else None


def _class_block(slot: dict, class_name: str) -> TimetableBlock | None:
    school_date = _slot_date(slot)
    times = _slot_times(slot)
    if school_date is None or times is None:
        return None
    teacher = slot.get("teacher") or {}
    room = slot.get("room") or {}
    return TimetableBlock(
        school_date=school_date,
        start_time=times[0],
        end_time=times[1],
        subject_name=_slot_subject(slot),
        teacher_name=str(teacher.get("name") or ""),
        class_names=(class_name,),
        room_name=room.get("name") if isinstance(room, dict) else None,
        building_name=_slot_building_name(slot),
        kind="group" if slot.get("block_source") == "group" else "lesson",
        cancelled=_slot_cancelled(slot),
    )


def _class_blocks_by_class(slots: list[dict]) -> dict[int, list[TimetableBlock]]:
    blocks: dict[int, list[TimetableBlock]] = defaultdict(list)
    for slot in slots:
        if slot.get("block_source") == "group":
            for info in slot.get("class_infos") or []:
                block = _class_block(slot, str(info["name"]))
                if block is not None:
                    blocks[int(info["id"])].append(block)
            continue
        info = slot.get("class_info")
        if not info:
            continue
        block = _class_block(slot, str(info["name"]))
        if block is not None:
            blocks[int(info["id"])].append(block)
    return blocks


def _teacher_blocks_by_teacher(slots: list[dict]) -> dict[int, list[TimetableBlock]]:
    buckets: dict[tuple[int, str], list[dict]] = {}
    for index, slot in enumerate(slots):
        teacher = slot.get("teacher") or {}
        teacher_id = teacher.get("id")
        if teacher_id is None:
            continue
        key = (int(teacher_id), str(slot.get("_stable_key") or f"slot-{index}"))
        buckets.setdefault(key, []).append(slot)

    blocks: dict[int, list[TimetableBlock]] = defaultdict(list)
    for (teacher_id, _key), rows in buckets.items():
        base = rows[0]
        school_date = _slot_date(base)
        times = _slot_times(base)
        if school_date is None or times is None:
            continue
        names: set[str] = set()
        for row in rows:
            info = row.get("class_info")
            if info and info.get("name"):
                names.add(str(info["name"]))
            for class_info in row.get("class_infos") or []:
                if class_info.get("name"):
                    names.add(str(class_info["name"]))
        teacher = base.get("teacher") or {}
        room = base.get("room") or {}
        blocks[teacher_id].append(
            TimetableBlock(
                school_date=school_date,
                start_time=times[0],
                end_time=times[1],
                subject_name=_slot_subject(base),
                teacher_name=str(teacher.get("name") or ""),
                class_names=tuple(sorted(names)),
                room_name=room.get("name") if isinstance(room, dict) else None,
                building_name=_slot_building_name(base),
                kind="group" if base.get("block_source") == "group" else "lesson",
                cancelled=all(_slot_cancelled(row) for row in rows),
            )
        )
    return blocks


def _role_blocks_by_teacher(
    role_weeks: list[tuple[date, dict[int, schemas.TeacherRoleWeekRead]]],
    teacher_names: dict[int, str],
    date_from: date,
    date_to: date,
) -> dict[int, list[TimetableBlock]]:
    blocks: dict[int, list[TimetableBlock]] = defaultdict(list)
    for monday, week_map in role_weeks:
        for teacher_id, week_read in week_map.items():
            for entry in week_read.entries:
                start = entry.start_time
                end = entry.end_time
                if not start or not end:
                    continue
                if entry.kind == "meeting":
                    day = entry.date
                elif entry.day_of_week is not None:
                    day = monday + timedelta(days=entry.day_of_week)
                else:
                    day = None
                if day is None or day < date_from or day > date_to:
                    continue
                if entry.kind == "meeting":
                    label = entry.title or entry.role_type_name or "Reunião"
                elif entry.kind == "protected_role":
                    label = entry.role_type_name or "Cargo protegido"
                else:
                    label = entry.role_type_name or "Cargo"
                blocks[teacher_id].append(
                    TimetableBlock(
                        school_date=day,
                        start_time=time.fromisoformat(start),
                        end_time=time.fromisoformat(end),
                        subject_name=label,
                        teacher_name=teacher_names.get(teacher_id, ""),
                        kind=entry.kind,
                        label=label,
                    )
                )
    return blocks


def _block_sort_key(block: TimetableBlock) -> tuple:
    return (
        block.school_date,
        block.start_time,
        block.end_time,
        block.kind,
        block.subject_name,
        block.teacher_name,
        block.class_names,
        block.room_name or "",
        block.building_name or "",
    )


def _sorted_blocks(blocks: list[TimetableBlock]) -> tuple[TimetableBlock, ...]:
    return tuple(sorted(blocks, key=_block_sort_key))


def _grid_times(entities: list[TimetableEntity]) -> tuple[tuple[time, time], ...]:
    pairs = {(block.start_time, block.end_time) for entity in entities for block in entity.blocks}
    return tuple(sorted(pairs))


async def _next_revision_number(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version_id: int | None,
    input_revision: int,
) -> int:
    row = (
        await db.execute(
            select(
                models.ScheduleExport.version_id,
                models.ScheduleExport.input_revision,
                models.ScheduleExport.revision_number,
                func.max(models.ScheduleExport.revision_number).over().label("max_revision"),
            )
            .where(
                models.ScheduleExport.organization_id == organization_id,
                models.ScheduleExport.school_year_id == school_year_id,
            )
            .order_by(models.ScheduleExport.id.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return 1
    if row.version_id == version_id and row.input_revision == input_revision:
        return int(row.revision_number)
    return int(row.max_revision or 0) + 1


async def _require_class(db: AsyncSession, organization_id: int, class_id: int) -> None:
    found = await db.scalar(
        select(models.Class.id).where(
            models.Class.organization_id == organization_id,
            models.Class.id == class_id,
            models.Class.is_archived.is_(False),
        )
    )
    if found is None:
        raise _not_found_error("Turma não encontrada.")


async def _require_teacher(db: AsyncSession, organization_id: int, teacher_id: int) -> None:
    found = await db.scalar(
        select(models.Teacher.id).where(
            models.Teacher.organization_id == organization_id,
            models.Teacher.id == teacher_id,
        )
    )
    if found is None:
        raise _not_found_error("Professor não encontrado.")


async def _load_teacher_names(db: AsyncSession, organization_id: int) -> dict[int, str]:
    rows = (
        await db.execute(
            select(models.Teacher.id, models.Teacher.name)
            .where(models.Teacher.organization_id == organization_id)
            .order_by(models.Teacher.id)
        )
    ).all()
    return {int(row.id): str(row.name) for row in rows}


async def _load_calendar(
    db: AsyncSession,
    organization_id: int,
    start_year: int,
    date_from: date,
    date_to: date,
) -> tuple[tuple[HolidayEntry, ...], dict[int, frozenset[date]]]:
    holiday_rows = (
        await db.scalars(
            select(models.SchoolCalendarEvent)
            .where(
                models.SchoolCalendarEvent.organization_id == organization_id,
                models.SchoolCalendarEvent.event_type.in_(
                    [
                        models.CalendarEventType.national_holiday,
                        models.CalendarEventType.school_break,
                    ]
                ),
                models.SchoolCalendarEvent.start_date <= date_to,
                models.SchoolCalendarEvent.end_date >= date_from,
                models.SchoolCalendarEvent.applies_to_school_year(start_year),
            )
            .order_by(
                models.SchoolCalendarEvent.start_date,
                models.SchoolCalendarEvent.end_date,
                models.SchoolCalendarEvent.id,
            )
        )
    ).all()
    holidays = tuple(
        HolidayEntry(name=event.name, start_date=event.start_date, end_date=event.end_date)
        for event in holiday_rows
    )

    flow_events = list(
        (
            await db.scalars(
                select(models.SchoolCalendarEvent)
                .where(
                    models.SchoolCalendarEvent.organization_id == organization_id,
                    models.SchoolCalendarEvent.event_type
                    == models.CalendarEventType.internship_flow,
                    models.SchoolCalendarEvent.start_date <= date_to,
                    models.SchoolCalendarEvent.end_date >= date_from,
                    models.SchoolCalendarEvent.applies_to_school_year(start_year),
                )
                .order_by(
                    models.SchoolCalendarEvent.start_date,
                    models.SchoolCalendarEvent.id,
                )
            )
        ).all()
    )
    flow_ids = [event.id for event in flow_events]
    links = (
        await db.execute(
            select(
                models.SchoolCalendarEventClass.calendar_event_id,
                models.SchoolCalendarEventClass.class_id,
            ).where(
                models.SchoolCalendarEventClass.organization_id == organization_id,
                models.SchoolCalendarEventClass.calendar_event_id.in_(flow_ids),
            )
        )
    ).all()
    links_by_event: dict[int, list[int]] = defaultdict(list)
    for event_id, class_id in links:
        links_by_event[int(event_id)].append(int(class_id))
    internship: dict[int, set[date]] = defaultdict(set)
    for event in flow_events:
        days = _date_span(event.start_date, event.end_date, date_from, date_to)
        for class_id in links_by_event.get(event.id, []):
            internship[class_id].update(days)
    return holidays, {class_id: frozenset(days) for class_id, days in internship.items()}


async def _load_class_rows(
    db: AsyncSession,
    organization_id: int,
    class_id: int | None,
):
    query = (
        select(
            models.Class.id,
            models.Class.name,
            models.Class.director_teacher_id.label("class_director_id"),
            models.Course.director_teacher_id.label("course_director_id"),
        )
        .join(
            models.Course,
            and_(
                models.Course.organization_id == models.Class.organization_id,
                models.Course.id == models.Class.course_id,
            ),
        )
        .where(
            models.Class.organization_id == organization_id,
            models.Class.is_archived.is_(False),
        )
        .order_by(models.Class.name, models.Class.id)
    )
    if class_id is not None:
        query = query.where(models.Class.id == class_id)
    return (await db.execute(query)).all()


async def _load_class_subjects(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    class_ids: list[int],
) -> dict[int, list[SubjectTeacherEntry]]:
    rows = (
        await db.execute(
            select(
                CurricularAssignment.class_id,
                models.Subject.name.label("subject_name"),
                models.Teacher.name.label("teacher_name"),
            )
            .join(
                models.Subject,
                and_(
                    models.Subject.organization_id == CurricularAssignment.organization_id,
                    models.Subject.id == CurricularAssignment.subject_id,
                ),
            )
            .join(
                models.Teacher,
                and_(
                    models.Teacher.organization_id == CurricularAssignment.organization_id,
                    models.Teacher.id == CurricularAssignment.teacher_id,
                ),
            )
            .where(
                CurricularAssignment.organization_id == organization_id,
                CurricularAssignment.school_year_id == school_year_id,
                CurricularAssignment.class_id.in_(class_ids),
            )
            .order_by(
                CurricularAssignment.class_id,
                models.Subject.name,
                models.Teacher.name,
                CurricularAssignment.id,
            )
        )
    ).all()
    subjects: dict[int, list[SubjectTeacherEntry]] = defaultdict(list)
    seen: dict[int, set[tuple[str, str]]] = defaultdict(set)
    for row in rows:
        key = (str(row.subject_name), str(row.teacher_name))
        if key in seen[int(row.class_id)]:
            continue
        seen[int(row.class_id)].add(key)
        subjects[int(row.class_id)].append(
            SubjectTeacherEntry(subject_name=key[0], teacher_name=key[1])
        )
    return subjects


def _build_class_entities(
    class_rows,
    teacher_names: dict[int, str],
    subjects: dict[int, list[SubjectTeacherEntry]],
    class_blocks: dict[int, list[TimetableBlock]],
    internship: dict[int, frozenset[date]],
) -> list[TimetableEntity]:
    entities: list[TimetableEntity] = []
    for row in class_rows:
        class_id = int(row.id)
        class_director_id = row.class_director_id
        course_director_id = row.course_director_id
        entities.append(
            TimetableEntity(
                entity_id=class_id,
                kind="class",
                name=str(row.name),
                blocks=_sorted_blocks(class_blocks.get(class_id, [])),
                subjects=tuple(subjects.get(class_id, [])),
                class_director_name=(
                    teacher_names.get(int(class_director_id))
                    if class_director_id is not None
                    else None
                ),
                course_director_name=(
                    teacher_names.get(int(course_director_id))
                    if course_director_id is not None
                    else None
                ),
                internship_dates=internship.get(class_id, frozenset()),
            )
        )
    return entities


def _build_teacher_entities(
    teacher_ids: set[int],
    teacher_names: dict[int, str],
    lesson_blocks: dict[int, list[TimetableBlock]],
    role_blocks: dict[int, list[TimetableBlock]],
) -> list[TimetableEntity]:
    entities = [
        TimetableEntity(
            entity_id=teacher_id,
            kind="teacher",
            name=teacher_names.get(teacher_id) or f"Professor {teacher_id}",
            blocks=_sorted_blocks(
                [*lesson_blocks.get(teacher_id, []), *role_blocks.get(teacher_id, [])]
            ),
        )
        for teacher_id in sorted(
            teacher_ids,
            key=lambda value: (teacher_names.get(value) or "", value),
        )
    ]
    return entities


def _export_file_name(
    mode: str,
    date_from: date,
    date_to: date,
    class_id: int | None,
    teacher_id: int | None,
) -> str:
    prefix = {
        "classes": "turmas",
        "teachers": "professores",
        "zip": "horarios",
    }[mode]
    if mode == "classes" and class_id is not None:
        prefix = f"turma-{class_id}"
    if mode == "teachers" and teacher_id is not None:
        prefix = f"professor-{teacher_id}"
    extension = "zip" if mode == "zip" else "pdf"
    return f"{prefix}-{date_from.isoformat()}-{date_to.isoformat()}.{extension}"


def _pdf_request(
    *,
    school_name: str,
    date_from: date,
    date_to: date,
    revision: int,
    issued_date: date,
    show_building: bool,
    holidays: tuple[HolidayEntry, ...],
    entities: list[TimetableEntity],
    grid_times: tuple[tuple[time, time], ...],
    published_until: date | None,
) -> TimetablePdfRequest:
    return TimetablePdfRequest(
        school_name=school_name,
        date_from=date_from,
        date_to=date_to,
        revision=revision,
        issued_date=issued_date,
        show_building=show_building,
        holidays=holidays,
        entities=tuple(entities),
        grid_times=grid_times,
        published_until=published_until,
    )


def _acquire_export_lock() -> bool:
    return EXPORT_LOCK.acquire(timeout=EXPORT_LOCK_TIMEOUT_SECONDS)


async def export_pdf(
    db: AsyncSession,
    organization_id: int,
    *,
    membership_id: int,
    payload: schemas.ExportPdfRequest,
) -> ExportFile:
    _validate_dates(payload.date_from, payload.date_to)
    # Release the auth read transaction before waiting up to 20s on EXPORT_LOCK
    # so queued exports never sit idle-in-transaction holding a DB lock.
    await flush_and_commit_for_export(db)

    acquired = await asyncio.to_thread(_acquire_export_lock)
    if not acquired:
        raise _busy_error()
    try:
        await resume_tenant_context(db, organization_id)
        if payload.class_id is not None:
            await _require_class(db, organization_id, payload.class_id)
        if payload.teacher_id is not None:
            await _require_teacher(db, organization_id, payload.teacher_id)
        result = await _build_and_record_export(
            db,
            organization_id,
            membership_id=membership_id,
            payload=payload,
        )
        await flush_and_commit_for_export(db)
        return result
    finally:
        EXPORT_LOCK.release()


async def _build_and_record_export(
    db: AsyncSession,
    organization_id: int,
    *,
    membership_id: int,
    payload: schemas.ExportPdfRequest,
) -> ExportFile:
    date_from = payload.date_from
    date_to = payload.date_to
    mode = payload.mode
    year, version = await operations.active_year_and_version(db, organization_id)
    if year is None:
        raise _no_lessons_error()

    settings = await db.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == organization_id
        )
    )
    visible = await publication.visible_until(db, organization_id)
    school_name = await db.scalar(
        select(models.Organization.name).where(models.Organization.id == organization_id)
    )
    issued_date = await grid_version_service.school_today(db, organization_id)
    state_input = await db.scalar(
        select(models.SchedulerSchoolYearState.input_revision)
        .where(
            models.SchedulerSchoolYearState.organization_id == organization_id,
            models.SchedulerSchoolYearState.school_year_id == year.id,
        )
        .with_for_update()
    )
    input_revision = int(state_input or 0)
    version_id = version.id if version is not None else None
    revision_number = await _next_revision_number(
        db, organization_id, year.id, version_id, input_revision
    )
    unpublished_warning = bool(
        visible.enabled and (visible.published_until is None or date_to > visible.published_until)
    )
    pdf_published_until = None
    if visible.enabled:
        pdf_published_until = (
            visible.published_until
            if visible.published_until is not None
            else date_from - timedelta(days=1)
        )

    mondays = _mondays(date_from, date_to)
    fetch_start = mondays[0] if mode in ("teachers", "zip") and mondays else date_from
    fetch_end = (
        mondays[-1] + timedelta(days=6) if mode in ("teachers", "zip") and mondays else date_to
    )
    fetched_slots = (
        await operations.week_schedule(
            db,
            organization_id,
            week_start=fetch_start,
            date_to=fetch_end,
            class_id=None,
            teacher_id=None,
        )
        or []
    )
    slots: list[dict] = []
    slots_by_monday: dict[date, list[dict]] = defaultdict(list)
    for slot in fetched_slots:
        day = _slot_date(slot)
        if day is None:
            continue
        if mode in ("teachers", "zip"):
            slots_by_monday[day - timedelta(days=day.weekday())].append(slot)
        if date_from <= day <= date_to:
            slots.append(slot)
    role_weeks: list[tuple[date, dict[int, schemas.TeacherRoleWeekRead]]] = []
    if mode in ("teachers", "zip"):
        for monday in mondays:
            week_roles = await role_service.teachers_role_week(
                db,
                organization_id,
                monday,
                teacher_ids=None,
                week_slots=slots_by_monday.get(monday, []),
            )
            role_weeks.append((monday, week_roles))

    teacher_names = await _load_teacher_names(db, organization_id)
    class_blocks = _class_blocks_by_class(slots)
    teacher_lesson_blocks = _teacher_blocks_by_teacher(slots)
    teacher_role_blocks = _role_blocks_by_teacher(role_weeks, teacher_names, date_from, date_to)
    has_activity = bool(slots) or any(teacher_role_blocks.values())
    if not has_activity:
        raise _no_lessons_error()

    start_year = (
        settings.school_start_date.year
        if settings is not None and settings.school_start_date is not None
        else year.start_date.year
    )
    holidays, internship = await _load_calendar(db, organization_id, start_year, date_from, date_to)
    building_count = (
        await db.scalar(
            select(func.count())
            .select_from(models.SchoolBuilding)
            .where(models.SchoolBuilding.organization_id == organization_id)
        )
        or 0
    )
    show_building = bool(building_count > 1)

    class_entities: list[TimetableEntity] = []
    if mode in ("classes", "zip"):
        class_rows = await _load_class_rows(db, organization_id, payload.class_id)
        if mode == "classes" and not class_rows:
            raise _no_lessons_error()
        class_ids = [int(row.id) for row in class_rows]
        subjects = (
            await _load_class_subjects(db, organization_id, year.id, class_ids) if class_ids else {}
        )
        class_entities = _build_class_entities(
            class_rows, teacher_names, subjects, class_blocks, internship
        )

    teacher_entities: list[TimetableEntity] = []
    if mode in ("teachers", "zip"):
        active_teacher_ids = set(teacher_lesson_blocks) | set(teacher_role_blocks)
        if payload.teacher_id is not None:
            active_teacher_ids &= {payload.teacher_id}
        teacher_entities = _build_teacher_entities(
            active_teacher_ids, teacher_names, teacher_lesson_blocks, teacher_role_blocks
        )
        if mode == "teachers" and not teacher_entities:
            raise _no_lessons_error()

    if mode == "zip" and not class_entities and not teacher_entities:
        raise _no_lessons_error()

    if mode == "classes":
        target_entities = class_entities
        media_type = "application/pdf"
    elif mode == "teachers":
        target_entities = teacher_entities
        media_type = "application/pdf"
    else:
        target_entities = [*class_entities, *teacher_entities]
        media_type = "application/zip"

    if not target_entities:
        raise _no_lessons_error()

    grid_times = _grid_times(target_entities)
    if mode == "zip":
        jobs = [
            (
                entity.name,
                _pdf_request(
                    school_name=school_name,
                    date_from=date_from,
                    date_to=date_to,
                    revision=revision_number,
                    issued_date=issued_date,
                    show_building=show_building,
                    holidays=holidays,
                    entities=[entity],
                    grid_times=grid_times,
                    published_until=pdf_published_until,
                ),
            )
            for entity in target_entities
        ]
        content = await asyncio.to_thread(_render_zip_bundle, jobs)
    else:
        request = _pdf_request(
            school_name=school_name,
            date_from=date_from,
            date_to=date_to,
            revision=revision_number,
            issued_date=issued_date,
            show_building=show_building,
            holidays=holidays,
            entities=target_entities,
            grid_times=grid_times,
            published_until=pdf_published_until,
        )
        content = await asyncio.to_thread(_render_pdf, request)

    sha256 = hashlib.sha256(content).hexdigest()
    file_name = _export_file_name(mode, date_from, date_to, payload.class_id, payload.teacher_id)
    db.add(
        models.ScheduleExport(
            organization_id=organization_id,
            school_year_id=year.id,
            export_kind=EXPORT_KINDS[mode],
            date_from=date_from,
            date_to=date_to,
            version_id=version_id,
            input_revision=input_revision,
            revision_number=revision_number,
            sha256=sha256,
            file_size_bytes=len(content),
            file_name=file_name,
            payload=None,
            created_by_membership_id=membership_id,
            created_at=datetime.now(UTC),
        )
    )
    await db.flush()
    return ExportFile(
        content=content,
        media_type=media_type,
        file_name=file_name,
        revision_number=revision_number,
        sha256=sha256,
        unpublished_warning=unpublished_warning,
    )


def _default_date_range(
    visible: publication.VisibleUntil,
    year: models.SchedulerSchoolYear | None,
    today: date,
) -> tuple[date, date]:
    if visible.enabled and visible.published_until is not None:
        end = visible.published_until
        start = publication.monday_of(end - timedelta(days=21))
        if year is not None and start < year.start_date:
            start = year.start_date
        return start, end
    this_monday = publication.monday_of(today)
    if year is not None and this_monday < year.start_date:
        start = year.start_date + timedelta(days=(7 - year.start_date.weekday()) % 7)
    else:
        start = this_monday
    return start, start + timedelta(days=DEFAULT_RANGE_DAYS)


async def _load_history(
    db: AsyncSession, organization_id: int, limit: int
) -> list[schemas.ExportHistoryRead]:
    rows = (
        await db.execute(
            select(
                models.ScheduleExport,
                models.OrganizationMembership.organization_display_name,
            )
            .outerjoin(
                models.OrganizationMembership,
                and_(
                    models.OrganizationMembership.id
                    == models.ScheduleExport.created_by_membership_id,
                    models.OrganizationMembership.organization_id
                    == models.ScheduleExport.organization_id,
                ),
            )
            .where(models.ScheduleExport.organization_id == organization_id)
            .order_by(models.ScheduleExport.id.desc())
            .limit(limit)
        )
    ).all()
    return [
        schemas.ExportHistoryRead(
            exported_by_name=exported_by_name,
            export_kind=export_row.export_kind,
            date_from=export_row.date_from,
            date_to=export_row.date_to,
            revision_number=export_row.revision_number,
            sha256=export_row.sha256,
            file_size_bytes=export_row.file_size_bytes,
            file_name=export_row.file_name,
            created_at=export_row.created_at,
        )
        for export_row, exported_by_name in rows
    ]


async def export_history(
    db: AsyncSession, organization_id: int, *, limit: int = 50
) -> list[schemas.ExportHistoryRead]:
    return await _load_history(db, organization_id, limit)


async def export_context(
    db: AsyncSession,
    organization_id: int,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
) -> schemas.ExportContextRead:
    visible = await publication.visible_until(db, organization_id)
    year, version = await operations.active_year_and_version(db, organization_id)
    today = await grid_version_service.school_today(db, organization_id)
    default_from, default_to = _default_date_range(visible, year, today)
    effective_from = date_from if date_from is not None else default_from
    effective_to = date_to if date_to is not None else default_to
    if effective_to < effective_from:
        raise _range_error(INVALID_RANGE_DETAIL)

    building_count = (
        await db.scalar(
            select(func.count())
            .select_from(models.SchoolBuilding)
            .where(models.SchoolBuilding.organization_id == organization_id)
        )
        or 0
    )
    active_class_count = (
        await db.scalar(
            select(func.count())
            .select_from(models.Class)
            .where(
                models.Class.organization_id == organization_id,
                models.Class.is_archived.is_(False),
            )
        )
        or 0
    )
    active_teacher_count = (
        await db.scalar(
            select(func.count())
            .select_from(models.Teacher)
            .join(
                models.OrganizationMembership,
                models.OrganizationMembership.id == models.Teacher.organization_membership_id,
            )
            .where(
                models.Teacher.organization_id == organization_id,
                models.OrganizationMembership.lifecycle_status
                == models.MembershipLifecycleStatus.active,
            )
        )
        or 0
    )
    revision_number = 1
    if year is not None:
        state_input = await db.scalar(
            select(models.SchedulerSchoolYearState.input_revision).where(
                models.SchedulerSchoolYearState.organization_id == organization_id,
                models.SchedulerSchoolYearState.school_year_id == year.id,
            )
        )
        revision_number = await _next_revision_number(
            db,
            organization_id,
            year.id,
            version.id if version is not None else None,
            int(state_input or 0),
        )
    history = await _load_history(db, organization_id, CONTEXT_HISTORY_LIMIT)
    unpublished_warning = bool(
        visible.enabled
        and (visible.published_until is None or effective_to > visible.published_until)
    )
    return schemas.ExportContextRead(
        date_from=effective_from,
        date_to=effective_to,
        published_until=visible.published_until,
        publish_by_periods_enabled=visible.enabled,
        unpublished_warning=unpublished_warning,
        show_building=bool(building_count > 1),
        revision_number=revision_number,
        active_class_count=int(active_class_count),
        active_teacher_count=int(active_teacher_count),
        history=history,
    )
