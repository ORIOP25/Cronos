"""Public free rooms link: one secret token per school, read-only, no login.

The token is resolved by a SECURITY DEFINER function before any tenant context
exists. Every later read runs under that school's RLS context.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.core.text import has_nul_byte
from app.db.tenant import set_async_tenant_context
from app.scheduler.domain.calendar import INTERNSHIP_FLOW_EVENT_TYPE
from app.scheduler.domain.free_rooms import closed_hours, free_intervals
from app.scheduler.infrastructure import operations, publication
from app.scheduler.infrastructure.group_lessons import read_group_lessons
from app.scheduler.infrastructure.models import (
    SchedulerLessonLogV1,
    SchedulerLessonV1,
)
from app.services import grid_version_service, school_rule_service

DAY_WINDOW_DAYS = 14
_NATURAL_PARTS = re.compile(r"(\d+)")


class FreeRoomsUnavailable(Exception):
    """Unknown, disabled or replaced link, or a deactivated school."""


class FreeRoomsDayOutside(Exception):
    """The chosen day is not between the school's today and fourteen days ahead."""


async def _school_for(db: AsyncSession, token: str) -> int:
    if has_nul_byte(token):
        raise FreeRoomsUnavailable
    organization_id = await db.scalar(
        text("SELECT app_security.resolve_free_rooms_organization(:token)"),
        {"token": token},
    )
    if organization_id is None:
        raise FreeRoomsUnavailable
    await set_async_tenant_context(db, organization_id)
    return organization_id


def _natural_key(name: str) -> tuple:
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in _NATURAL_PARTS.split(name)
    )


def _local_times(starts_at, ends_at, zone: ZoneInfo) -> tuple[time, time]:
    start = starts_at.astimezone(zone)
    end = ends_at.astimezone(zone)
    return time(start.hour, start.minute), time(end.hour, end.minute)


def _answer(
    school_name: str,
    today: date,
    last_day: date,
    day: date,
    state: str,
    buildings: list[dict] | None = None,
) -> dict:
    return {
        "school_name": school_name,
        "today": today,
        "last_day": last_day,
        "day": day,
        "state": state,
        "buildings": buildings or [],
    }


async def _is_holiday(
    db: AsyncSession, organization_id: int, year: models.SchedulerSchoolYear, day: date
) -> bool:
    events = (
        await db.scalars(
            select(models.SchoolCalendarEvent).where(
                models.SchoolCalendarEvent.organization_id == organization_id,
                models.SchoolCalendarEvent.start_date <= day,
                models.SchoolCalendarEvent.end_date >= day,
                models.SchoolCalendarEvent.applies_to_school_year(year.start_date.year),
            )
        )
    ).all()
    return any(
        str(getattr(event.event_type, "value", event.event_type)) != INTERNSHIP_FLOW_EVENT_TYPE
        for event in events
    )


async def _busy_by_room(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    version_id: int,
    day: date,
) -> tuple[dict[int, list[tuple[time, time]]], set[int]]:
    zone = ZoneInfo(year.timezone)
    busy: dict[int, list[tuple[time, time]]] = defaultdict(list)
    lesson_log = SchedulerLessonLogV1

    lessons = (
        await db.execute(
            select(
                SchedulerLessonV1.room_id,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.ends_at,
                lesson_log.id.label("log_id"),
                lesson_log.decision,
                lesson_log.status,
                lesson_log.withdrawn_at,
            )
            .outerjoin(
                lesson_log,
                and_(
                    lesson_log.organization_id == organization_id,
                    lesson_log.lesson_id == SchedulerLessonV1.id,
                ),
            )
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.school_year_id == year.id,
                SchedulerLessonV1.version_id == version_id,
                SchedulerLessonV1.school_date == day,
            )
        )
    ).all()

    blocks = (
        await db.execute(
            select(
                models.OperationalScheduleBlock.id,
                models.OperationalScheduleBlock.room_id,
                models.OperationalScheduleBlock.source_v1_lesson_log_id,
                models.Timeslot.start_time,
                models.Timeslot.end_time,
            )
            .join(
                models.Timeslot,
                and_(
                    models.Timeslot.organization_id
                    == models.OperationalScheduleBlock.organization_id,
                    models.Timeslot.id == models.OperationalScheduleBlock.timeslot_id,
                ),
            )
            .where(
                models.OperationalScheduleBlock.organization_id == organization_id,
                models.OperationalScheduleBlock.date == day,
                models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
                models.OperationalScheduleBlock.origin_kind == models.OperationalBlockOrigin.V1,
            )
        )
    ).all()
    block_log_ids = {
        block.source_v1_lesson_log_id
        for block in blocks
        if block.source_v1_lesson_log_id is not None
    }
    for block in blocks:
        if block.room_id is not None:
            busy[block.room_id].append((block.start_time, block.end_time))

    for lesson in lessons:
        if lesson.withdrawn_at is not None:
            continue
        if lesson.log_id is not None:
            revoked = lesson.status == "REVOKED"
            if not revoked and lesson.decision == "GAP" and lesson.status == "OCCURRENCE":
                continue
            if not revoked and lesson.decision == "SUBSTITUTED" and lesson.log_id in block_log_ids:
                continue
        busy[lesson.room_id].append(_local_times(lesson.starts_at, lesson.ends_at, zone))

    group_lessons = await read_group_lessons(
        db,
        organization_id,
        year.id,
        version_id,
        dates=(day, day, zone),
    )
    seen_groups: set[str] = set()
    for lesson in group_lessons:
        if lesson.stable_key in seen_groups:
            continue
        seen_groups.add(lesson.stable_key)
        busy[lesson.room_id].append(_local_times(lesson.starts_at, lesson.ends_at, zone))

    rules = school_rule_service.active_rules_from_rows(
        await school_rule_service.load_rule_rows(db, organization_id)
    )
    full_day_closed: set[int] = set()
    for rule in rules:
        rooms, interval = closed_hours(rule, day)
        if not rooms:
            continue
        if interval is None:
            full_day_closed.update(rooms)
            continue
        for room_id in rooms:
            busy[room_id].append(interval)
    return busy, full_day_closed


async def day_free_rooms(db: AsyncSession, token: str, day: date | None) -> dict:
    organization_id = await _school_for(db, token)
    today = await grid_version_service.school_today(db, organization_id)
    last_day = today + timedelta(days=DAY_WINDOW_DAYS)
    requested = day or today
    if requested < today or requested > last_day:
        raise FreeRoomsDayOutside

    school_name = await db.scalar(
        select(models.Organization.name).where(models.Organization.id == organization_id)
    )
    year, version = await operations.active_year_and_version(db, organization_id)
    if (
        year is None
        or requested < year.start_date
        or requested > year.hard_end_date
        or await _is_holiday(db, organization_id, year, requested)
    ):
        return _answer(school_name, today, last_day, requested, "NO_LESSONS")

    buildings = list(
        (
            await db.scalars(
                select(models.SchoolBuilding)
                .where(
                    models.SchoolBuilding.organization_id == organization_id,
                    models.SchoolBuilding.has_own_grid.is_(True),
                )
                .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
            )
        ).all()
    )
    blocks_by_building: dict[int, list[tuple[time, time]]] = {}
    for building in buildings:
        resolved = await grid_version_service.resolve_grid(
            db, organization_id, requested, building_id=building.id
        )
        blocks_by_building[building.id] = sorted(
            (block.start_time, block.end_time)
            for block in resolved.blocks
            if block.day_of_week == requested.weekday()
        )
    if not any(blocks_by_building.values()):
        return _answer(school_name, today, last_day, requested, "NO_LESSONS")
    if version is None:
        return _answer(school_name, today, last_day, requested, "NO_SCHEDULE")
    visible = await publication.visible_until(db, organization_id)
    if visible.enabled and not visible.includes(requested):
        return _answer(school_name, today, last_day, requested, "UNPUBLISHED")

    building_ids = [building.id for building in buildings]
    room_rows = (
        await db.execute(
            select(
                models.Room.id,
                models.Room.name,
                models.Room.capacity,
                models.Room.computers,
                models.Room.building_id,
            ).where(
                models.Room.organization_id == organization_id,
                models.Room.building_id.in_(building_ids),
                models.Room.is_archived.is_(False),
            )
        )
    ).all()
    rooms_by_building: dict[int, list] = defaultdict(list)
    for room in room_rows:
        rooms_by_building[room.building_id].append(room)

    busy, full_day_closed = await _busy_by_room(db, organization_id, year, version.id, requested)

    buildings_out: list[dict] = []
    for building in buildings:
        rooms_out: list[dict] = []
        rooms = sorted(
            rooms_by_building.get(building.id, ()),
            key=lambda room: (_natural_key(room.name), room.id),
        )
        for room in rooms:
            if room.id in full_day_closed:
                continue
            free = free_intervals(blocks_by_building[building.id], busy.get(room.id, ()))
            if not free:
                continue
            rooms_out.append(
                {
                    "name": room.name,
                    "capacity": room.capacity,
                    "computers": room.computers,
                    "free": [
                        {
                            "start_time": start.strftime("%H:%M"),
                            "end_time": end.strftime("%H:%M"),
                        }
                        for start, end in free
                    ],
                }
            )
        if rooms_out:
            buildings_out.append({"name": building.name, "rooms": rooms_out})
    return _answer(school_name, today, last_day, requested, "OPEN", buildings_out)
