"""Publish schedules by periods: store, calculations and writes (Phase 6, 3a).

There is one date per school year, ``scheduler_school_year_state.published_until``.
Everything up to that day is visible when the school option is on. The option
lives in ``organization_settings.publish_by_periods_enabled`` and is off by
default. This module is the single owner of the rule: visibility reads
``visible_until`` and the protected published days read ``published_dates``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.scheduler.infrastructure.models import (
    JOB_ACTIVE_STATUSES,
    SchedulerJobV1,
    SchedulerLessonLogV1,
    SchedulerLessonV1,
    SchedulerProposalV1,
    SchedulerVersionUnplacedV1,
    SchedulerVersionV1,
)
from app.services.scheduler_state_service import record_scheduler_change

PUBLICATION_ENTITY_TYPE = "SCHEDULE_PUBLICATION"

NO_SCHEDULE_REASON = "Aprove primeiro um horário."
LIMIT_END_OF_YEAR_REASON = "Publicado até ao fim do ano"
LIMIT_TWELVE_WEEKS_REASON = "Já tem 12 semanas publicadas"

PROPOSAL_PENDING_DETAIL = "Aprove ou rejeite primeiro a proposta."
GENERATION_ACTIVE_DETAIL = "Aguarde que a geração termine."
WEEK_STARTED_DETAIL = "Esta semana já começou."
NOT_ENABLED_DETAIL = "Ligue primeiro a opção Publicar por períodos."
DATE_OUT_OF_RANGE_DETAIL = "Escolha uma data dentro do período permitido."
CONFLICT_DETAIL = "O último dia publicado mudou entretanto. Atualize e tente novamente."
SETTINGS_NOT_FOUND_DETAIL = "Configurações da escola não encontradas"

FOUR_WEEK_OFFSET_DAYS = 27
TWELVE_WEEK_OFFSET_DAYS = 83


class PublicationError(ValueError):
    """The publication action cannot be applied to the current state."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 409,
        context: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.context = context or {}


class VisibleUntil(NamedTuple):
    """What a non-admin may see: disabled means no limit.

    ``enabled`` distinguishes "the option is off, show everything" from
    "the option is on and nothing is published yet, show nothing".
    """

    enabled: bool
    published_until: date | None

    def includes(self, day: date) -> bool:
        if not self.enabled:
            return True
        return self.published_until is not None and day <= self.published_until


@dataclass(frozen=True)
class PublicationDates:
    proposed_until: date
    min_withdraw_date: date
    max_publish_date: date
    limit_reason: str | None


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def sunday_of(day: date) -> date:
    return monday_of(day) + timedelta(days=6)


def publication_dates(
    *,
    start_date: date,
    hard_end_date: date,
    published_until: date | None,
    today: date,
) -> PublicationDates:
    """Suggestion, withdrawal floor, publication ceiling and limit reason (W06)."""
    this_monday = monday_of(today)
    first_monday = monday_of(start_date)
    period_start = (
        published_until + timedelta(days=1) if published_until is not None else start_date
    )
    base = max(period_start, this_monday, first_monday)
    base_monday = monday_of(base)
    suggested = base_monday + timedelta(days=FOUR_WEEK_OFFSET_DAYS)
    cap_monday = max(this_monday, first_monday)
    cap_date = cap_monday + timedelta(days=TWELVE_WEEK_OFFSET_DAYS)
    max_publish_date = min(hard_end_date, cap_date)
    proposed_until = min(suggested, max_publish_date)
    if published_until is not None and published_until >= hard_end_date:
        limit_reason: str | None = LIMIT_END_OF_YEAR_REASON
    elif published_until is not None and published_until >= cap_date:
        limit_reason = LIMIT_TWELVE_WEEKS_REASON
    else:
        limit_reason = None
    return PublicationDates(
        proposed_until=proposed_until,
        min_withdraw_date=this_monday + timedelta(days=6),
        max_publish_date=max_publish_date,
        limit_reason=limit_reason,
    )


async def visible_until(db: AsyncSession, organization_id: int) -> VisibleUntil:
    """The visibility boundary of one school (W08, part 3a).

    With the option off there is no limit. With the option on, only
    ``published_until`` (or nothing, when it is null) is visible.
    """
    row = (
        await db.execute(
            select(
                models.OrganizationSettings.publish_by_periods_enabled,
                models.SchedulerSchoolYearState.published_until,
            )
            .outerjoin(
                models.SchedulerSchoolYear,
                and_(
                    models.SchedulerSchoolYear.organization_id
                    == models.OrganizationSettings.organization_id,
                    models.SchedulerSchoolYear.is_active.is_(True),
                ),
            )
            .outerjoin(
                models.SchedulerSchoolYearState,
                and_(
                    models.SchedulerSchoolYearState.organization_id
                    == models.OrganizationSettings.organization_id,
                    models.SchedulerSchoolYearState.school_year_id == models.SchedulerSchoolYear.id,
                ),
            )
            .where(models.OrganizationSettings.organization_id == organization_id)
        )
    ).first()
    if row is None or not row[0]:
        return VisibleUntil(enabled=False, published_until=None)
    return VisibleUntil(enabled=True, published_until=row[1])


def published_dates_for(visible: VisibleUntil, year_dates: Iterable[date]) -> frozenset[date]:
    """The grid days of ``year_dates`` up to the published date (W08, F6-R04)."""
    if not visible.enabled or visible.published_until is None:
        return frozenset()
    limit = visible.published_until
    return frozenset(day for day in year_dates if day <= limit)


async def published_dates(
    db: AsyncSession, organization_id: int, year_dates: Iterable[date]
) -> frozenset[date]:
    """The protected published days of one school (W08, W05, F6-R43).

    Empty with the option off, with nothing published, or before an approved
    schedule exists: a first generation keeps every day of the year.
    """
    visible = await visible_until(db, organization_id)
    if not visible.enabled or visible.published_until is None:
        return frozenset()
    active_version = await db.scalar(
        select(models.SchedulerSchoolYearState.active_schedule_version_id)
        .join(
            models.SchedulerSchoolYear,
            and_(
                models.SchedulerSchoolYear.organization_id
                == models.SchedulerSchoolYearState.organization_id,
                models.SchedulerSchoolYear.id == models.SchedulerSchoolYearState.school_year_id,
            ),
        )
        .where(
            models.SchedulerSchoolYearState.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
        .limit(1)
    )
    if active_version is None:
        return frozenset()
    return published_dates_for(visible, year_dates)


async def publication_state(
    db: AsyncSession,
    organization_id: int,
    *,
    now_utc: datetime,
    target_date: date | None = None,
) -> dict:
    """Everything the screen needs to show and publish one school year."""
    settings = await db.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == organization_id
        )
    )
    enabled = bool(settings.publish_by_periods_enabled) if settings is not None else False
    year = await db.scalar(
        select(models.SchedulerSchoolYear).where(
            models.SchedulerSchoolYear.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
    )
    if year is None:
        return {
            "enabled": enabled,
            "published_until": None,
            "proposed_until": None,
            "min_withdraw_date": None,
            "max_publish_date": None,
            "can_publish": False,
            "limit_reason": None,
            "pending_absences_in_period": 0,
            "unplaced_minutes_in_year": 0,
        }
    state = await db.scalar(
        select(models.SchedulerSchoolYearState).where(
            models.SchedulerSchoolYearState.organization_id == organization_id,
            models.SchedulerSchoolYearState.school_year_id == year.id,
        )
    )
    published_until = state.published_until if state is not None else None
    today = _local_today(year, now_utc)
    dates = publication_dates(
        start_date=year.start_date,
        hard_end_date=year.hard_end_date,
        published_until=published_until,
        today=today,
    )
    has_schedule = state is not None and state.active_schedule_version_id is not None
    limit_reason = dates.limit_reason
    if enabled and not has_schedule and limit_reason is None:
        limit_reason = NO_SCHEDULE_REASON
    can_publish = bool(enabled and has_schedule and limit_reason is None)

    version_id = await _active_version_id(db, organization_id, year.id)
    period_start = year.start_date
    if published_until is not None:
        period_start = max(period_start, published_until + timedelta(days=1))
    count_until = target_date or dates.proposed_until
    pending_absences = (
        await _pending_absences(
            db,
            organization_id,
            year.id,
            version_id,
            period_start,
            count_until,
        )
        if version_id is not None and period_start <= count_until
        else 0
    )
    unplaced_minutes = (
        await _unplaced_minutes(db, organization_id, year.id, version_id)
        if version_id is not None
        else 0
    )
    return {
        "enabled": enabled,
        "published_until": published_until,
        "proposed_until": dates.proposed_until,
        "min_withdraw_date": dates.min_withdraw_date,
        "max_publish_date": dates.max_publish_date,
        "can_publish": can_publish,
        "limit_reason": limit_reason,
        "pending_absences_in_period": pending_absences,
        "unplaced_minutes_in_year": unplaced_minutes,
    }


async def set_published_until(
    db: AsyncSession,
    organization_id: int,
    *,
    published_until: date,
    expected_published_until: date | None,
    changed_by_membership_id: int | None,
    now_utc: datetime,
) -> None:
    """Publish or withdraw up to ``published_until`` (W04, W06, W11, F6-R24)."""
    year = await db.scalar(
        select(models.SchedulerSchoolYear).where(
            models.SchedulerSchoolYear.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
    )
    state = None
    if year is not None:
        state = await db.scalar(
            select(models.SchedulerSchoolYearState)
            .where(
                models.SchedulerSchoolYearState.organization_id == organization_id,
                models.SchedulerSchoolYearState.school_year_id == year.id,
            )
            .with_for_update()
        )
    settings = await db.scalar(
        select(models.OrganizationSettings).where(
            models.OrganizationSettings.organization_id == organization_id
        )
    )
    if settings is None:
        raise PublicationError(
            "settings_not_found",
            SETTINGS_NOT_FOUND_DETAIL,
            status_code=404,
        )
    if not settings.publish_by_periods_enabled:
        raise PublicationError("publication_not_enabled", NOT_ENABLED_DETAIL)
    if year is None or state is None:
        if expected_published_until is not None:
            raise PublicationError(
                "publication_conflict",
                CONFLICT_DETAIL,
                context={"published_until": None},
            )
        raise PublicationError("publication_no_schedule", NO_SCHEDULE_REASON)
    await _ensure_no_active_work(db, organization_id, year.id)
    if state.published_until != expected_published_until:
        raise PublicationError(
            "publication_conflict",
            CONFLICT_DETAIL,
            context={
                "published_until": (
                    state.published_until.isoformat() if state.published_until is not None else None
                )
            },
        )
    if state.active_schedule_version_id is None:
        raise PublicationError("publication_no_schedule", NO_SCHEDULE_REASON)

    today = _local_today(year, now_utc)
    dates = publication_dates(
        start_date=year.start_date,
        hard_end_date=year.hard_end_date,
        published_until=state.published_until,
        today=today,
    )
    if published_until < year.start_date or published_until > dates.max_publish_date:
        raise PublicationError(
            "publication_date_out_of_range",
            DATE_OUT_OF_RANGE_DETAIL,
            status_code=422,
        )
    if (
        state.published_until is not None
        and published_until < state.published_until
        and published_until < dates.min_withdraw_date
    ):
        raise PublicationError("publication_week_started", WEEK_STARTED_DETAIL)
    if published_until == state.published_until:
        return

    previous = state.published_until
    operation = (
        models.SchedulerStateChangeOperation.CREATE
        if previous is None
        else models.SchedulerStateChangeOperation.UPDATE
    )
    state.published_until = published_until
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type=PUBLICATION_ENTITY_TYPE,
        entity_id=state.school_year_id,
        operation=operation,
        before={"published_until": previous},
        after={"published_until": published_until},
        changed_by_membership_id=changed_by_membership_id,
        future_impacting=False,
    )
    await db.flush()


async def set_publish_by_periods(
    db: AsyncSession,
    organization_id: int,
    *,
    enabled: bool,
    changed_by_membership_id: int | None,
    now_utc: datetime,
) -> None:
    """Turn the school option on or off (W04, W05, W11, F6-R53)."""
    settings = await db.scalar(
        select(models.OrganizationSettings)
        .where(models.OrganizationSettings.organization_id == organization_id)
        .with_for_update()
    )
    if settings is None:
        raise PublicationError(
            "settings_not_found",
            SETTINGS_NOT_FOUND_DETAIL,
            status_code=404,
        )
    year = await db.scalar(
        select(models.SchedulerSchoolYear).where(
            models.SchedulerSchoolYear.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
    )
    state = None
    if year is not None:
        state = await db.scalar(
            select(models.SchedulerSchoolYearState)
            .where(
                models.SchedulerSchoolYearState.organization_id == organization_id,
                models.SchedulerSchoolYearState.school_year_id == year.id,
            )
            .with_for_update()
        )
    if bool(settings.publish_by_periods_enabled) == enabled:
        return
    if year is not None and state is not None:
        await _ensure_no_active_work(db, organization_id, year.id)

    before = {
        "enabled": bool(settings.publish_by_periods_enabled),
        "published_until": state.published_until if state is not None else None,
    }
    settings.publish_by_periods_enabled = enabled
    if state is not None:
        if enabled and year is not None and state.active_schedule_version_id is not None:
            today = _local_today(year, now_utc)
            state.published_until = (
                min(sunday_of(today), year.hard_end_date) if today >= year.start_date else None
            )
        else:
            state.published_until = None
    after = {
        "enabled": enabled,
        "published_until": state.published_until if state is not None else None,
    }
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type=PUBLICATION_ENTITY_TYPE,
        entity_id=state.school_year_id if state is not None else None,
        operation=models.SchedulerStateChangeOperation.UPDATE,
        before=before,
        after=after,
        changed_by_membership_id=changed_by_membership_id,
        future_impacting=False,
    )
    await db.flush()


async def _ensure_no_active_work(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
) -> None:
    active_job = await db.scalar(
        select(SchedulerJobV1.id)
        .where(
            SchedulerJobV1.organization_id == organization_id,
            SchedulerJobV1.school_year_id == school_year_id,
            SchedulerJobV1.status.in_(JOB_ACTIVE_STATUSES),
        )
        .limit(1)
    )
    if active_job is not None:
        raise PublicationError(
            "publication_generation_active",
            GENERATION_ACTIVE_DETAIL,
        )
    pending_proposal = await db.scalar(
        select(SchedulerProposalV1.id)
        .where(
            SchedulerProposalV1.organization_id == organization_id,
            SchedulerProposalV1.school_year_id == school_year_id,
            SchedulerProposalV1.status == "PENDING",
        )
        .limit(1)
    )
    if pending_proposal is not None:
        raise PublicationError(
            "publication_proposal_pending",
            PROPOSAL_PENDING_DETAIL,
        )


def _local_today(year: models.SchedulerSchoolYear, now_utc: datetime) -> date:
    return now_utc.astimezone(ZoneInfo(year.timezone)).date()


async def _active_version_id(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
) -> int | None:
    return await db.scalar(
        select(SchedulerVersionV1.id).where(
            SchedulerVersionV1.organization_id == organization_id,
            SchedulerVersionV1.school_year_id == school_year_id,
            SchedulerVersionV1.status == "ACTIVE",
        )
    )


async def _pending_absences(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version_id: int,
    period_start: date,
    period_end: date,
) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(SchedulerLessonLogV1)
        .join(
            SchedulerLessonV1,
            and_(
                SchedulerLessonV1.organization_id == SchedulerLessonLogV1.organization_id,
                SchedulerLessonV1.school_year_id == SchedulerLessonLogV1.school_year_id,
                SchedulerLessonV1.id == SchedulerLessonLogV1.lesson_id,
            ),
        )
        .where(
            SchedulerLessonLogV1.organization_id == organization_id,
            SchedulerLessonLogV1.school_year_id == school_year_id,
            SchedulerLessonLogV1.withdrawn_at.is_(None),
            SchedulerLessonLogV1.status == "OCCURRENCE",
            SchedulerLessonLogV1.decision.is_(None),
            SchedulerLessonV1.version_id == version_id,
            SchedulerLessonV1.school_date >= period_start,
            SchedulerLessonV1.school_date <= period_end,
        )
    )
    return int(count or 0)


async def _unplaced_minutes(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version_id: int,
) -> int:
    total = await db.scalar(
        select(func.coalesce(func.sum(SchedulerVersionUnplacedV1.unplaced_minutes), 0)).where(
            SchedulerVersionUnplacedV1.organization_id == organization_id,
            SchedulerVersionUnplacedV1.school_year_id == school_year_id,
            SchedulerVersionUnplacedV1.version_id == version_id,
        )
    )
    return int(total or 0)
