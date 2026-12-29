"""eSchooling preparation: school option, verification and marking weeks as passed.

Reads the same published weekly schedule as the grid and PDFs
(``operations.week_schedule``), delegates row building, missing-code grouping and
the exact snapshot comparison to the pure module ``app.exports.eschooling``, and
records each pass in ``schedule_export`` with ``export_kind='ESCHOOLING'``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.exceptions import AppError
from app.exports import eschooling
from app.scheduler.infrastructure import operations, publication
from app.services import export_service, grid_version_service

ESCHOOLING_EXPORT_KIND = "ESCHOOLING"
DISABLED_DETAIL = "Ligue primeiro a opção de passar horários para o eSchooling."
MISSING_CODES_DETAIL = "Há códigos em falta. Preencha-os antes de marcar como passado."


def _disabled_error() -> AppError:
    return AppError(kind="conflict", code="eschooling_disabled", detail=DISABLED_DETAIL)


def _missing_codes_error() -> AppError:
    return AppError(kind="validation", code="eschooling_missing_codes", detail=MISSING_CODES_DETAIL)


async def _load_settings(
    db: AsyncSession, organization_id: int, *, for_update: bool = False
) -> models.OrganizationSettings | None:
    query = select(models.OrganizationSettings).where(
        models.OrganizationSettings.organization_id == organization_id
    )
    if for_update:
        query = query.with_for_update()
    return await db.scalar(query)


async def get_settings(db: AsyncSession, organization_id: int) -> schemas.EschoolingSettingsRead:
    settings = await _load_settings(db, organization_id)
    return schemas.EschoolingSettingsRead(
        enabled=bool(settings.eschooling_export_enabled) if settings is not None else False
    )


async def set_settings(
    db: AsyncSession, organization_id: int, enabled: bool
) -> schemas.EschoolingSettingsRead:
    settings = await _load_settings(db, organization_id, for_update=True)
    if settings is None:
        settings = models.OrganizationSettings(
            organization_id=organization_id, eschooling_export_enabled=enabled
        )
        db.add(settings)
    else:
        settings.eschooling_export_enabled = enabled
    await db.flush()
    return schemas.EschoolingSettingsRead(enabled=bool(settings.eschooling_export_enabled))


async def _load_directory(db: AsyncSession, organization_id: int) -> eschooling.EschoolingDirectory:
    class_rows = (
        await db.execute(
            select(
                models.Class.id,
                models.Class.name,
                models.Class.grade_level,
                models.Class.external_code,
                models.Class.course_id,
            ).where(models.Class.organization_id == organization_id)
        )
    ).all()
    room_rows = (
        await db.execute(
            select(models.Room.id, models.Room.name, models.Room.external_code).where(
                models.Room.organization_id == organization_id
            )
        )
    ).all()
    subject_rows = (
        await db.execute(
            select(models.Subject.id, models.Subject.name, models.Subject.external_code).where(
                models.Subject.organization_id == organization_id
            )
        )
    ).all()
    teacher_rows = (
        await db.execute(
            select(
                models.Teacher.id,
                models.Teacher.name,
                models.Teacher.process_number,
                models.Teacher.organization_membership_id,
            ).where(models.Teacher.organization_id == organization_id)
        )
    ).all()
    link_rows = (
        await db.execute(
            select(
                models.ClassSubjectLink.class_id,
                models.ClassSubjectLink.subject_id,
                models.ClassSubjectLink.external_code,
            ).where(models.ClassSubjectLink.organization_id == organization_id)
        )
    ).all()
    return eschooling.EschoolingDirectory(
        classes={
            int(row.id): {
                "name": str(row.name),
                "grade_level": row.grade_level,
                "external_code": row.external_code,
                "course_id": int(row.course_id) if row.course_id is not None else None,
            }
            for row in class_rows
        },
        rooms={
            int(row.id): {"name": str(row.name), "external_code": row.external_code}
            for row in room_rows
        },
        subjects={
            int(row.id): {"name": str(row.name), "external_code": row.external_code}
            for row in subject_rows
        },
        teachers={
            int(row.id): {
                "name": str(row.name),
                "process_number": row.process_number,
                "member_id": (
                    int(row.organization_membership_id)
                    if row.organization_membership_id is not None
                    else None
                ),
            }
            for row in teacher_rows
        },
        class_subjects={
            (int(row.class_id), int(row.subject_id)): row.external_code for row in link_rows
        },
    )


async def _resolve_dates(
    db: AsyncSession,
    organization_id: int,
    date_from: date | None,
    date_to: date | None,
) -> tuple[date, date]:
    if date_from is not None and date_to is not None:
        return date_from, date_to
    visible = await publication.visible_until(db, organization_id)
    year, _version = await operations.active_year_and_version(db, organization_id)
    today = await grid_version_service.school_today(db, organization_id)
    default_from, default_to = export_service._default_date_range(visible, year, today)
    return (
        date_from if date_from is not None else default_from,
        date_to if date_to is not None else default_to,
    )


async def _load_slots(
    db: AsyncSession, organization_id: int, date_from: date, date_to: date
) -> list[dict]:
    slots: list[dict] = []
    for monday in export_service._mondays(date_from, date_to):
        week_slots = await operations.week_schedule(
            db,
            organization_id,
            week_start=monday,
            class_id=None,
            teacher_id=None,
        )
        for slot in week_slots or []:
            raw_date = slot.get("date")
            if raw_date is None:
                continue
            day = raw_date if isinstance(raw_date, date) else date.fromisoformat(str(raw_date))
            if date_from <= day <= date_to:
                slots.append(slot)
    return slots


async def _load_last_passed(
    db: AsyncSession, organization_id: int
) -> schemas.EschoolingPassedRead | None:
    row = (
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
            .where(
                models.ScheduleExport.organization_id == organization_id,
                models.ScheduleExport.export_kind == ESCHOOLING_EXPORT_KIND,
            )
            .order_by(models.ScheduleExport.id.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    export_row, exported_by_name = row
    return schemas.EschoolingPassedRead(
        date_from=export_row.date_from,
        date_to=export_row.date_to,
        created_at=export_row.created_at,
        revision_number=export_row.revision_number,
        exported_by_name=exported_by_name,
    )


def _week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


async def _load_changes(
    db: AsyncSession,
    organization_id: int,
    date_from: date,
    date_to: date,
    directory: eschooling.EschoolingDirectory,
    current_rows: tuple[dict, ...],
) -> list[dict]:
    records = list(
        (
            await db.scalars(
                select(models.ScheduleExport)
                .where(
                    models.ScheduleExport.organization_id == organization_id,
                    models.ScheduleExport.export_kind == ESCHOOLING_EXPORT_KIND,
                    models.ScheduleExport.date_from <= date_to,
                    models.ScheduleExport.date_to >= date_from,
                )
                .order_by(models.ScheduleExport.id.desc())
            )
        ).all()
    )
    if not records:
        return []

    # Choose the latest covering pass per calendar day so partial or adjacent
    # passes within the same week never hide changes covered by an earlier pass.
    selected_by_day: dict[date, models.ScheduleExport] = {}
    day = date_from
    while day <= date_to:
        covering = next(
            (record for record in records if record.date_from <= day <= record.date_to),
            None,
        )
        if covering is not None:
            selected_by_day[day] = covering
        day += timedelta(days=1)

    selected_ids = {record.id for record in selected_by_day.values()}
    passed_rows: list[dict] = []
    for record in reversed(records):
        if record.id not in selected_ids:
            continue
        payload = record.payload if isinstance(record.payload, dict) else {}
        for raw_row in payload.get("rows") or []:
            try:
                row_date = date.fromisoformat(str(raw_row["school_date"]))
            except (KeyError, TypeError, ValueError):
                continue
            chosen = selected_by_day.get(row_date)
            if chosen is None or chosen.id != record.id:
                continue
            passed_rows.append(eschooling.present_row(raw_row, directory))

    compared_current: list[dict] = []
    for row in current_rows:
        row_date = date.fromisoformat(str(row["school_date"]))
        if row_date not in selected_by_day:
            continue
        compared_current.append(row)

    return eschooling.diff_eschooling_snapshots(passed_rows, compared_current)


async def verify(
    db: AsyncSession,
    organization_id: int,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
) -> schemas.EschoolingVerifyRead:
    effective_from, effective_to = await _resolve_dates(db, organization_id, date_from, date_to)
    export_service._validate_dates(effective_from, effective_to)
    settings = await get_settings(db, organization_id)
    if not settings.enabled:
        return schemas.EschoolingVerifyRead(
            enabled=False,
            date_from=effective_from,
            date_to=effective_to,
            file_available=False,
            file_notice=eschooling.FILE_NOTICE,
            ready_count=0,
            total_rows=0,
            missing_code_lessons=0,
            missing_codes=[],
            manual_items=[],
            rows=[],
            can_mark_passed=False,
            last_passed=None,
            changes=[],
            change_hours=0,
        )

    directory = await _load_directory(db, organization_id)
    slots = await _load_slots(db, organization_id, effective_from, effective_to)
    build = eschooling.build_eschooling(slots, directory)
    last_passed = await _load_last_passed(db, organization_id)
    changes = await _load_changes(
        db,
        organization_id,
        effective_from,
        effective_to,
        directory,
        build.all_rows,
    )
    return schemas.EschoolingVerifyRead(
        enabled=True,
        date_from=effective_from,
        date_to=effective_to,
        file_available=False,
        file_notice=eschooling.FILE_NOTICE,
        ready_count=len(build.ready_rows),
        total_rows=len(build.all_rows),
        missing_code_lessons=build.missing_code_lessons,
        missing_codes=[schemas.EschoolingMissingCodeRead(**item) for item in build.missing_codes],
        manual_items=[schemas.EschoolingManualItemRead(**item) for item in build.manual_items],
        rows=[schemas.EschoolingRowRead(**row) for row in build.ready_rows],
        can_mark_passed=bool(build.missing_code_lessons == 0 and len(build.all_rows) > 0),
        last_passed=last_passed,
        changes=[schemas.EschoolingChangeRead(**change) for change in changes],
        change_hours=len(changes),
    )


async def mark_passed(
    db: AsyncSession,
    organization_id: int,
    *,
    membership_id: int,
    payload: schemas.EschoolingMarkPassedRequest,
) -> schemas.EschoolingMarkPassedRead:
    settings = await get_settings(db, organization_id)
    if not settings.enabled:
        raise _disabled_error()
    export_service._validate_dates(payload.date_from, payload.date_to)
    year, version = await operations.active_year_and_version(db, organization_id)
    if year is None:
        raise export_service._no_lessons_error()
    state_input = await db.scalar(
        select(models.SchedulerSchoolYearState.input_revision)
        .where(
            models.SchedulerSchoolYearState.organization_id == organization_id,
            models.SchedulerSchoolYearState.school_year_id == year.id,
        )
        .with_for_update()
    )
    input_revision = int(state_input or 0)

    directory = await _load_directory(db, organization_id)
    slots = await _load_slots(db, organization_id, payload.date_from, payload.date_to)
    build = eschooling.build_eschooling(slots, directory)
    if build.missing_code_lessons > 0:
        raise _missing_codes_error()
    if not build.all_rows:
        raise export_service._no_lessons_error()

    snapshot = eschooling.snapshot_payload(build.ready_rows)
    content = eschooling.snapshot_bytes(snapshot)
    sha256 = eschooling.snapshot_sha256(snapshot)
    version_id = version.id if version is not None else None
    revision_number = await export_service._next_revision_number(
        db, organization_id, year.id, version_id, input_revision
    )
    created_at = datetime.now(UTC)
    file_name = f"eschooling-{payload.date_from.isoformat()}-{payload.date_to.isoformat()}.json"
    db.add(
        models.ScheduleExport(
            organization_id=organization_id,
            school_year_id=year.id,
            export_kind=ESCHOOLING_EXPORT_KIND,
            date_from=payload.date_from,
            date_to=payload.date_to,
            version_id=version_id,
            input_revision=input_revision,
            revision_number=revision_number,
            sha256=sha256,
            file_size_bytes=len(content),
            file_name=file_name,
            payload=snapshot,
            created_by_membership_id=membership_id,
            created_at=created_at,
        )
    )
    await db.flush()
    return schemas.EschoolingMarkPassedRead(
        date_from=payload.date_from,
        date_to=payload.date_to,
        revision_number=revision_number,
        sha256=sha256,
        file_name=file_name,
        created_at=created_at,
    )
