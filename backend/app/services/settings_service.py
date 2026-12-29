"""Serviço para OrganizationSettings, OrganizationGridSettings e SchoolCalendarEvent.

Responsável por:
  - CRUD de configurações da escola (OrganizationSettings)
  - CRUD de configurações de grelha (OrganizationGridSettings)
  - CRUD de eventos do calendário escolar (SchoolCalendarEvent)
  - Importação automática de feriados via package `holidays`
"""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from datetime import date

import holidays as pt_holidays_lib
import structlog
from sqlalchemy import and_, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.exceptions import AppError
from app.core.logging import safe_exception_frames
from app.scheduler.domain.priorities import SCHOOL_DEFAULT_LEVELS, school_levels
from app.scheduler.infrastructure import jobs as scheduler_jobs
from app.scheduler.infrastructure import operations
from app.scheduler.infrastructure.planned_credit import (
    count_unsettled_past_lessons,
    has_active_generation,
    settle_past_lessons,
)
from app.scheduler.infrastructure.progress import configure_school_year
from app.services import (
    building_service,
    internship_flow_service,
    lesson_approval_service,
    timeslot_service,
)
from app.services.scheduler_state_service import (
    SchedulerStateService,
    record_scheduler_change,
)

SETTINGS_NOT_FOUND = "Configurações da escola não encontradas"
# 16 random bytes: a 22-character URL-safe token with 128 bits.
PUBLIC_TIMETABLE_TOKEN_BYTES = 16
logger = structlog.get_logger(__name__)


LESSON_SWITCH_FIELDS = frozenset(
    {"lesson_logs_enabled", "lesson_approval_enabled", "confirm_lesson_credit"}
)
APPROVALS_PENDING_DETAIL = "Há aulas à espera de aprovação."
APPROVAL_NEEDS_LOGS_DETAIL = "A aprovação de aulas exige os sumários ligados."
LESSON_CREDIT_CONFIRMATION_DETAIL = (
    "Existem aulas passadas sem registo que vão contar automaticamente ao desligar os sumários."
)


class HolidaySyncError(RuntimeError):
    code = "HOLIDAY_SYNC_FAILED"

    def __init__(self, message: str = "Não foi possível sincronizar os feriados nacionais."):
        super().__init__(message)


def _calendar_settings_snapshot(settings: models.OrganizationSettings) -> dict:
    return {
        "start_date": settings.school_start_date,
        "hard_end_date": settings.school_hard_end_date,
    }


def _repair_policy_snapshot(settings: models.OrganizationSettings) -> dict:
    return {"stability_window_days": settings.repair_stability_window_days}


def _grid_settings_snapshot(settings: models.OrganizationGridSettings) -> dict:
    return {
        "lunch_window_start": settings.lunch_window_start,
        "lunch_window_end": settings.lunch_window_end,
        "lunch_min_duration_minutes": settings.lunch_min_duration_minutes,
    }


def _travel_settings_snapshot(settings: models.OrganizationGridSettings) -> dict:
    return {"travel_minutes": settings.travel_minutes}


def _calendar_event_snapshot(event: models.SchoolCalendarEvent) -> dict:
    return {
        "name": event.name,
        "start_date": event.start_date,
        "end_date": event.end_date,
        "event_type": event.event_type,
        "source": event.source,
        "school_year_start_year": event.school_year_start_year,
        "class_ids": event.class_ids,
    }


def _sorted_calendar_snapshots(events) -> list[dict]:
    return sorted(
        (_calendar_event_snapshot(event) for event in events),
        key=lambda item: (item["start_date"], item["end_date"], item["name"]),
    )


async def _sync_school_year_and_record_settings_changes(
    db: AsyncSession,
    organization_id: int,
    settings: models.OrganizationSettings,
    *,
    before_calendar: dict | None,
    before_policy: dict | None,
    changed_by_membership_id: int | None,
    preferred_end_date: date | None,
) -> models.SchedulerSchoolYear | None:
    state_service = SchedulerStateService(db)
    school_year = None
    if settings.school_start_date is not None and settings.school_hard_end_date is not None:
        school_year, _ = await state_service.get_or_create_active_state(
            organization_id,
            start_date=settings.school_start_date,
            hard_end_date=settings.school_hard_end_date,
        )
        school_year.start_date = settings.school_start_date
        school_year.hard_end_date = settings.school_hard_end_date
        state = await state_service.get_state(organization_id, school_year.id, for_update=True)
        if (
            state is not None
            and state.published_until is not None
            and state.published_until > settings.school_hard_end_date
        ):
            state.published_until = settings.school_hard_end_date

    with db.no_autoflush:  # NOSONAR - AsyncSession.no_autoflush is a context manager property
        await _apply_preferred_end_date(db, organization_id, school_year, preferred_end_date)

    operation = (
        models.SchedulerStateChangeOperation.CREATE
        if before_calendar is None
        else models.SchedulerStateChangeOperation.UPDATE
    )
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="SCHOOL_YEAR_CALENDAR",
        entity_id=settings.id,
        operation=operation,
        before=before_calendar,
        after=_calendar_settings_snapshot(settings),
        changed_by_membership_id=changed_by_membership_id,
    )
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="REPAIR_POLICY",
        entity_id=settings.id,
        operation=operation,
        before=before_policy,
        after=_repair_policy_snapshot(settings),
        changed_by_membership_id=changed_by_membership_id,
        repair_policy_change=True,
    )
    return school_year


async def _apply_preferred_end_date(
    db: AsyncSession,
    organization_id: int,
    school_year: models.SchedulerSchoolYear | None,
    preferred_end_date: date | None,
) -> None:
    if preferred_end_date is None:
        return
    if school_year is None:
        raise ValueError(
            "A data preferencial de conclusão exige o início e o limite do ano letivo."
        )
    await configure_school_year(
        db,
        organization_id,
        school_year.id,
        preferred_end_date=preferred_end_date,
    )


async def get_preferred_end_date(db: AsyncSession, organization_id: int) -> date | None:
    return await db.scalar(
        select(models.SchedulerSchoolYear.preferred_end_date).where(
            models.SchedulerSchoolYear.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
    )


async def get_settings_with_preferred_end_date(
    db: AsyncSession, organization_id: int
) -> tuple[models.OrganizationSettings | None, date | None]:
    """School settings and the active year's preferred end date in one tenant read."""
    row = (
        await db.execute(
            select(
                models.OrganizationSettings,
                models.SchedulerSchoolYear.preferred_end_date,
            )
            .outerjoin(
                models.SchedulerSchoolYear,
                and_(
                    models.SchedulerSchoolYear.organization_id
                    == models.OrganizationSettings.organization_id,
                    models.SchedulerSchoolYear.is_active.is_(True),
                ),
            )
            .where(models.OrganizationSettings.organization_id == organization_id)
        )
    ).first()
    if row is None:
        return None, None
    return row[0], row[1]


# ==========================================
#  ORGANIZATION SETTINGS
# ==========================================


async def get_settings(
    db: AsyncSession, organization_id: int, for_update: bool = False
) -> models.OrganizationSettings | None:
    """Retorna a configuração única da escola."""
    query = select(models.OrganizationSettings).where(
        models.OrganizationSettings.organization_id == organization_id
    )
    if for_update:
        query = query.with_for_update()
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def get_schedule_priorities(
    db: AsyncSession, organization_id: int
) -> schemas.SchedulePrioritiesRead | None:
    settings = await get_settings(db, organization_id)
    if settings is None:
        return None
    levels = school_levels(settings.schedule_priorities)
    return schemas.SchedulePrioritiesRead(levels=levels, defaults=dict(SCHOOL_DEFAULT_LEVELS))


async def write_recommended_schedule_priorities(
    db: AsyncSession,
    organization_id: int,
    changed_by_membership_id: int | None = None,
) -> dict[str, int] | None:
    """New schools are born with the recommended levels written explicitly."""
    settings = await get_settings(db, organization_id, for_update=True)
    if settings is None:
        return None
    levels = dict(SCHOOL_DEFAULT_LEVELS)
    before = school_levels(settings.schedule_priorities)
    if before == levels:
        return levels
    settings.schedule_priorities = levels
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="SCHEDULE_PRIORITIES",
        entity_id=settings.id,
        operation=models.SchedulerStateChangeOperation.UPDATE,
        before=before,
        after=levels,
        changed_by_membership_id=changed_by_membership_id,
    )
    return levels


async def update_schedule_priorities(
    db: AsyncSession,
    organization_id: int,
    data: schemas.SchedulePrioritiesUpdate,
    changed_by_membership_id: int | None = None,
) -> schemas.SchedulePrioritiesRead | None:
    settings = await get_settings(db, organization_id, for_update=True)
    if settings is None:
        return None

    before = school_levels(settings.schedule_priorities)
    after = data.levels
    settings.schedule_priorities = after
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="SCHEDULE_PRIORITIES",
        entity_id=settings.id,
        operation=models.SchedulerStateChangeOperation.UPDATE,
        before=before,
        after=after,
        changed_by_membership_id=changed_by_membership_id,
    )
    return schemas.SchedulePrioritiesRead(levels=after, defaults=dict(SCHOOL_DEFAULT_LEVELS))


PUBLIC_TIMETABLE_COLUMNS = ("public_timetable_enabled", "public_timetable_token")
FREE_ROOMS_COLUMNS = ("free_rooms_enabled", "free_rooms_token")


def _link_settings_read(
    settings: models.OrganizationSettings, enabled_column: str, token_column: str
) -> schemas.PublicTimetableSettingsRead:
    return schemas.PublicTimetableSettingsRead(
        enabled=getattr(settings, enabled_column), token=getattr(settings, token_column)
    )


async def _read_link_settings(
    db: AsyncSession, organization_id: int, enabled_column: str, token_column: str
) -> schemas.PublicTimetableSettingsRead | None:
    settings = await get_settings(db, organization_id)
    return None if settings is None else _link_settings_read(settings, enabled_column, token_column)


async def _change_link_settings(
    db: AsyncSession,
    organization_id: int,
    enabled_column: str,
    token_column: str,
    *,
    enabled: bool | None = None,
    regenerate: bool = False,
) -> schemas.PublicTimetableSettingsRead | None:
    """Turn a public link on or off, or replace its token.

    The switch is not scheduler state, so it records no scheduler change.
    """
    settings = await get_settings(db, organization_id, for_update=True)
    if settings is None:
        return None
    if enabled is not None:
        setattr(settings, enabled_column, enabled)
    if regenerate or (enabled and getattr(settings, token_column) is None):
        setattr(settings, token_column, secrets.token_urlsafe(PUBLIC_TIMETABLE_TOKEN_BYTES))
    await db.flush()
    return _link_settings_read(settings, enabled_column, token_column)


async def get_public_timetable(
    db: AsyncSession, organization_id: int
) -> schemas.PublicTimetableSettingsRead | None:
    return await _read_link_settings(db, organization_id, *PUBLIC_TIMETABLE_COLUMNS)


async def set_public_timetable_enabled(
    db: AsyncSession, organization_id: int, enabled: bool
) -> schemas.PublicTimetableSettingsRead | None:
    result = await _change_link_settings(
        db, organization_id, *PUBLIC_TIMETABLE_COLUMNS, enabled=enabled
    )
    if result is not None:
        logger.info("public_timetable_switched", organization_id=organization_id, enabled=enabled)
    return result


async def regenerate_public_timetable_token(
    db: AsyncSession, organization_id: int
) -> schemas.PublicTimetableSettingsRead | None:
    result = await _change_link_settings(
        db, organization_id, *PUBLIC_TIMETABLE_COLUMNS, regenerate=True
    )
    if result is not None:
        logger.info("public_timetable_token_regenerated", organization_id=organization_id)
    return result


async def get_free_rooms(
    db: AsyncSession, organization_id: int
) -> schemas.PublicTimetableSettingsRead | None:
    return await _read_link_settings(db, organization_id, *FREE_ROOMS_COLUMNS)


async def set_free_rooms_enabled(
    db: AsyncSession, organization_id: int, enabled: bool
) -> schemas.PublicTimetableSettingsRead | None:
    result = await _change_link_settings(db, organization_id, *FREE_ROOMS_COLUMNS, enabled=enabled)
    if result is not None:
        logger.info("free_rooms_switched", organization_id=organization_id, enabled=enabled)
    return result


async def regenerate_free_rooms_token(
    db: AsyncSession, organization_id: int
) -> schemas.PublicTimetableSettingsRead | None:
    result = await _change_link_settings(db, organization_id, *FREE_ROOMS_COLUMNS, regenerate=True)
    if result is not None:
        logger.info("free_rooms_token_regenerated", organization_id=organization_id)
    return result


async def _apply_lesson_switches(
    db: AsyncSession,
    organization_id: int,
    settings: models.OrganizationSettings,
    data: schemas.OrganizationSettingsUpsert,
) -> None:
    """Save the two lesson switches. Nothing changes when the request is refused.

    Logs off turns approval off in the same save. Approval cannot be on while
    logs are off. Turning either off while lessons wait for approval is refused
    with the list of what waits, under the school-year lock that the lesson
    mutators use, so no lesson can be submitted meanwhile.
    """
    logs = (
        settings.lesson_logs_enabled
        if data.lesson_logs_enabled is None
        else data.lesson_logs_enabled
    )
    approval = (
        settings.lesson_approval_enabled
        if data.lesson_approval_enabled is None
        else data.lesson_approval_enabled
    )
    if not logs and approval:
        if data.lesson_approval_enabled:
            raise AppError(
                kind="validation",
                code="lesson_approval_requires_logs",
                detail=APPROVAL_NEEDS_LOGS_DETAIL,
            )
        approval = False
    if (logs, approval) == (settings.lesson_logs_enabled, settings.lesson_approval_enabled):
        return
    turning_logs_off = settings.lesson_logs_enabled and not logs
    turning_logs_on = not settings.lesson_logs_enabled and logs
    if (settings.lesson_approval_enabled and not approval) or turning_logs_off:
        await _refuse_while_lessons_wait(db, organization_id)
    year, _version = (
        await operations.active_year_and_version(db, organization_id)
        if turning_logs_off or turning_logs_on
        else (None, None)
    )
    now_utc = scheduler_jobs.scheduler_now() if year is not None else None
    if (turning_logs_on or turning_logs_off) and year is not None:
        await operations.lock_school_year_state(db, organization_id, year.id)
        if await has_active_generation(db, organization_id, year.id):
            raise AppError(
                kind="conflict",
                code="conflict",
                detail="Há uma geração de horário em curso. Aguarde que termine antes de alterar os sumários.",
            )
    if turning_logs_off and year is not None and now_utc is not None:
        pending = await count_unsettled_past_lessons(db, organization_id, year, now_utc)
        if pending.lessons > 0 and not data.confirm_lesson_credit:
            raise AppError(
                kind="conflict",
                code="lesson_credit_confirmation_required",
                detail=LESSON_CREDIT_CONFIRMATION_DETAIL,
                public_context={"lessons": pending.lessons, "minutes": pending.minutes},
            )
    if turning_logs_on and year is not None and now_utc is not None:
        await settle_past_lessons(db, organization_id, year, now_utc)
    settings.lesson_logs_enabled = logs
    settings.lesson_approval_enabled = approval
    await db.flush()
    if turning_logs_off and year is not None and now_utc is not None:
        await settle_past_lessons(db, organization_id, year, now_utc)
        await db.flush()
    logger.info(
        "lesson_switches_saved",
        organization_id=organization_id,
        lesson_logs_enabled=logs,
        lesson_approval_enabled=approval,
    )


async def _refuse_while_lessons_wait(db: AsyncSession, organization_id: int) -> None:
    year, _version = await operations.active_year_and_version(db, organization_id)
    if year is None:
        return
    await operations.lock_school_year_state(db, organization_id, year.id)
    waiting = await lesson_approval_service.list_pending(db, organization_id)
    if waiting:
        raise AppError(
            kind="conflict",
            code="lesson_approvals_pending",
            detail=APPROVALS_PENDING_DETAIL,
            public_context={
                "pending": [
                    item.model_dump(
                        mode="json",
                        include={
                            "kind",
                            "date",
                            "start_time",
                            "end_time",
                            "class_names",
                            "subject_name",
                            "teacher_name",
                        },
                    )
                    for item in waiting
                ]
            },
        )


async def upsert_settings(
    db: AsyncSession,
    organization_id: int,
    data: schemas.OrganizationSettingsUpsert,
    changed_by_membership_id: int | None = None,
) -> models.OrganizationSettings:
    """Cria ou actualiza o registo único de configuração."""
    existing = await get_settings(db, organization_id, True)
    if existing is None:
        organization_exists = await db.scalar(
            select(models.Organization.id)
            .where(models.Organization.id == organization_id)
            .with_for_update()
        )
        if organization_exists is None:
            raise RuntimeError(f"Organization {organization_id} not found")
        existing = await get_settings(db, organization_id, True)
    switches_only = bool(data.model_fields_set) and data.model_fields_set <= LESSON_SWITCH_FIELDS
    if existing is None and switches_only:
        existing = models.OrganizationSettings(organization_id=organization_id)
        db.add(existing)
        await db.flush()
    if existing:
        before_calendar = _calendar_settings_snapshot(existing)
        before_policy = _repair_policy_snapshot(existing)
        next_start_date = (
            data.school_start_date
            if data.school_start_date is not None
            else existing.school_start_date
        )
        next_hard_end_date = (
            data.school_hard_end_date
            if data.school_hard_end_date is not None
            else existing.school_hard_end_date
        )
        next_preferred_end_date = (
            data.preferred_end_date
            if data.preferred_end_date is not None
            else await get_preferred_end_date(db, organization_id)
        )
        previous_automatic_holidays = bool(getattr(existing, "automatic_holidays_enabled", False))
        next_automatic_holidays = (
            data.automatic_holidays_enabled
            if data.automatic_holidays_enabled is not None
            else previous_automatic_holidays
        )
        schemas.OrganizationSettingsUpsert._validate_school_dates(
            next_start_date,
            next_hard_end_date,
            next_preferred_end_date,
        )

        await _apply_lesson_switches(db, organization_id, existing, data)
        if switches_only:
            # The switches are not scheduler state: no calendar or policy change is recorded.
            await db.refresh(existing)
            return existing

        if data.school_start_date is not None:
            existing.school_start_date = data.school_start_date
        if data.school_hard_end_date is not None:
            existing.school_hard_end_date = data.school_hard_end_date
        if data.repair_stability_window_days is not None:
            existing.repair_stability_window_days = data.repair_stability_window_days
        if data.automatic_holidays_enabled is not None:
            existing.automatic_holidays_enabled = data.automatic_holidays_enabled
        await db.flush()
        await _sync_school_year_and_record_settings_changes(
            db,
            organization_id,
            existing,
            before_calendar=before_calendar,
            before_policy=before_policy,
            changed_by_membership_id=changed_by_membership_id,
            preferred_end_date=data.preferred_end_date,
        )
        if (
            next_automatic_holidays
            and (
                not previous_automatic_holidays
                or before_calendar
                != {
                    "start_date": next_start_date,
                    "hard_end_date": next_hard_end_date,
                }
            )
            and next_start_date is not None
            and next_hard_end_date is not None
        ):
            await sync_holidays(
                db,
                organization_id,
                changed_by_membership_id=changed_by_membership_id,
                school_start_date=next_start_date,
                school_hard_end_date=next_hard_end_date,
            )
        await db.flush()
        await db.refresh(existing)
        return existing

    new_settings = models.OrganizationSettings(
        organization_id=organization_id,
        school_start_date=data.school_start_date,
        school_hard_end_date=data.school_hard_end_date,
        repair_stability_window_days=data.repair_stability_window_days,
        automatic_holidays_enabled=bool(data.automatic_holidays_enabled),
    )
    db.add(new_settings)
    await db.flush()
    await _apply_lesson_switches(db, organization_id, new_settings, data)
    await _sync_school_year_and_record_settings_changes(
        db,
        organization_id,
        new_settings,
        before_calendar=None,
        before_policy=None,
        changed_by_membership_id=changed_by_membership_id,
        preferred_end_date=data.preferred_end_date,
    )
    if (
        new_settings.automatic_holidays_enabled
        and new_settings.school_start_date is not None
        and new_settings.school_hard_end_date is not None
    ):
        await sync_holidays(
            db,
            organization_id,
            changed_by_membership_id=changed_by_membership_id,
            school_start_date=new_settings.school_start_date,
            school_hard_end_date=new_settings.school_hard_end_date,
        )
    await db.flush()
    await db.refresh(new_settings)
    return new_settings


# ==========================================
#  ORGANIZATION GRID SETTINGS
# ==========================================


async def get_grid_settings(
    db: AsyncSession, organization_id: int
) -> models.OrganizationGridSettings | None:
    """Retorna as configurações únicas da grelha da escola."""
    result = await db.execute(
        select(models.OrganizationGridSettings).where(
            models.OrganizationGridSettings.organization_id == organization_id
        )
    )
    return result.scalar_one_or_none()


def _role_settings_snapshot(settings: models.OrganizationGridSettings) -> dict:
    return {
        "role_weeks_per_year": settings.role_weeks_per_year,
        "role_margin_percent": settings.role_margin_percent,
    }


async def get_role_settings(db: AsyncSession, organization_id: int) -> schemas.RoleSettingsRead:
    """Role parameters of the school; defaults apply before a grid row exists."""
    settings = await get_grid_settings(db, organization_id)
    if settings is None:
        return schemas.RoleSettingsRead(role_weeks_per_year=40, role_margin_percent=50)
    return schemas.RoleSettingsRead(**_role_settings_snapshot(settings))


async def update_role_settings(
    db: AsyncSession,
    organization_id: int,
    data: schemas.RoleSettingsUpdate,
    changed_by_membership_id: int | None = None,
) -> schemas.RoleSettingsRead:
    """Update role parameters and make pending proposals stale (W19)."""
    locked = await db.scalar(
        select(models.Organization.id)
        .where(models.Organization.id == organization_id)
        .with_for_update()
    )
    if locked is None:
        raise AppError(kind="not_found", code="resource_not_found", detail="Organization not found")
    settings = await get_grid_settings(db, organization_id)
    if settings is None:
        settings = models.OrganizationGridSettings(
            organization_id=organization_id,
            role_weeks_per_year=40,
            role_margin_percent=50,
        )
        db.add(settings)
        await db.flush()
        before = None
        operation = models.SchedulerStateChangeOperation.CREATE
    else:
        before = _role_settings_snapshot(settings)
        operation = models.SchedulerStateChangeOperation.UPDATE
    if data.role_weeks_per_year is not None:
        settings.role_weeks_per_year = data.role_weeks_per_year
    if data.role_margin_percent is not None:
        settings.role_margin_percent = data.role_margin_percent
    after = _role_settings_snapshot(settings)
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="ROLE_SETTINGS",
        entity_id=settings.id,
        operation=operation,
        before=before,
        after=after,
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return schemas.RoleSettingsRead(**after)


CLASS_HOUR_FIELDS = tuple(
    name for name in schemas.ClassHourSettings.model_fields if name != "lunch_turns"
)


async def _lunch_turn_rows(
    db: AsyncSession, organization_id: int
) -> list[models.BuildingLunchTurn]:
    rows = await db.scalars(
        select(models.BuildingLunchTurn)
        .where(models.BuildingLunchTurn.organization_id == organization_id)
        .order_by(models.BuildingLunchTurn.building_id, models.BuildingLunchTurn.start_time)
    )
    return list(rows)


async def get_class_hour_settings(
    db: AsyncSession, organization_id: int
) -> schemas.ClassHourSettings:
    """Class hour limits and lunch turns; a school without a grid row has none."""
    settings = await get_grid_settings(db, organization_id)
    turns: dict[int, list[schemas.LunchTurn]] = {}
    for row in await _lunch_turn_rows(db, organization_id):
        turns.setdefault(row.building_id, []).append(
            schemas.LunchTurn(start_time=row.start_time, end_time=row.end_time)
        )
    return schemas.ClassHourSettings(
        **({} if settings is None else {f: getattr(settings, f) for f in CLASS_HOUR_FIELDS}),
        lunch_turns=[
            schemas.BuildingLunchTurns(building_id=building_id, turns=rows)
            for building_id, rows in turns.items()
        ],
    )


async def replace_class_hour_settings(
    db: AsyncSession,
    organization_id: int,
    data: schemas.ClassHourSettings,
    changed_by_membership_id: int | None = None,
) -> schemas.ClassHourSettings:
    """Replace the whole configuration and make pending proposals stale."""
    await db.execute(
        select(models.Organization.id)
        .where(models.Organization.id == organization_id)
        .with_for_update()
    )
    for entry in data.lunch_turns:
        await building_service.resolve_building(db, organization_id, entry.building_id)
    before = await get_class_hour_settings(db, organization_id)
    if before == data:
        return before

    settings = await get_grid_settings(db, organization_id)
    operation = models.SchedulerStateChangeOperation.UPDATE
    if settings is None:
        settings = models.OrganizationGridSettings(organization_id=organization_id)
        db.add(settings)
        operation = models.SchedulerStateChangeOperation.CREATE
    for field in CLASS_HOUR_FIELDS:
        setattr(settings, field, getattr(data, field))
    await db.execute(
        delete(models.BuildingLunchTurn).where(
            models.BuildingLunchTurn.organization_id == organization_id
        )
    )
    db.add_all(
        models.BuildingLunchTurn(
            organization_id=organization_id,
            building_id=entry.building_id,
            start_time=turn.start_time,
            end_time=turn.end_time,
        )
        for entry in data.lunch_turns
        for turn in entry.turns
    )
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="CLASS_HOUR_SETTINGS",
        entity_id=settings.id,
        operation=operation,
        before=before.model_dump(),
        after=data.model_dump(),
        changed_by_membership_id=changed_by_membership_id,
    )
    return data


async def upsert_grid_settings(
    db: AsyncSession,
    organization_id: int,
    data: schemas.OrganizationGridSettingsUpsert,
    changed_by_membership_id: int | None = None,
) -> models.OrganizationGridSettings:
    """Legacy transactional wrapper for lunch settings."""
    settings, _ = await prepare_grid_settings(
        db,
        organization_id,
        data,
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    await db.refresh(settings)
    return settings


async def prepare_grid_settings(
    db: AsyncSession,
    organization_id: int,
    data: schemas.OrganizationGridSettingsUpsert,
    changed_by_membership_id: int | None = None,
) -> tuple[models.OrganizationGridSettings, bool]:
    """Prepare lunch settings and audit without committing."""
    existing = await get_grid_settings(db, organization_id)
    if existing:
        before = _grid_settings_snapshot(existing)
        before_travel = {"travel_minutes": getattr(existing, "travel_minutes", 30)}
        next_lunch_start = (
            data.lunch_window_start
            if data.lunch_window_start is not None
            else existing.lunch_window_start
        )
        next_lunch_end = (
            data.lunch_window_end
            if data.lunch_window_end is not None
            else existing.lunch_window_end
        )
        next_lunch_min = (
            data.lunch_min_duration_minutes
            if data.lunch_min_duration_minutes is not None
            else existing.lunch_min_duration_minutes
        )
        schemas.OrganizationGridSettingsUpsert._validate_lunch_inputs(
            next_lunch_start,
            next_lunch_end,
            next_lunch_min,
        )

        if data.lunch_window_start is not None:
            existing.lunch_window_start = data.lunch_window_start
        if data.lunch_window_end is not None:
            existing.lunch_window_end = data.lunch_window_end
        if data.lunch_min_duration_minutes is not None:
            existing.lunch_min_duration_minutes = data.lunch_min_duration_minutes
        if data.travel_minutes is not None:
            existing.travel_minutes = data.travel_minutes
        after = _grid_settings_snapshot(existing)
        # SimpleNamespace doubles in unit tests may not define travel_minutes.
        after_travel = {"travel_minutes": getattr(existing, "travel_minutes", 30)}
        changed_lunch = before != after
        changed_travel = before_travel != after_travel
        if not changed_lunch and not changed_travel:
            return existing, False
        if changed_lunch:
            await record_scheduler_change(
                db,
                organization_id,
                entity_type="LUNCH_SETTINGS",
                entity_id=existing.id,
                operation=models.SchedulerStateChangeOperation.UPDATE,
                before=before,
                after=after,
                changed_by_membership_id=changed_by_membership_id,
            )
        if changed_travel:
            await record_scheduler_change(
                db,
                organization_id,
                entity_type="TRAVEL_SETTINGS",
                entity_id=existing.id,
                operation=models.SchedulerStateChangeOperation.UPDATE,
                before=before_travel,
                after=after_travel,
                changed_by_membership_id=changed_by_membership_id,
            )
        await db.flush()
        return existing, True

    new_settings = models.OrganizationGridSettings(
        organization_id=organization_id,
        lunch_window_start=data.lunch_window_start,
        lunch_window_end=data.lunch_window_end,
        lunch_min_duration_minutes=data.lunch_min_duration_minutes,
        travel_minutes=30 if data.travel_minutes is None else data.travel_minutes,
    )
    db.add(new_settings)
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="LUNCH_SETTINGS",
        entity_id=new_settings.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=_grid_settings_snapshot(new_settings),
        changed_by_membership_id=changed_by_membership_id,
    )
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="TRAVEL_SETTINGS",
        entity_id=new_settings.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=_travel_settings_snapshot(new_settings),
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return new_settings, True


async def save_and_regenerate_grid(
    db: AsyncSession,
    organization_id: int,
    command: schemas.GridConfigurationCommand,
    changed_by_membership_id: int | None = None,
    building_id: int | None = None,
) -> schemas.GridConfigurationResponse:
    """Commit lunch settings and a protected timetable-grid replacement atomically."""
    plan = await timeslot_service.preflight_grid_regeneration(
        db,
        command.timeslots,
        organization_id,
        changed_by_membership_id,
        building_id=building_id,
    )
    _, settings_changed = await prepare_grid_settings(
        db,
        organization_id,
        command.grid_settings,
        changed_by_membership_id,
    )
    generated_count = await timeslot_service.apply_grid_regeneration(
        db,
        plan,
        changed_by_membership_id,
        building_id=building_id,
    )
    await db.flush()

    changed = settings_changed or plan.changed or plan.configuration_changed
    logger.info(
        "grid_regeneration_committed",
        organization_id=organization_id,
        building_id=plan.building_id,
        actor_membership_id=changed_by_membership_id,
        previous_count=len(plan.before_grid),
        generated_count=generated_count,
        changed=changed,
        grid_regenerated=plan.changed,
    )
    if plan.changed:
        message = "Grelha configurada e regenerada com sucesso."
    elif changed:
        message = "A configuração da grelha foi atualizada sem alterar os blocos."
    else:
        message = "A configuração da grelha já estava atualizada."
    return schemas.GridConfigurationResponse(
        message=message,
        generated_count=generated_count,
        changed=changed,
        grid_regenerated=plan.changed,
    )


# ==========================================
#  SCHOOL CALENDAR EVENTS
# ==========================================


async def list_calendar_events(
    db: AsyncSession,
    organization_id: int,
    from_date: date | None = None,
    to_date: date | None = None,
) -> Sequence[models.SchoolCalendarEvent]:
    """Lista eventos do calendário, opcionalmente filtrados por intervalo de datas."""
    query = select(models.SchoolCalendarEvent).where(
        models.SchoolCalendarEvent.organization_id == organization_id
    )
    if from_date:
        query = query.where(models.SchoolCalendarEvent.end_date >= from_date)
    if to_date:
        query = query.where(models.SchoolCalendarEvent.start_date <= to_date)
    query = query.order_by(models.SchoolCalendarEvent.start_date)
    result = await db.execute(query)
    events = result.scalars().all()
    settings = await get_settings(db, organization_id)
    active_start_year = (
        None
        if settings is None or settings.school_start_date is None
        else settings.school_start_date.year
    )
    for event in events:
        event.applies_to_current_school_year = (
            event.school_year_start_year is None
            or event.school_year_start_year == active_start_year
        )
    return events


async def create_calendar_event(
    db: AsyncSession,
    organization_id: int,
    data: schemas.SchoolCalendarEventCreate,
    changed_by_membership_id: int | None = None,
) -> models.SchoolCalendarEvent:
    if data.event_type == models.CalendarEventType.internship_flow:
        return await internship_flow_service.create_flow(
            db,
            organization_id,
            data,
            changed_by_membership_id=changed_by_membership_id,
        )
    if data.class_ids:
        raise ValueError("Só um fluxo de estágio pode abranger turmas.")
    settings = await get_settings(db, organization_id)
    if settings:
        min_date = settings.school_start_date
        max_date = settings.school_hard_end_date

        if min_date and (data.start_date < min_date or data.end_date < min_date):
            raise ValueError(
                f"Evento fora do intervalo permitido. O calendário escolar começa a {min_date.isoformat()}."
            )
        if max_date and (data.start_date > max_date or data.end_date > max_date):
            raise ValueError(
                f"Evento fora do intervalo permitido. O calendário escolar termina a {max_date.isoformat()}."
            )

    event = models.SchoolCalendarEvent(
        organization_id=organization_id,
        name=data.name,
        start_date=data.start_date,
        end_date=data.end_date,
        event_type=data.event_type,
        source=models.CalendarEventSource.manual,
    )
    db.add(event)
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="CALENDAR_EVENT",
        entity_id=event.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=_calendar_event_snapshot(event),
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    await db.refresh(event)
    return event


async def delete_calendar_event(
    db: AsyncSession,
    organization_id: int,
    event_id: int,
    changed_by_membership_id: int | None = None,
) -> bool:
    result = await db.execute(
        select(models.SchoolCalendarEvent).where(
            and_(
                models.SchoolCalendarEvent.id == event_id,
                models.SchoolCalendarEvent.organization_id == organization_id,
            )
        )
    )
    event = result.scalar_one_or_none()
    if not event:
        return False
    if event.event_type == models.CalendarEventType.internship_flow:
        await internship_flow_service.delete_flow(
            db,
            organization_id,
            event_id,
            changed_by_membership_id=changed_by_membership_id,
        )
        return True
    before = _calendar_event_snapshot(event)
    await db.delete(event)
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="CALENDAR_EVENT",
        entity_id=event.id,
        operation=models.SchedulerStateChangeOperation.DELETE,
        before=before,
        after=None,
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return True


async def update_calendar_event(
    db: AsyncSession,
    organization_id: int,
    event_id: int,
    data: schemas.SchoolCalendarEventUpdate,
    changed_by_membership_id: int | None = None,
) -> models.SchoolCalendarEvent:
    """Atualiza um fluxo de estágio. Eventos gerais e automáticos não são editáveis."""
    return await internship_flow_service.update_flow(
        db,
        organization_id,
        event_id,
        data,
        changed_by_membership_id=changed_by_membership_id,
    )


async def preview_calendar_event_change(
    db: AsyncSession,
    organization_id: int,
    data: schemas.CalendarEventChangePreviewRequest,
) -> schemas.CalendarEventChangePreviewRead:
    return await internship_flow_service.preview_change(db, organization_id, data)


# ==========================================
#  IMPORTAÇÃO DE FERIADOS (via package `holidays`)
# ==========================================


def _get_pt_holidays(years: list[int]) -> dict[date, str]:
    """Obtém feriados de Portugal para os anos indicados, sem subdivisão regional."""
    return pt_holidays_lib.Portugal(years=years)


async def sync_holidays(
    db: AsyncSession,
    organization_id: int,
    changed_by_membership_id: int | None = None,
    school_start_date: date | None = None,
    school_hard_end_date: date | None = None,
) -> int:
    """Importa feriados nacionais para o calendário da escola.

    Remove todos os eventos AUTO existentes e recria-os.
    Garante idempotência: pode ser chamado várias vezes sem duplicados.
    Retorna o número de feriados importados.
    """
    try:
        settings = await get_settings(db, organization_id, True)
        if settings is None:
            await db.scalar(
                select(models.Organization.id)
                .where(models.Organization.id == organization_id)
                .with_for_update()
            )
            settings = await get_settings(db, organization_id, True)
        min_date = school_start_date
        max_date = school_hard_end_date
        if min_date is None:
            min_date = settings.school_start_date if settings else None
        if max_date is None:
            max_date = settings.school_hard_end_date if settings else None
        if min_date is not None and max_date is not None and max_date < min_date:
            raise HolidaySyncError("O período dos feriados é inválido.")

        if min_date is None:
            current_year = date.today().year
            years = [current_year, current_year + 1]
        else:
            end_year = max_date.year if max_date else min_date.year + 1
            years = list(range(min_date.year, end_year + 1))

        existing_auto_events = await db.scalars(
            select(models.SchoolCalendarEvent).where(
                models.SchoolCalendarEvent.organization_id == organization_id,
                models.SchoolCalendarEvent.source == models.CalendarEventSource.auto,
            )
        )
        before = _sorted_calendar_snapshots(existing_auto_events.all())
        await db.execute(
            delete(models.SchoolCalendarEvent).where(
                and_(
                    models.SchoolCalendarEvent.organization_id == organization_id,
                    models.SchoolCalendarEvent.source == models.CalendarEventSource.auto,
                )
            )
        )

        holiday_map = _get_pt_holidays(years)
        count = 0
        created_events: list[models.SchoolCalendarEvent] = []
        for holiday_date, holiday_name in sorted(holiday_map.items()):
            if min_date and holiday_date < min_date:
                continue
            if max_date and holiday_date > max_date:
                continue

            event = models.SchoolCalendarEvent(
                organization_id=organization_id,
                name=holiday_name,
                start_date=holiday_date,
                end_date=holiday_date,
                event_type=models.CalendarEventType.national_holiday,
                source=models.CalendarEventSource.auto,
            )
            db.add(event)
            created_events.append(event)
            count += 1

        await db.flush()
        await record_scheduler_change(
            db,
            organization_id,
            entity_type="CALENDAR_EVENT",
            entity_id=None,
            operation=models.SchedulerStateChangeOperation.BULK_IMPORT,
            before=before,
            after=_sorted_calendar_snapshots(created_events),
            changed_by_membership_id=changed_by_membership_id,
            metadata={"imported_count": count, "source": "AUTO"},
        )
        await db.flush()
        return count
    except HolidaySyncError:
        raise
    except Exception as exc:
        logger.error(
            "holiday_sync_failed",
            organization_id=organization_id,
            actor_membership_id=changed_by_membership_id,
            error_type=type(exc).__name__,
            exception_frames=safe_exception_frames(exc),
        )
        raise HolidaySyncError() from exc
