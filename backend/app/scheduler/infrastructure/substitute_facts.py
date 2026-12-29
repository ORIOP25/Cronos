"""Reads for substitute judgment, loaded once for every candidate (Phase 5 S2).

The school facts do not change with the lesson or the week. The lesson facts
hold one week, one lesson and its candidates; a caller refreshes them after a
lesson is decided by calling ``load_lesson_facts`` again with the same school
facts.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from zoneinfo import ZoneInfo

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.scheduler.domain.calendar import (
    INTERNSHIP_FLOW_EVENT_TYPE,
    Period,
    event_dates,
    grid_dates,
    normalize_period,
    protected_grid_dates,
)
from app.scheduler.domain.candidate import (
    ClassBuildingDayRule,
    LunchRule,
    building_of_class_on,
)
from app.scheduler.domain.demand import joint_progress, progress_after
from app.scheduler.domain.grid_versions import GridVersionRef, select_effective_grid_version
from app.scheduler.domain.planned_credit import HandSetHours
from app.scheduler.domain.projection import FutureLesson, ModuleRequirement
from app.scheduler.domain.role_capacity import (
    DEFAULT_ROLE_MARGIN_PERCENT,
    DEFAULT_ROLE_WEEKS_PER_YEAR,
    TeacherRole,
    iso_week_of,
)
from app.scheduler.domain.rule_primitives import ClassHourRules
from app.scheduler.domain.school_rules import RuleKind, SchoolRule, TargetKind
from app.scheduler.domain.substitution import (
    AssignmentFact,
    GroupLessonFact,
    LessonFact,
    RoomFact,
    SubjectFact,
    SubstituteWeekFacts,
    TeacherFact,
    WeekGridBlock,
)
from app.scheduler.infrastructure import publication
from app.scheduler.infrastructure.group_lessons import read_group_lessons
from app.scheduler.infrastructure.models import (
    LESSON_TEACHER_ID,
    CurricularAssignment,
    SchedulerLessonLogV1,
    SchedulerLessonSliceV1,
    SchedulerLessonV1,
    SchedulerVersionUnplacedV1,
    SchedulerVersionV1,
)
from app.scheduler.infrastructure.operations import substitution_left_to_add
from app.scheduler.infrastructure.progress import (
    load_hand_set_hours,
    load_open_debt,
    load_planning_requirements,
)
from app.scheduler.infrastructure.rule_translation import (
    LessonScope,
    RuleScope,
    load_class_hour_rules,
    load_school_rules,
    load_target_directory,
    translate_rules,
)
from app.scheduler.infrastructure.snapshot import (
    lesson_not_taught,
    load_block_shapes,
    load_shared_room_ids,
    stability_window,
)
from app.scheduler.infrastructure.steady_reads import steady

_ROOM_RULE_KINDS = frozenset(
    {
        RuleKind.ROOM_REQUIRED,
        RuleKind.ROOM_PREFERRED,
        RuleKind.ROOM_RESERVED,
        RuleKind.ROOM_FORBIDDEN,
        RuleKind.ROOM_EXCEPTION,
    }
)


@dataclass(frozen=True)
class TimeslotFact:
    id: int
    grid_version_id: int | None
    day_of_week: int
    start_time: time
    end_time: time


@dataclass(frozen=True)
class SchoolFacts:
    """Facts that no decision of a lesson and no week changes."""

    buildings: tuple[int, ...]
    building_has_own_grid: Mapping[int, bool]
    grid_references_by_building: Mapping[int, tuple[GridVersionRef, ...]]
    grid_version_ids: frozenset[int]
    timeslots: tuple[TimeslotFact, ...]
    weeks_per_year: int
    margin_percent: int
    lunch_minimum: int | None
    travel_minutes: int
    lunch_rule: LunchRule | None
    role_rows_by_teacher: Mapping[int, tuple[TeacherRole, ...]]
    slot_templates_by_teacher: Mapping[int, tuple[tuple[int, int, time, time], ...]]
    availability_by_teacher: Mapping[int, Mapping[tuple[int, int], int]]
    lunch_preferences_by_teacher: Mapping[int, Mapping[tuple[int, int], time]]
    class_building_ids: Mapping[int, int]
    class_sizes: Mapping[int, int]
    class_courses: Mapping[int, int]
    class_home_rooms: Mapping[int, int]
    class_building_days: tuple[ClassBuildingDayRule, ...]
    class_building_days_by_id: tuple[ClassBuildingDayRule, ...]
    rooms: tuple[RoomFact, ...]
    room_building_ids: Mapping[int, int | None]
    room_courses: Mapping[int, frozenset[int]]
    normal_room_types: frozenset[int]
    school_rules: tuple[SchoolRule, ...]
    room_rules: tuple[SchoolRule, ...]
    rule_names: Mapping[tuple[TargetKind, int], str]
    shared_room_ids: frozenset[int]
    has_buildings: bool
    timeslot_keys: Mapping[int, tuple[int | None, time, time]]
    timeslot_by_key: Mapping[tuple[int | None, int, time, time], int]
    class_hours: ClassHourRules | None = None


@dataclass(frozen=True)
class DayLessonFact:
    period: Period
    room_building_id: int | None


@dataclass(frozen=True)
class ActiveBlockFact:
    teacher_id: int
    class_id: int
    timeslot_id: int
    room_id: int
    source_log_id: int | None
    start_time: time
    end_time: time
    room_building_id: int | None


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


@dataclass(frozen=True)
class SubstituteLesson:
    """The replaced lesson as a value, with the fields the decisions read."""

    id: int
    stable_key: str
    credit_minutes: int
    fact: LessonFact

    @property
    def school_date(self) -> date:
        return self.fact.school_date

    @property
    def starts_at(self):
        return self.fact.starts_at

    @property
    def ends_at(self):
        return self.fact.ends_at

    @property
    def start_local(self) -> time:
        return self.fact.start_local

    @property
    def end_local(self) -> time:
        return self.fact.end_local

    @property
    def room_id(self) -> int:
        return self.fact.room_id


@dataclass(frozen=True)
class LessonFacts:
    """The week, the lesson and the candidates of one substitute lookup."""

    item: Mapping
    school: SchoolFacts
    lesson: SubstituteLesson | None
    class_ids: tuple[int, ...]
    teachers: Mapping[int, TeacherFact]
    subjects: Mapping[int, SubjectFact]
    assignments: Mapping[tuple[int, int], tuple[AssignmentFact, ...]]
    planning: Mapping[int, tuple[ModuleRequirement, ...]]
    executed: Mapping[int, Mapping[int, int]]
    progress: Mapping[int, Mapping[int, int]]
    # The progress once the lessons that the next generation cannot move are given too.
    booked_progress: Mapping[int, Mapping[int, int]]
    hand_set: HandSetHours
    earlier_lessons: Mapping[int, tuple[FutureLesson, ...]]
    lesson_future: FutureLesson | None
    joint_group_containing: Mapping[tuple[int, int], int | None]
    joint_group_for_classes: Mapping[tuple[int, tuple[int, ...]], int | None]
    joint_modules: Mapping[int, frozenset[int]]
    day_lessons: Mapping[int, tuple[DayLessonFact, ...]]
    active_blocks: tuple[ActiveBlockFact, ...]
    week: SubstituteWeekFacts | None
    missing_minutes_by_subject: Mapping[int, int]


async def load_class_candidates(
    db: AsyncSession, organization_id: int, school_year_id: int, item: Mapping
) -> tuple:
    """The substitute candidates of the item's class, in the existing query order."""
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
                CurricularAssignment.school_year_id == school_year_id,
                CurricularAssignment.class_id == item["class_id"],
                CurricularAssignment.teacher_id != item["planned_teacher_id"],
            )
        )
    ).all()
    return tuple(rows)


async def load_school_facts(db: AsyncSession, organization_id: int) -> SchoolFacts:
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
    if settings is None:
        travel_minutes = 30
        lunch_rule = None
    else:
        travel_minutes = 30 if settings.travel_minutes is None else int(settings.travel_minutes)
        if (
            settings.lunch_window_start is None
            or settings.lunch_window_end is None
            or settings.lunch_min_duration_minutes is None
        ):
            lunch_rule = None
        else:
            try:
                lunch_rule = LunchRule(
                    settings.lunch_window_start,
                    settings.lunch_window_end,
                    settings.lunch_min_duration_minutes,
                )
            except ValueError:
                lunch_rule = None

    references_by_building: dict[int, list[GridVersionRef]] = defaultdict(list)
    version_ids: set[int] = set()
    for row in grid_versions:
        version_ids.add(row.id)
        if row.building_id is not None:
            references_by_building[row.building_id].append(
                GridVersionRef(
                    id=row.id,
                    effective_date=row.effective_date,
                    state=row.state.value,
                )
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
                models.Availability.score,
            ).where(models.Availability.organization_id == organization_id)
        )
    ).all()
    availability_by_teacher: dict[int, dict[tuple[int, int], int]] = defaultdict(dict)
    for teacher_id, week, timeslot_id, score in availability_rows:
        availability_by_teacher[teacher_id][(week, timeslot_id)] = score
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
        RoomFact(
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
    class_building_rows = (
        await db.scalars(
            select(models.ClassBuildingDay)
            .where(models.ClassBuildingDay.organization_id == organization_id)
            .order_by(models.ClassBuildingDay.id)
        )
    ).all()
    class_building_days_by_id = tuple(
        ClassBuildingDayRule(
            row.class_id, row.weekday, row.building_id, row.valid_from, row.valid_until
        )
        for row in class_building_rows
    )
    ordered_days = sorted(
        class_building_rows,
        key=lambda row: (
            row.class_id,
            row.weekday,
            row.building_id,
            row.valid_from or date.min,
            row.id,
        ),
    )
    class_building_days = tuple(
        ClassBuildingDayRule(
            row.class_id, row.weekday, row.building_id, row.valid_from, row.valid_until
        )
        for row in ordered_days
    )
    building_ids = tuple(row.id for row in buildings)
    building_has_own_grid = {row.id: row.has_own_grid for row in buildings}
    has_buildings = len(building_ids) > 1
    class_hours = await load_class_hour_rules(db, organization_id, has_buildings=has_buildings)
    timeslot_facts = tuple(
        TimeslotFact(
            slot.id,
            slot.grid_version_id,
            slot.day_of_week,
            slot.start_time,
            slot.end_time,
        )
        for slot in timeslots
    )
    return SchoolFacts(
        buildings=building_ids,
        building_has_own_grid=building_has_own_grid,
        grid_references_by_building={
            building_id: tuple(rows) for building_id, rows in references_by_building.items()
        },
        grid_version_ids=frozenset(version_ids),
        timeslots=timeslot_facts,
        weeks_per_year=weeks_per_year,
        margin_percent=margin_percent,
        lunch_minimum=lunch_minimum,
        travel_minutes=travel_minutes,
        lunch_rule=lunch_rule,
        role_rows_by_teacher={
            teacher_id: tuple(rows) for teacher_id, rows in role_rows_by_teacher.items()
        },
        slot_templates_by_teacher={
            teacher_id: tuple(rows) for teacher_id, rows in slot_templates_by_teacher.items()
        },
        availability_by_teacher={
            teacher_id: dict(rows) for teacher_id, rows in availability_by_teacher.items()
        },
        lunch_preferences_by_teacher={
            teacher_id: dict(rows) for teacher_id, rows in lunch_preferences_by_teacher.items()
        },
        class_building_ids=class_building_ids,
        class_sizes=class_sizes,
        class_courses=class_courses,
        class_home_rooms=class_home_rooms,
        class_building_days=class_building_days,
        class_building_days_by_id=class_building_days_by_id,
        rooms=rooms,
        room_building_ids={room.id: room.building_id for room in rooms},
        room_courses=room_courses,
        normal_room_types=normal_room_types,
        school_rules=school_rules,
        room_rules=room_rules,
        rule_names=rule_names,
        shared_room_ids=await load_shared_room_ids(db, organization_id),
        has_buildings=has_buildings,
        timeslot_keys={
            slot.id: (slot.grid_version_id, slot.start_time, slot.end_time) for slot in timeslots
        },
        timeslot_by_key={
            (slot.grid_version_id, slot.day_of_week, slot.start_time, slot.end_time): slot.id
            for slot in timeslots
        },
        class_hours=class_hours,
    )


@steady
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


@steady
async def _week_meetings(
    db: AsyncSession, organization_id: int, monday: date, sunday: date
) -> tuple[tuple[date, time, time, int | None, str, frozenset[int]], ...]:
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
    return tuple(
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


async def _planned_substitutions(
    db: AsyncSession,
    organization_id: int,
    assignment_ids: Sequence[int],
    replaced_key: str,
    zone: ZoneInfo,
    hand_set: HandSetHours,
) -> dict[int, list[FutureLesson]]:
    """Substitutions that each assignment still has to give, except those of one lesson.

    The next generation takes their hours from the assignment, so they are not free here.
    One that the hours written by hand already hold takes no more.
    """
    if not assignment_ids:
        return {}
    block = models.OperationalScheduleBlock
    rows = await db.execute(
        select(
            block,
            SchedulerLessonV1.id,
            SchedulerLessonV1.school_date,
            SchedulerLessonV1.starts_at,
            SchedulerLessonV1.ends_at,
            SchedulerLessonV1.credit_minutes,
        )
        .join(
            SchedulerLessonLogV1,
            and_(
                SchedulerLessonLogV1.organization_id == block.organization_id,
                SchedulerLessonLogV1.id == block.source_v1_lesson_log_id,
            ),
        )
        .join(
            SchedulerLessonV1,
            and_(
                SchedulerLessonV1.organization_id == SchedulerLessonLogV1.organization_id,
                SchedulerLessonV1.id == SchedulerLessonLogV1.lesson_id,
            ),
        )
        .where(
            block.organization_id == organization_id,
            block.substitute_curricular_assignment_id.in_(sorted(set(assignment_ids))),
            block.status == models.OperationalBlockStatus.ACTIVE,
            block.execution_status != models.OperationalBlockExecutionStatus.COMPLETED,
            SchedulerLessonV1.credit_minutes > 0,
            SchedulerLessonV1.stable_key != replaced_key,
        )
    )
    planned: dict[int, list[FutureLesson]] = defaultdict(list)
    for row, lesson_id, school_date, starts_at, ends_at, credit_minutes in rows:
        if substitution_left_to_add(hand_set, row, (), ends_at) == ():
            continue
        start_local = starts_at.astimezone(zone)
        planned[row.substitute_curricular_assignment_id].append(
            FutureLesson(
                lesson_id,
                school_date,
                start_local.hour * 60 + start_local.minute,
                int((ends_at - starts_at).total_seconds() // 60),
                credit_minutes,
            )
        )
    return dict(planned)


async def _booked_minutes(
    db: AsyncSession,
    organization_id: int,
    context: tuple[models.SchedulerSchoolYear, SchedulerVersionV1, ZoneInfo],
    school_facts: SchoolFacts,
    replaced_key: str,
    class_by_assignment: Mapping[int, int],
    now_utc: datetime,
    hand_set: HandSetHours,
    *,
    joint: bool,
) -> dict[int, int]:
    """Minutes of the published lessons that the next generation cannot take away.

    They are the lessons already given that nobody logged and those of the protected days.
    A lesson that gives one class its missed joint hours takes none of a ``joint`` lesson.
    """
    year, version, zone = context
    if not class_by_assignment:
        return {}
    today = now_utc.astimezone(zone).date()
    weekdays = {row.day_of_week for row in school_facts.timeslots}
    base = max(year.start_date, today)
    days = (
        grid_dates(base, year.hard_end_date, weekdays)
        if weekdays and base <= year.hard_end_date
        else ()
    )
    window = protected_grid_dates(days, today, await stability_window(db, organization_id))
    published = (
        await publication.published_dates(db, organization_id, days) if days else frozenset()
    )
    protected = frozenset(window) | published
    logged = (
        select(SchedulerLessonLogV1.id)
        .where(
            SchedulerLessonLogV1.organization_id == organization_id,
            or_(
                SchedulerLessonLogV1.status.in_(("COMPLETED", "OCCURRENCE")),
                SchedulerLessonLogV1.withdrawn_at.is_not(None),
            ),
            or_(
                SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.id,
                SchedulerLessonLogV1.lesson_id == SchedulerLessonV1.source_lesson_id,
            ),
        )
        .exists()
    )
    rows = (
        await db.execute(
            select(
                SchedulerLessonV1.assignment_id,
                SchedulerLessonV1.credit_minutes,
                SchedulerLessonV1.ends_at,
                SchedulerLessonV1.stable_key,
                func.array_agg(SchedulerLessonSliceV1.module_id),
            )
            .outerjoin(
                SchedulerLessonSliceV1, SchedulerLessonSliceV1.lesson_id == SchedulerLessonV1.id
            )
            .where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.version_id == version.id,
                SchedulerLessonV1.assignment_id.in_(class_by_assignment),
                SchedulerLessonV1.stable_key != replaced_key,
                or_(
                    SchedulerLessonV1.starts_at <= now_utc,
                    SchedulerLessonV1.school_date.in_(tuple(sorted(protected))),
                ),
                ~logged,
                *(
                    [~func.coalesce(SchedulerLessonV1.teaching_unit_key, "").startswith("D:")]
                    if joint
                    else []
                ),
            )
            .group_by(SchedulerLessonV1.id)
        )
    ).all()
    booked: dict[int, int] = defaultdict(int)
    for assignment_id, credit_minutes, ends_at, stable_key, module_ids in rows:
        class_id = class_by_assignment[assignment_id]
        if hand_set.left_to_add(class_id, module_ids, ends_at, stable_key) != ():
            booked[assignment_id] += credit_minutes
    return booked


async def load_earlier_lessons(
    db: AsyncSession,
    organization_id: int,
    version_id: int,
    assignment_ids: Sequence[int],
    lesson,
    zone: ZoneInfo,
    hand_set: HandSetHours,
    *,
    joint: bool,
) -> dict[int, tuple[FutureLesson, ...]]:
    """Lessons and planned substitutions of many assignments before the replaced lesson.

    Only the ones not yet executed. A ``joint`` lesson goes on after the most advanced
    class, so the lessons that give one class its missed joint hours do not move it.
    """
    if not version_id or not assignment_ids:
        return {}
    rows = (
        await db.execute(
            select(
                SchedulerLessonV1.assignment_id,
                SchedulerLessonV1.id,
                SchedulerLessonV1.source_lesson_id,
                SchedulerLessonV1.school_date,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.ends_at,
                SchedulerLessonV1.credit_minutes,
            ).where(
                SchedulerLessonV1.organization_id == organization_id,
                SchedulerLessonV1.version_id == version_id,
                SchedulerLessonV1.assignment_id.in_(sorted(set(assignment_ids))),
                or_(
                    SchedulerLessonV1.school_date < lesson.school_date,
                    and_(
                        SchedulerLessonV1.school_date == lesson.school_date,
                        SchedulerLessonV1.starts_at < lesson.starts_at,
                    ),
                ),
                *([~SchedulerLessonV1.teaching_unit_key.startswith("D:")] if joint else []),
            )
        )
    ).all()
    lineage = {row.id for row in rows} | {
        row.source_lesson_id for row in rows if row.source_lesson_id is not None
    }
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
    replaced_start = lesson.starts_at.astimezone(zone)
    replaced_at = (lesson.school_date, replaced_start.hour * 60 + replaced_start.minute)
    earlier: dict[int, list[FutureLesson]] = defaultdict(list)
    planned = await _planned_substitutions(
        db, organization_id, assignment_ids, lesson.stable_key, zone, hand_set
    )
    for assignment_id, substitutions in planned.items():
        earlier[assignment_id].extend(
            row for row in substitutions if (row.school_date, row.start_minute) < replaced_at
        )
    for (
        assignment_id,
        lesson_id,
        source_lesson_id,
        school_date,
        starts_at,
        ends_at,
        credit_minutes,
    ) in rows:
        if lesson_id in settled or (source_lesson_id is not None and source_lesson_id in settled):
            continue
        if credit_minutes <= 0:
            continue
        start_local = starts_at.astimezone(zone)
        earlier[assignment_id].append(
            FutureLesson(
                lesson_id,
                school_date,
                start_local.hour * 60 + start_local.minute,
                int((ends_at - starts_at).total_seconds() // 60),
                credit_minutes,
            )
        )
    return {assignment_id: tuple(values) for assignment_id, values in earlier.items()}


async def load_lesson_facts(
    db: AsyncSession,
    organization_id: int,
    context: tuple[models.SchedulerSchoolYear, SchedulerVersionV1, ZoneInfo],
    school_facts: SchoolFacts,
    lesson: SchedulerLessonV1 | None,
    item: Mapping,
    candidates: Sequence[tuple[int, int]],
    *,
    now_utc: datetime | None = None,
) -> LessonFacts:
    """The week, the lesson and the candidates.

    After a lesson is decided, a caller refreshes the facts by calling only
    this function again with the same ``school_facts``.
    """
    if lesson is None:
        return LessonFacts(
            item=item,
            school=school_facts,
            lesson=None,
            class_ids=(item["class_id"],),
            teachers={},
            subjects={},
            assignments={},
            planning={},
            executed={},
            progress={},
            booked_progress={},
            hand_set=HandSetHours(),
            earlier_lessons={},
            lesson_future=None,
            joint_group_containing={},
            joint_group_for_classes={},
            joint_modules={},
            day_lessons={},
            active_blocks=(),
            week=None,
            missing_minutes_by_subject={},
        )
    year, version, zone = context
    iso_year, iso_week = iso_week_of(lesson.school_date)
    monday = date.fromisocalendar(iso_year, iso_week, 1)
    sunday = monday + timedelta(days=6)
    timeslots = school_facts.timeslots
    buildings = school_facts.buildings
    start = lesson.starts_at.astimezone(zone)
    end = lesson.ends_at.astimezone(zone)
    lesson_value = SubstituteLesson(
        lesson.id,
        lesson.stable_key,
        lesson.credit_minutes,
        LessonFact(
            lesson.school_date,
            lesson.starts_at,
            lesson.ends_at,
            time(start.hour, start.minute),
            time(end.hour, end.minute),
            lesson.room_id,
        ),
    )

    def active_version(building_id: int, day: date) -> int | None:
        selected_id = select_effective_grid_version(
            school_facts.grid_references_by_building.get(building_id, ()), day
        )
        if selected_id is None or selected_id not in school_facts.grid_version_ids:
            return None
        return selected_id

    slots_by_version: dict[int, list[TimeslotFact]] = defaultdict(list)
    for slot in timeslots:
        if slot.grid_version_id is not None:
            slots_by_version[slot.grid_version_id].append(slot)
    legacy_slots = [slot for slot in timeslots if slot.grid_version_id is None]

    def blocks_for_day(day: date) -> tuple[WeekGridBlock, ...]:
        chosen: list[tuple[TimeslotFact, int | None]] = []
        if len(buildings) <= 1:
            building_id = buildings[0] if buildings else None
            version_id = active_version(building_id, day) if building_id is not None else None
            version_slots = slots_by_version.get(version_id, []) if version_id is not None else []
            for slot in version_slots or legacy_slots:
                chosen.append((slot, None))
        else:
            for index, building_id in enumerate(buildings):
                if not school_facts.building_has_own_grid[building_id]:
                    continue
                version_id = active_version(building_id, day)
                version_slots = (
                    slots_by_version.get(version_id, []) if version_id is not None else []
                )
                if not version_slots and index == 0:
                    version_slots = legacy_slots
                chosen.extend((slot, building_id) for slot in version_slots)
        return tuple(
            WeekGridBlock(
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
    meetings = await _week_meetings(db, organization_id, monday, sunday)
    joint_member_rows = (
        await db.execute(
            select(
                SchedulerLessonV1.id,
                models.Class.id,
                SchedulerLessonLogV1.id,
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
                SchedulerLessonV1.school_year_id == year.id,
                SchedulerLessonV1.version_id == version.id,
                SchedulerLessonV1.stable_key == lesson.stable_key,
            )
            .order_by(SchedulerLessonV1.id)
        )
    ).all()
    joint_member_log_ids = tuple(row[2] for row in joint_member_rows if row[2] is not None)
    joint_member_class_ids = tuple(sorted({row[1] for row in joint_member_rows}))
    class_ids = joint_member_class_ids or (item["class_id"],)
    teacher_ids = sorted({teacher_id for teacher_id, _subject_id in candidates})
    candidate_subject_ids = sorted({subject_id for _teacher_id, subject_id in candidates})
    teacher_facts: dict[int, TeacherFact] = {}
    if teacher_ids:
        teacher_rows = (
            await db.execute(
                select(
                    models.Teacher.id,
                    models.Teacher.availability_submitted,
                    models.Teacher.availability_alternation_start,
                    models.Teacher.lunch_required,
                ).where(
                    models.Teacher.organization_id == organization_id,
                    models.Teacher.id.in_(teacher_ids),
                )
            )
        ).all()
        teacher_facts = {
            row.id: TeacherFact(
                row.id,
                row.availability_submitted,
                row.availability_alternation_start,
                row.lunch_required,
            )
            for row in teacher_rows
        }
    subject_facts: dict[int, SubjectFact] = {}
    if candidate_subject_ids:
        subject_rows = (
            await db.execute(
                select(
                    models.Subject.id,
                    models.Subject.room_type_id,
                    models.Subject.is_technological,
                    models.Subject.requires_computers,
                ).where(
                    models.Subject.organization_id == organization_id,
                    models.Subject.id.in_(candidate_subject_ids),
                )
            )
        ).all()
        subject_facts = {
            row.id: SubjectFact(
                row.id, row.room_type_id, row.is_technological, row.requires_computers
            )
            for row in subject_rows
        }
    assignment_facts: dict[tuple[int, int], tuple[AssignmentFact, ...]] = {}
    if candidates:
        scope_class_ids = sorted({*class_ids, item["class_id"]})
        pair_set = set(candidates)
        assignment_rows = (
            await db.execute(
                select(
                    CurricularAssignment.id,
                    CurricularAssignment.class_id,
                    CurricularAssignment.teacher_id,
                    CurricularAssignment.subject_id,
                )
                .where(
                    CurricularAssignment.organization_id == organization_id,
                    CurricularAssignment.school_year_id == year.id,
                    CurricularAssignment.class_id.in_(scope_class_ids),
                    CurricularAssignment.teacher_id.in_(teacher_ids),
                    CurricularAssignment.subject_id.in_(candidate_subject_ids),
                )
                .order_by(CurricularAssignment.id)
            )
        ).all()
        grouped_assignments: dict[tuple[int, int], list[AssignmentFact]] = defaultdict(list)
        for assignment_id, assignment_class_id, teacher_id, subject_id in assignment_rows:
            if (teacher_id, subject_id) in pair_set:
                grouped_assignments[(teacher_id, subject_id)].append(
                    AssignmentFact(assignment_id, assignment_class_id)
                )
        assignment_facts = {pair: tuple(rows) for pair, rows in grouped_assignments.items()}
    all_assignment_ids = sorted({row.id for rows in assignment_facts.values() for row in rows})
    if all_assignment_ids:
        planning, executed = await load_planning_requirements(
            db, organization_id, all_assignment_ids
        )
    else:
        planning, executed = {}, {}
    joint_group_containing: dict[tuple[int, int], int | None] = {}
    joint_group_for_classes: dict[tuple[int, tuple[int, ...]], int | None] = {}
    joint_modules: dict[int, frozenset[int]] = {}
    if candidate_subject_ids:
        scope_class_ids = sorted({*class_ids, item["class_id"]})
        link_rows = (
            await db.execute(
                select(
                    models.ClassSubjectLink.id,
                    models.ClassSubjectLink.class_id,
                    models.ClassSubjectLink.subject_id,
                )
                .join(
                    models.Class,
                    and_(
                        models.Class.organization_id == organization_id,
                        models.Class.id == models.ClassSubjectLink.class_id,
                    ),
                )
                .where(
                    models.ClassSubjectLink.organization_id == organization_id,
                    models.ClassSubjectLink.subject_id.in_(candidate_subject_ids),
                    models.ClassSubjectLink.class_id.in_(scope_class_ids),
                    models.ClassSubjectLink.grade_level == models.Class.grade_level,
                )
            )
        ).all()
        links_by_subject: dict[int, dict[int, int]] = defaultdict(dict)
        for link_id, link_class_id, subject_id in link_rows:
            links_by_subject[subject_id][link_id] = link_class_id
        all_link_ids = sorted({link_id for links in links_by_subject.values() for link_id in links})
        member_rows = (
            (
                await db.execute(
                    select(
                        models.joint_lesson_group_member.c.group_id,
                        models.joint_lesson_group_member.c.class_subject_link_id,
                    )
                    .where(
                        models.joint_lesson_group_member.c.organization_id == organization_id,
                        models.joint_lesson_group_member.c.class_subject_link_id.in_(all_link_ids),
                    )
                    .order_by(models.joint_lesson_group_member.c.group_id)
                )
            ).all()
            if all_link_ids
            else []
        )
        group_ids = sorted({group_id for group_id, _link_id in member_rows})
        group_subjects: dict[int, int] = {}
        if group_ids:
            group_rows = (
                await db.execute(
                    select(models.JointLessonGroup.id, models.JointLessonGroup.subject_id).where(
                        models.JointLessonGroup.organization_id == organization_id,
                        models.JointLessonGroup.id.in_(group_ids),
                    )
                )
            ).all()
            group_subjects = {row.id: row.subject_id for row in group_rows}
        group_modules: dict[int, set[int]] = defaultdict(set)
        if group_ids:
            module_rows = (
                await db.execute(
                    select(
                        models.joint_lesson_group_module.c.group_id,
                        models.joint_lesson_group_module.c.module_id,
                    ).where(
                        models.joint_lesson_group_module.c.organization_id == organization_id,
                        models.joint_lesson_group_module.c.group_id.in_(group_ids),
                    )
                )
            ).all()
            for group_id, module_id in module_rows:
                group_modules[group_id].add(module_id)
        joint_modules = {
            group_id: frozenset(group_modules.get(group_id, ())) for group_id in group_ids
        }
        for subject_id in candidate_subject_ids:
            links = links_by_subject.get(subject_id, {})
            class_links = {
                link_id: link_class_id
                for link_id, link_class_id in links.items()
                if link_class_id == item["class_id"]
            }
            containing = None
            if class_links:
                for group_id, link_id in member_rows:
                    if link_id in class_links and group_subjects.get(group_id) == subject_id:
                        containing = group_id
                        break
            joint_group_containing[(subject_id, item["class_id"])] = containing
            target = set(class_ids)
            member_links = {
                link_id: link_class_id
                for link_id, link_class_id in links.items()
                if link_class_id in target
            }
            classes_by_group: dict[int, set[int]] = {}
            if member_links:
                for group_id, link_id in member_rows:
                    if link_id in member_links:
                        classes_by_group.setdefault(group_id, set()).add(member_links[link_id])
            exact = None
            for group_id, classes in classes_by_group.items():
                if classes == target and group_subjects.get(group_id) == subject_id:
                    exact = group_id
                    break
            joint_group_for_classes[(subject_id, tuple(class_ids))] = exact
    lesson_future = FutureLesson(
        lesson.id,
        lesson.school_date,
        lesson_value.fact.start_local.hour * 60 + lesson_value.fact.start_local.minute,
        int((lesson.ends_at - lesson.starts_at).total_seconds() // 60),
        lesson.credit_minutes,
    )
    if len(class_ids) > 1:
        # A joint lesson goes on after the most advanced class, never into a gap of one class.
        executed = dict(executed)
        for (_teacher_id, subject_id), rows in assignment_facts.items():
            group_id = joint_group_for_classes.get((subject_id, tuple(class_ids)))
            members = [row.id for row in rows if row.class_id in class_ids]
            ahead = joint_progress(
                [executed.get(member, {}) for member in members],
                joint_modules.get(group_id, frozenset()),
            )
            for member in members:
                executed[member] = {**executed.get(member, {}), **ahead}
    class_by_assignment = {
        row.id: row.class_id for rows in assignment_facts.values() for row in rows
    }
    hand_set = await load_hand_set_hours(
        db, organization_id, year.id, set(class_by_assignment.values())
    )
    planned = await _planned_substitutions(
        db, organization_id, all_assignment_ids, lesson.stable_key, zone, hand_set
    )
    progress = {
        assignment_id: progress_after(
            modules,
            executed.get(assignment_id, {}),
            sum(row.credit_minutes for row in planned.get(assignment_id, ())),
        )
        for assignment_id, modules in planning.items()
    }
    booked = await _booked_minutes(
        db,
        organization_id,
        context,
        school_facts,
        lesson.stable_key,
        class_by_assignment,
        now_utc or datetime.now(UTC),
        hand_set,
        joint=len(class_ids) > 1,
    )
    booked_progress = {
        assignment_id: progress_after(
            modules, progress[assignment_id], booked.get(assignment_id, 0)
        )
        for assignment_id, modules in planning.items()
    }
    earlier_lessons: dict[int, tuple[FutureLesson, ...]] = {}
    if all_assignment_ids and any(
        rule.kind is RuleKind.NO_LESSONS and rule.ids(TargetKind.MODULE)
        for rule in school_facts.school_rules
    ):
        earlier_lessons = await load_earlier_lessons(
            db,
            organization_id,
            version.id,
            all_assignment_ids,
            lesson,
            zone,
            hand_set,
            joint=len(class_ids) > 1,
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
    block_rows_for_day = (
        await db.execute(
            select(
                models.OperationalScheduleBlock.id,
                models.OperationalScheduleBlock.teacher_id,
                models.OperationalScheduleBlock.class_id,
                models.OperationalScheduleBlock.timeslot_id,
                models.OperationalScheduleBlock.room_id,
                models.OperationalScheduleBlock.source_v1_lesson_log_id,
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
                models.OperationalScheduleBlock.date == lesson.school_date,
            )
            .order_by(models.OperationalScheduleBlock.id)
        )
    ).all()
    active_blocks = tuple(
        ActiveBlockFact(
            row.teacher_id,
            row.class_id,
            row.timeslot_id,
            row.room_id,
            row.source_v1_lesson_log_id,
            row.start_time,
            row.end_time,
            row.building_id,
        )
        for row in block_rows_for_day
    )
    lesson_blocks = tuple(
        (block.timeslot_id, block.room_id, block.source_log_id) for block in active_blocks
    )
    withdrawn = select(SchedulerLessonLogV1.lesson_id).where(
        SchedulerLessonLogV1.organization_id == organization_id,
        SchedulerLessonLogV1.withdrawn_at.is_not(None),
    )
    day_lesson_rows = (
        await db.execute(
            select(
                LESSON_TEACHER_ID,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.ends_at,
                models.Room.building_id,
            )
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
                LESSON_TEACHER_ID.in_(teacher_ids),
                SchedulerLessonV1.school_date == lesson.school_date,
                SchedulerLessonV1.id.not_in(withdrawn),
                ~_lesson_has_active_substitution(organization_id),
            )
            .order_by(SchedulerLessonV1.id)
        )
    ).all()
    day_lessons: dict[int, list[DayLessonFact]] = defaultdict(list)
    for teacher_id, starts_at, ends_at, room_building_id in day_lesson_rows:
        start_local = starts_at.astimezone(zone)
        end_local = ends_at.astimezone(zone)
        day_lessons[teacher_id].append(
            DayLessonFact(
                normalize_period(
                    lesson.school_date,
                    time(start_local.hour, start_local.minute),
                    time(end_local.hour, end_local.minute),
                    year.timezone,
                ),
                room_building_id,
            )
        )
    # From the few active blocks to the lessons of this week: the other way round
    # reads the whole year once for every block.
    substituted_lesson_ids = (
        select(SchedulerLessonLogV1.lesson_id)
        .join(
            models.OperationalScheduleBlock,
            and_(
                models.OperationalScheduleBlock.organization_id == organization_id,
                models.OperationalScheduleBlock.source_v1_lesson_log_id == SchedulerLessonLogV1.id,
            ),
        )
        .where(
            SchedulerLessonLogV1.organization_id == organization_id,
            models.OperationalScheduleBlock.status == models.OperationalBlockStatus.ACTIVE,
        )
    )
    substituted_stable_keys = select(SchedulerLessonV1.stable_key).where(
        SchedulerLessonV1.organization_id == organization_id,
        SchedulerLessonV1.school_year_id == year.id,
        SchedulerLessonV1.version_id == version.id,
        SchedulerLessonV1.school_date.between(monday, sunday),
        or_(
            SchedulerLessonV1.id.in_(substituted_lesson_ids),
            SchedulerLessonV1.source_lesson_id.in_(substituted_lesson_ids),
        ),
    )
    lesson_rows = (
        await db.execute(
            select(
                SchedulerLessonV1.stable_key,
                SchedulerLessonV1.teacher_id,
                SchedulerLessonV1.school_date,
                SchedulerLessonV1.starts_at,
                SchedulerLessonV1.ends_at,
                SchedulerLessonV1.assignment_id,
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
    published_intervals_by_assignment: dict[tuple[int, date], list[tuple[int, int]]] = defaultdict(
        list
    )
    seen_assignment_keys: set[tuple[int, str]] = set()
    seen_stable_keys: set[str] = set()
    classes_by_key: dict[str, set[int]] = defaultdict(set)
    for stable_key, *_, class_id in lesson_rows:
        classes_by_key[stable_key].add(class_id)
    teaching_by_teacher: dict[int, list[tuple[tuple[int, ...], date, int, time]]] = defaultdict(
        list
    )
    subject_intervals_by_day: dict[tuple[int, date], list[tuple[str | None, int, int]]] = (
        defaultdict(list)
    )
    for (
        stable_key,
        teacher_id,
        school_date,
        starts_at,
        ends_at,
        assignment_id,
        subject_id,
        _class_id,
    ) in lesson_rows:
        start_local = starts_at.astimezone(zone)
        end_local = ends_at.astimezone(zone)
        start_minute = start_local.hour * 60 + start_local.minute
        end_minute = end_local.hour * 60 + end_local.minute
        if (assignment_id, stable_key) not in seen_assignment_keys:
            seen_assignment_keys.add((assignment_id, stable_key))
            published_intervals_by_assignment[(assignment_id, school_date)].append(
                (start_minute, end_minute)
            )
        if stable_key in seen_stable_keys:
            continue
        seen_stable_keys.add(stable_key)
        teaching_by_teacher[teacher_id].append(
            (
                tuple(sorted(classes_by_key[stable_key])),
                school_date,
                int((ends_at - starts_at).total_seconds() // 60),
                start_local.time(),
            )
        )
        published_intervals_by_teacher[teacher_id].append((school_date, start_minute, end_minute))
        subject_intervals_by_day[(subject_id, school_date)].append(
            (stable_key, start_minute, end_minute)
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
                models.OperationalScheduleBlock.substitute_curricular_assignment_id,
                models.OperationalScheduleBlock.source_v1_lesson_log_id,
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
    block_intervals_by_assignment: dict[tuple[int, date], list[tuple[int | None, int, int]]] = (
        defaultdict(list)
    )
    block_classes: dict[tuple[int, int, date, time, time, str | None], set[int]] = defaultdict(set)
    for (
        teacher_id,
        subject_id,
        block_date,
        start_time,
        end_time,
        class_id,
        substitute_assignment_id,
        source_log_id,
        stable_key,
    ) in block_rows:
        block_classes[(teacher_id, subject_id, block_date, start_time, end_time, stable_key)].add(
            class_id
        )
        if substitute_assignment_id is not None:
            block_intervals_by_assignment[(substitute_assignment_id, block_date)].append(
                (
                    source_log_id,
                    start_time.hour * 60 + start_time.minute,
                    end_time.hour * 60 + end_time.minute,
                )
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
    assignment_scopes = tuple(
        LessonScope(row.id, teacher_id, subject_id, (row.class_id,))
        for (teacher_id, subject_id), rows in sorted(assignment_facts.items())
        for row in rows
    )
    block_rules = None
    if assignment_scopes:
        block_shapes = await load_block_shapes(db, organization_id, assignment_scopes)
        if block_shapes:
            block_effects = translate_rules(
                (
                    rule
                    for rule in school_facts.school_rules
                    if rule.kind is RuleKind.BLOCK_EXCEPTION
                ),
                RuleScope(
                    timezone_name=year.timezone,
                    dates=(lesson.school_date,),
                    assignments=assignment_scopes,
                    building_on=partial(
                        building_of_class_on,
                        school_facts.class_building_days,
                        school_facts.class_building_ids,
                    ),
                    has_buildings=school_facts.has_buildings,
                    block_shapes=block_shapes,
                ),
            )
            block_rules = (
                block_effects.school_rules.block_rules
                if block_effects.school_rules is not None
                else None
            )
    swapped_days = translate_rules(
        school_facts.school_rules,
        RuleScope(
            timezone_name=year.timezone,
            dates=(lesson.school_date,),
            assignments=tuple(LessonScope(0, teacher_id, None, ()) for teacher_id in teacher_ids),
            building_on=partial(
                building_of_class_on,
                school_facts.class_building_days,
                school_facts.class_building_ids,
            ),
            has_buildings=school_facts.has_buildings,
        ),
    ).swapped_days
    missing_minutes_by_subject: dict[int, int] = {}
    if candidate_subject_ids:
        rank_rows = (
            await db.execute(
                select(CurricularAssignment.id, CurricularAssignment.subject_id).where(
                    CurricularAssignment.organization_id == organization_id,
                    CurricularAssignment.school_year_id == year.id,
                    CurricularAssignment.class_id.in_(sorted(set(class_ids))),
                    CurricularAssignment.subject_id.in_(candidate_subject_ids),
                )
            )
        ).all()
        if rank_rows:
            ids_by_subject: dict[int, list[int]] = defaultdict(list)
            for rank_assignment_id, rank_subject_id in rank_rows:
                ids_by_subject[rank_subject_id].append(rank_assignment_id)
            rank_ids = sorted({row[0] for row in rank_rows})
            unplaced_rows = (
                await db.execute(
                    select(
                        SchedulerVersionUnplacedV1.assignment_id,
                        func.coalesce(func.sum(SchedulerVersionUnplacedV1.unplaced_minutes), 0),
                    )
                    .where(
                        SchedulerVersionUnplacedV1.organization_id == organization_id,
                        SchedulerVersionUnplacedV1.version_id == version.id,
                        SchedulerVersionUnplacedV1.assignment_id.in_(rank_ids),
                    )
                    .group_by(SchedulerVersionUnplacedV1.assignment_id)
                )
            ).all()
            unplaced_by_assignment = {
                assignment_id: int(minutes) for assignment_id, minutes in unplaced_rows
            }
            open_by_claim, claim_assignments = await load_open_debt(db, organization_id, rank_ids)
            open_by_assignment: dict[int, int] = defaultdict(int)
            for claim_id, minutes in open_by_claim.items():
                open_by_assignment[claim_assignments[claim_id]] += int(minutes)
            missing_minutes_by_subject = {
                subject_id: sum(
                    unplaced_by_assignment.get(assignment_id, 0)
                    + open_by_assignment.get(assignment_id, 0)
                    for assignment_id in assignment_ids
                )
                for subject_id, assignment_ids in ids_by_subject.items()
            }
    return LessonFacts(
        item=item,
        school=school_facts,
        lesson=lesson_value,
        class_ids=class_ids,
        teachers=teacher_facts,
        subjects=subject_facts,
        assignments=assignment_facts,
        planning=planning,
        executed=executed,
        progress=progress,
        booked_progress=booked_progress,
        hand_set=hand_set,
        earlier_lessons=earlier_lessons,
        lesson_future=lesson_future,
        joint_group_containing=joint_group_containing,
        joint_group_for_classes=joint_group_for_classes,
        joint_modules=joint_modules,
        day_lessons={teacher_id: tuple(rows) for teacher_id, rows in day_lessons.items()},
        active_blocks=active_blocks,
        week=SubstituteWeekFacts(
            block_rules=block_rules,
            class_hours=school_facts.class_hours,
            lunch_rule=school_facts.lunch_rule,
            building_has_own_grid=school_facts.building_has_own_grid,
            published_intervals_by_assignment={
                key: tuple(rows) for key, rows in published_intervals_by_assignment.items()
            },
            block_intervals_by_assignment={
                key: tuple(rows) for key, rows in block_intervals_by_assignment.items()
            },
            group_lessons=tuple(
                GroupLessonFact(row.teacher_id, row.room_building_id, row.starts_at, row.ends_at)
                for row in group_lessons
            ),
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
            weeks_per_year=school_facts.weeks_per_year,
            margin_percent=school_facts.margin_percent,
            lunch_minimum=school_facts.lunch_minimum,
            grid_by_day=grid_by_day,
            blocked_dates=blocked_dates,
            meetings=meetings,
            role_rows_by_teacher=school_facts.role_rows_by_teacher,
            slot_templates_by_teacher=school_facts.slot_templates_by_teacher,
            availability_by_teacher=school_facts.availability_by_teacher,
            lunch_preferences_by_teacher=school_facts.lunch_preferences_by_teacher,
            published_intervals_by_teacher={
                key: tuple(rows) for key, rows in published_intervals_by_teacher.items()
            },
            block_intervals_by_teacher={
                key: tuple(rows) for key, rows in block_intervals_by_teacher.items()
            },
            school_rules=school_facts.school_rules,
            has_buildings=school_facts.has_buildings,
            class_building_ids=school_facts.class_building_ids,
            class_building_days=school_facts.class_building_days,
            rooms=school_facts.rooms,
            room_courses=school_facts.room_courses,
            class_sizes=school_facts.class_sizes,
            class_courses=school_facts.class_courses,
            class_home_rooms=school_facts.class_home_rooms,
            normal_room_types=school_facts.normal_room_types,
            room_rules=school_facts.room_rules,
            rule_names=school_facts.rule_names,
            occupied_rooms=occupied_rooms,
            shared_room_ids=school_facts.shared_room_ids,
            planned_room_type_id=planned_room_type_id,
            lesson_blocks=lesson_blocks,
            joint_member_log_ids=joint_member_log_ids,
            joint_member_class_ids=joint_member_class_ids,
            timeslot_keys=school_facts.timeslot_keys,
            timeslot_by_key=school_facts.timeslot_by_key,
            swapped_days=swapped_days,
        ),
        missing_minutes_by_subject=missing_minutes_by_subject,
    )
