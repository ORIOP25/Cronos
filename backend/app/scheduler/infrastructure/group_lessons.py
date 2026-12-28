"""Stored lessons of student groups: one writer and one reader.

A group lesson is never a ``scheduler_lesson_v1`` row: it has no module, no credit,
no log and no debt. Its classes are the classes of the group today; when they were
all deleted the row stays, with no class, because a past lesson is a fact.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.rule_primitives import GroupLesson
from app.scheduler.infrastructure.models import SchedulerGroupLessonV1
from app.scheduler.infrastructure.steady_reads import steady


@dataclass(frozen=True)
class StoredGroupLesson:
    stable_key: str
    group_id: int
    group_name: str
    subject_id: int | None
    teacher_id: int
    teacher_name: str
    room_id: int
    room_name: str
    room_building_id: int | None
    starts_at: datetime
    ends_at: datetime
    classes: tuple[tuple[int, str], ...]  # (id, name), by name

    @property
    def class_ids(self) -> tuple[int, ...]:
        return tuple(sorted(class_id for class_id, _name in self.classes))


def add_group_lessons(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version_id: int,
    lessons: Iterable[GroupLesson],
) -> None:
    """Add the group lessons of a new version. The key identifies a lesson across versions."""
    db.add_all(
        SchedulerGroupLessonV1(
            organization_id=organization_id,
            school_year_id=school_year_id,
            version_id=version_id,
            group_id=lesson.group_id,
            stable_key=(
                f"g{lesson.group_id}-{lesson.period.start_utc.astimezone(UTC):%Y%m%d-%H%M}"
            ),
            teacher_id=lesson.teacher_id,
            room_id=lesson.room_id,
            starts_at=lesson.period.start_utc,
            ends_at=lesson.period.end_utc,
        )
        for lesson in lessons
    )


@steady
async def read_group_lessons(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version_id: int,
    *,
    dates: tuple[date, date, ZoneInfo] | None = None,
    class_id: int | None = None,
    teacher_id: int | None = None,
    room_id: int | None = None,
) -> list[StoredGroupLesson]:
    """Group lessons of a version with their names, in one query, ordered by start.

    ``dates`` is an inclusive range of school dates.
    """
    lesson = SchedulerGroupLessonV1
    member = models.StudentGroupClass
    query = (
        select(
            lesson,
            models.StudentGroup.name,
            models.StudentGroup.subject_id,
            models.Teacher.name,
            models.Room.name,
            models.Room.building_id,
            models.Class.id,
            models.Class.name,
        )
        .join(
            models.StudentGroup,
            and_(
                models.StudentGroup.organization_id == lesson.organization_id,
                models.StudentGroup.id == lesson.group_id,
            ),
        )
        .join(
            models.Teacher,
            and_(
                models.Teacher.organization_id == lesson.organization_id,
                models.Teacher.id == lesson.teacher_id,
            ),
        )
        .join(
            models.Room,
            and_(
                models.Room.organization_id == lesson.organization_id,
                models.Room.id == lesson.room_id,
            ),
        )
        .outerjoin(
            member,
            and_(
                member.organization_id == lesson.organization_id,
                member.group_id == lesson.group_id,
            ),
        )
        .outerjoin(
            models.Class,
            and_(
                models.Class.organization_id == lesson.organization_id,
                models.Class.id == member.class_id,
            ),
        )
        .where(
            lesson.organization_id == organization_id,
            lesson.school_year_id == school_year_id,
            lesson.version_id == version_id,
        )
        .order_by(lesson.starts_at, lesson.id, models.Class.name, models.Class.id)
    )
    if dates is not None:
        first, last, zone = dates
        query = query.where(
            lesson.starts_at >= datetime.combine(first, time.min, zone),
            lesson.starts_at < datetime.combine(last + timedelta(days=1), time.min, zone),
        )
    if teacher_id is not None:
        query = query.where(lesson.teacher_id == teacher_id)
    if room_id is not None:
        query = query.where(lesson.room_id == room_id)
    if class_id is not None:
        query = query.where(
            lesson.group_id.in_(
                select(member.group_id).where(
                    member.organization_id == organization_id, member.class_id == class_id
                )
            )
        )
    found: dict[int, tuple] = {}
    classes: dict[int, list[tuple[int, str]]] = {}
    for row in (await db.execute(query)).all():
        found.setdefault(row[0].id, row)
        members = classes.setdefault(row[0].id, [])
        if row[6] is not None:
            members.append((row[6], row[7]))
    return [
        StoredGroupLesson(
            stable_key=stored.stable_key,
            group_id=stored.group_id,
            group_name=group_name,
            subject_id=subject_id,
            teacher_id=stored.teacher_id,
            teacher_name=teacher_name,
            room_id=stored.room_id,
            room_name=room_name,
            room_building_id=building_id,
            starts_at=stored.starts_at,
            ends_at=stored.ends_at,
            classes=tuple(classes[lesson_id]),
        )
        for lesson_id, (
            stored,
            group_name,
            subject_id,
            teacher_name,
            room_name,
            building_id,
            *_first_class,
        ) in found.items()
    ]


async def load_group_lessons(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    version_id: int | None,
    timezone_name: str,
) -> tuple[GroupLesson, ...]:
    """The group lessons of a version as the engine sees them."""
    if version_id is None:
        return ()
    rows = await read_group_lessons(db, organization_id, school_year_id, version_id)
    if not rows:
        return ()
    buildings = (
        await db.execute(
            select(models.SchoolBuilding.id, models.SchoolBuilding.has_own_grid).where(
                models.SchoolBuilding.organization_id == organization_id
            )
        )
    ).all()
    # As for other lessons: a building only tells periods apart when there is more than one.
    grids = {row.id for row in buildings if row.has_own_grid} if len(buildings) > 1 else set()
    zone = ZoneInfo(timezone_name)
    lessons = []
    for row in rows:
        start, end = row.starts_at.astimezone(zone), row.ends_at.astimezone(zone)
        period = normalize_period(
            start.date(),
            time(start.hour, start.minute),
            time(end.hour, end.minute),
            timezone_name,
            building_id=row.room_building_id if row.room_building_id in grids else None,
        )
        lessons.append(
            GroupLesson(row.group_id, row.teacher_id, row.room_id, period, row.class_ids)
        )
    return tuple(lessons)
