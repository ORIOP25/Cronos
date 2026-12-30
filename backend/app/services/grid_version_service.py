"""Tenant-scoped resolution and persistence of date-effective grid versions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.exceptions import AppError
from app.scheduler.domain.grid_versions import (
    GridVersionRef,
    build_grid_configuration,
    select_effective_grid_version,
)
from app.scheduler.infrastructure.steady_reads import steady
from app.services import building_service


@dataclass(frozen=True)
class ResolvedGrid:
    version: models.GridVersion | None
    blocks: tuple[models.Timeslot, ...]


async def school_today(db: AsyncSession, organization_id: int) -> date:
    """Today in the school's own timezone (falls back to the server date)."""
    timezone_name = await db.scalar(
        select(models.SchedulerSchoolYear.timezone)
        .where(
            models.SchedulerSchoolYear.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
        .limit(1)
    )
    if not timezone_name:
        return date.today()
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return date.today()
    return datetime.now(zone).date()


@steady
async def _first_building(db: AsyncSession, organization_id: int) -> models.SchoolBuilding | None:
    return await db.scalar(
        select(models.SchoolBuilding)
        .where(models.SchoolBuilding.organization_id == organization_id)
        .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
        .limit(1)
    )


@steady
async def read_building(
    db: AsyncSession, organization_id: int, building_id: int | None
) -> models.SchoolBuilding | None:
    """Building of the school without side effects; omitted means the first building."""
    if building_id is None:
        return await _first_building(db, organization_id)
    return await building_service.resolve_building(db, organization_id, building_id)


async def resolve_grid_building(
    db: AsyncSession, organization_id: int, building_id: int | None
) -> models.SchoolBuilding:
    """Building that owns a grid; external venues without one are rejected."""
    building = await building_service.resolve_building(db, organization_id, building_id)
    if not building.has_own_grid:
        raise AppError(
            kind="validation",
            code="building_has_no_grid",
            detail="Este edifício não tem grelha própria.",
            public_context={"resource": "building", "building_id": building.id},
        )
    return building


async def is_first_building(
    db: AsyncSession, organization_id: int, building: models.SchoolBuilding | None
) -> bool:
    """Legacy unversioned blocks belong only to the school's first building."""
    if building is None:
        return True
    first = await _first_building(db, organization_id)
    return first is None or first.id == building.id


@steady
async def _versions_for_building(
    db: AsyncSession,
    organization_id: int,
    building: models.SchoolBuilding | None,
) -> list[models.GridVersion]:
    if building is None:
        return []
    result = await db.execute(
        select(models.GridVersion)
        .where(
            models.GridVersion.organization_id == organization_id,
            models.GridVersion.building_id == building.id,
        )
        .order_by(models.GridVersion.effective_date, models.GridVersion.id)
    )
    return list(result.scalars().all())


async def list_grid_versions(
    db: AsyncSession, organization_id: int, building_id: int | None = None
) -> list[models.GridVersion]:
    building = await read_building(db, organization_id, building_id)
    return await _versions_for_building(db, organization_id, building)


async def get_grid_version(
    db: AsyncSession, organization_id: int, version_id: int
) -> models.GridVersion | None:
    return await db.scalar(
        select(models.GridVersion).where(
            models.GridVersion.organization_id == organization_id,
            models.GridVersion.id == version_id,
        )
    )


def _select_version(
    versions: list[models.GridVersion],
    on_date: date,
    pending_version_id: int | None,
) -> models.GridVersion | None:
    if not versions:
        return None
    references = [
        GridVersionRef(
            id=version.id,
            effective_date=version.effective_date,
            state=version.state.value,
        )
        for version in versions
    ]
    selected_id = select_effective_grid_version(references, on_date, pending_version_id)
    if selected_id is None:
        return None
    return next((version for version in versions if version.id == selected_id), None)


async def resolve_grid_version(
    db: AsyncSession,
    organization_id: int,
    on_date: date,
    pending_version_id: int | None = None,
    building_id: int | None = None,
) -> models.GridVersion | None:
    """Return the version valid on ``on_date`` (or the referenced pending one)."""
    building = await read_building(db, organization_id, building_id)
    versions = await _versions_for_building(db, organization_id, building)
    return _select_version(versions, on_date, pending_version_id)


@steady
async def _blocks_of_version(
    db: AsyncSession, organization_id: int, version_id: int
) -> list[models.Timeslot]:
    result = await db.execute(
        select(models.Timeslot)
        .where(
            models.Timeslot.organization_id == organization_id,
            models.Timeslot.grid_version_id == version_id,
        )
        .order_by(models.Timeslot.day_of_week, models.Timeslot.start_time)
    )
    return list(result.scalars().all())


async def get_version_blocks(
    db: AsyncSession, organization_id: int, version_id: int
) -> tuple[models.Timeslot, ...]:
    """Blocks stored for an explicit version, regardless of its state."""
    return tuple(await _blocks_of_version(db, organization_id, version_id))


@steady
async def unversioned_blocks(db: AsyncSession, organization_id: int) -> list[models.Timeslot]:
    """Legacy blocks without a grid version (they belong to the first building)."""
    result = await db.execute(
        select(models.Timeslot)
        .where(
            models.Timeslot.organization_id == organization_id,
            models.Timeslot.grid_version_id.is_(None),
        )
        .order_by(models.Timeslot.day_of_week, models.Timeslot.start_time)
    )
    return list(result.scalars().all())


async def resolve_grid(
    db: AsyncSession,
    organization_id: int,
    on_date: date,
    pending_version_id: int | None = None,
    building_id: int | None = None,
) -> ResolvedGrid:
    """Resolve the version and its blocks of a building for a date.

    A pending version never falls back to unversioned blocks: only the job that
    references it can use it, and an empty proposal must fail explicitly.
    """
    building = await read_building(db, organization_id, building_id)
    if building is not None and not building.has_own_grid:
        return ResolvedGrid(version=None, blocks=())
    versions = await _versions_for_building(db, organization_id, building)
    version = _select_version(versions, on_date, pending_version_id)
    default_building = building_id is None or await is_first_building(db, organization_id, building)
    if version is not None:
        blocks = await _blocks_of_version(db, organization_id, version.id)
        if not blocks and pending_version_id is None and default_building:
            # ponytail: legacy null-version rows belong to the initial version.
            blocks = await unversioned_blocks(db, organization_id)
        return ResolvedGrid(version=version, blocks=tuple(blocks))
    legacy = await unversioned_blocks(db, organization_id) if default_building else []
    return ResolvedGrid(version=None, blocks=tuple(legacy))


async def _default_effective_date(db: AsyncSession, organization_id: int) -> date:
    start_date = await db.scalar(
        select(models.OrganizationSettings.school_start_date).where(
            models.OrganizationSettings.organization_id == organization_id
        )
    )
    return start_date or date.today()


async def get_active_grid_version(
    db: AsyncSession, organization_id: int, building_id: int | None = None
) -> models.GridVersion | None:
    building = await read_building(db, organization_id, building_id)
    versions = await _versions_for_building(db, organization_id, building)
    actives = [version for version in versions if version.state == models.GridVersionState.ACTIVE]
    if not actives:
        return None
    return max(actives, key=lambda version: (version.effective_date, version.id))


async def active_grid_configuration(
    db: AsyncSession, organization_id: int, building_id: int | None = None
) -> dict:
    """Configuration of the visible grid, from the version or legacy blocks."""
    today = await school_today(db, organization_id)
    resolved = await resolve_grid(db, organization_id, today, building_id=building_id)
    version = resolved.version
    base = {
        "version_id": version.id if version is not None else None,
        "effective_date": version.effective_date if version is not None else None,
        "state": version.state.value if version is not None else None,
    }
    if version is not None and version.configuration_json is not None:
        return {**base, "configuration": version.configuration_json, "source": "VERSION"}
    if resolved.blocks:
        configuration = build_grid_configuration(
            tuple(
                (block.day_of_week, block.start_time, block.end_time) for block in resolved.blocks
            )
        )
        if configuration is not None:
            return {**base, "configuration": configuration, "source": "BLOCKS"}
    return {**base, "configuration": None, "source": "NONE"}


async def week_grid_versions(
    db: AsyncSession,
    organization_id: int,
    from_date: date,
    to_date: date,
    building_id: int | None = None,
) -> dict:
    """Per-date blocks for a week, using the version valid on each date.

    Returns one entry per date plus the first school date whose version differs
    from the previous school date inside the range. Pending versions never
    appear here; only ACTIVE versions (and legacy unversioned blocks).
    """
    if from_date > to_date:
        raise ValueError("O intervalo de datas é inválido.")
    if (to_date - from_date).days > 31:
        raise ValueError("O intervalo não pode exceder 31 dias.")

    building = await read_building(db, organization_id, building_id)
    if building is not None and not building.has_own_grid:
        days = []
        current = from_date
        while current <= to_date:
            days.append(
                {
                    "date": current,
                    "version_id": None,
                    "effective_date": None,
                    "blocks": [],
                }
            )
            current += timedelta(days=1)
        return {"days": days, "transition_date": None}
    versions = await _versions_for_building(db, organization_id, building)
    default_building = await is_first_building(db, organization_id, building)
    references = [
        GridVersionRef(
            id=version.id,
            effective_date=version.effective_date,
            state=version.state.value,
        )
        for version in versions
    ]
    blocks_by_version: dict[int, tuple[models.Timeslot, ...]] = {}
    unversioned: tuple[models.Timeslot, ...] | None = None
    days: list[dict] = []
    last_school_version_id: int | None = None
    transition_date: date | None = None
    current = from_date
    while current <= to_date:
        selected_id = select_effective_grid_version(references, current)
        version = (
            next((item for item in versions if item.id == selected_id), None)
            if selected_id is not None
            else None
        )
        if version is not None:
            if version.id not in blocks_by_version:
                blocks_by_version[version.id] = tuple(
                    await get_version_blocks(db, organization_id, version.id)
                )
            blocks = blocks_by_version[version.id]
        else:
            blocks = ()
        if version is None or not blocks:
            if default_building:
                if unversioned is None:
                    unversioned = tuple(await unversioned_blocks(db, organization_id))
                blocks = unversioned
            else:
                blocks = ()

        if blocks:
            if last_school_version_id is not None and selected_id != last_school_version_id:
                transition_date = transition_date or current
            last_school_version_id = selected_id
        days.append(
            {
                "date": current,
                "version_id": None if version is None else version.id,
                "effective_date": None if version is None else version.effective_date,
                "blocks": [
                    {
                        "id": block.id,
                        "day_of_week": block.day_of_week,
                        "start_time": block.start_time,
                        "end_time": block.end_time,
                    }
                    for block in blocks
                    if block.day_of_week == current.weekday()
                ],
            }
        )
        current += timedelta(days=1)
    return {"days": days, "transition_date": transition_date}


async def ensure_active_grid_version(
    db: AsyncSession,
    organization_id: int,
    effective_date: date | None = None,
    building_id: int | None = None,
) -> models.GridVersion:
    """Return the active version of a building, creating the initial one when absent."""
    building = await resolve_grid_building(db, organization_id, building_id)
    version = await get_active_grid_version(db, organization_id, building_id=building.id)
    if version is not None:
        return version
    version = models.GridVersion(
        organization_id=organization_id,
        building_id=building.id,
        effective_date=effective_date or await _default_effective_date(db, organization_id),
        state=models.GridVersionState.ACTIVE,
        configuration_json=None,
    )
    db.add(version)
    await db.flush()
    return version


def configuration_from_bulk(settings: schemas.TimeslotBulkCreate) -> dict:
    """Build the stored configuration payload for a bulk grid command."""
    return {
        "opening_time": settings.start_time.strftime("%H:%M"),
        "closing_time": settings.end_time.strftime("%H:%M"),
        "slot_duration_minutes": settings.slot_duration_minutes,
        "break_duration_minutes": settings.break_duration_minutes,
        "break_overrides": [
            {
                "after_slot": override.after_slot,
                "duration_minutes": override.duration_minutes,
            }
            for override in settings.break_overrides
        ],
        "days_of_week": sorted(settings.days_of_week),
    }
