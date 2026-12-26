"""Pure substitute rules: facts, room judgment, school rules and role capacity.

The infrastructure loads the week, converts the models to these facts and
translates the school rules. These functions only decide with values.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time

from app.scheduler.domain.candidate import ClassBuildingDayRule, building_of_class_on
from app.scheduler.domain.home_rooms import room_choice_rank
from app.scheduler.domain.role_capacity import TeacherMeeting, TeacherRole
from app.scheduler.domain.room_eligibility import assess_room_eligibility
from app.scheduler.domain.rule_primitives import RoomChoice
from app.scheduler.domain.school_rules import SchoolRule, TargetKind


@dataclass(frozen=True)
class LessonFact:
    school_date: date
    starts_at: datetime
    ends_at: datetime
    start_local: time
    end_local: time
    room_id: int


@dataclass(frozen=True)
class TeacherFact:
    id: int
    availability_submitted: bool
    availability_alternation_start: date | None


@dataclass(frozen=True)
class SubjectFact:
    id: int
    room_type_id: int
    is_technological: bool
    requires_computers: bool


@dataclass(frozen=True)
class GroupLessonFact:
    teacher_id: int
    room_building_id: int | None
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True)
class WeekGridBlock:
    timeslot_id: int
    building_id: int | None
    day_of_week: int
    start_minute: int
    end_minute: int


@dataclass(frozen=True)
class RoomFact:
    id: int
    room_type_id: int
    capacity: int
    computers: int
    building_id: int | None
    archived: bool


@dataclass(frozen=True)
class SubstituteWeekFacts:
    """Week-level data loaded once for every candidate of one substitute lookup."""

    monday: date
    sunday: date
    iso_year: int
    iso_week: int
    timezone_name: str
    week_start: date
    week_end: date
    weeks_per_year: int
    margin_percent: int
    lunch_minimum: int | None
    grid_by_day: Mapping[date, tuple[WeekGridBlock, ...]]
    blocked_dates: frozenset[date]
    meetings: tuple[tuple[date, time, time, int | None, str, frozenset[int]], ...]
    role_rows_by_teacher: Mapping[int, tuple[TeacherRole, ...]]
    slot_templates_by_teacher: Mapping[int, tuple[tuple[int, int, time, time], ...]]
    availability_by_teacher: Mapping[int, frozenset[tuple[int, int]]]
    lunch_preferences_by_teacher: Mapping[int, Mapping[tuple[int, int], time]]
    published_intervals_by_teacher: Mapping[int, tuple[tuple[date, int, int], ...]]
    block_intervals_by_teacher: Mapping[int, tuple[tuple[date, int, int], ...]]
    school_rules: tuple[SchoolRule, ...]
    has_buildings: bool
    class_building_ids: Mapping[int, int]
    class_building_days: tuple[ClassBuildingDayRule, ...]
    # id -> (grid version, start, end), and (grid version, weekday, start, end) -> id.
    timeslot_keys: Mapping[int, tuple[int | None, time, time]]
    timeslot_by_key: Mapping[tuple[int | None, int, time, time], int]
    # teacher -> (class ids, date, minutes, local start) of each lesson of the week (W11).
    teaching_by_teacher: Mapping[int, tuple[tuple[tuple[int, ...], date, int, time], ...]] = field(
        default_factory=dict
    )
    # Candidate-independent room facts loaded once per request (S14b).
    rooms: tuple[RoomFact, ...] = ()
    room_courses: Mapping[int, frozenset[int]] = field(default_factory=dict)
    class_sizes: Mapping[int, int] = field(default_factory=dict)
    class_courses: Mapping[int, int] = field(default_factory=dict)
    class_home_rooms: Mapping[int, int] = field(default_factory=dict)
    normal_room_types: frozenset[int] = frozenset()
    room_rules: tuple[SchoolRule, ...] = ()
    rule_names: Mapping[tuple[TargetKind, int], str] = field(default_factory=dict)
    occupied_rooms: frozenset[int] = frozenset()
    group_lessons: tuple[GroupLessonFact, ...] = ()
    shared_room_ids: frozenset[int] = frozenset()
    # The room type of the subject that the published lesson was planned for.
    planned_room_type_id: int | None = None
    lesson_blocks: tuple[tuple[int, int, int | None], ...] = ()
    joint_member_log_ids: tuple[int, ...] = ()
    joint_member_class_ids: tuple[int, ...] = ()
    # (subject, date) -> (stable key, local start minute, local end minute) of its lessons.
    subject_intervals_by_day: Mapping[tuple[int, date], tuple[tuple[str | None, int, int], ...]] = (
        field(default_factory=dict)
    )
    version_id: int = 0

    def marked_cell(
        self,
        swapped_days: Mapping[tuple[int, date, int | None], date],
        teacher_id: int,
        day: date,
        timeslot_id: int,
        building_id: int | None,
    ) -> tuple[date, int | None]:
        """Date and timeslot whose availability mark counts for ``timeslot_id`` on ``day``."""
        source = swapped_days.get(
            (teacher_id, day, building_id), swapped_days.get((teacher_id, day, None))
        )
        if source is None:
            return day, timeslot_id
        key = self.timeslot_keys.get(timeslot_id)
        if key is None:
            return source, None
        grid_version_id, start, end = key
        return source, self.timeslot_by_key.get((grid_version_id, source.weekday(), start, end))


def exclusion(code: str, message: str, setup: str) -> dict:
    return {"code": code, "message": message, "setup": setup}


def is_activity(lesson: LessonFact, class_ids: Sequence[int], week: SubstituteWeekFacts) -> bool:
    """A lesson outside the class building that is no ordinary lesson of its room (S20).

    Its room is not of the type of the planned subject, or it is the room of a place that
    another published lesson uses at the same time.
    """
    if not week.has_buildings:
        return False
    room = next((row for row in week.rooms if row.id == lesson.room_id), None)
    homes = {
        building_of_class_on(
            week.class_building_days,
            week.class_building_ids,
            class_id,
            lesson.school_date,
        )
        for class_id in class_ids
    }
    if room is None or room.building_id is None or None in homes or room.building_id in homes:
        return False
    return room.room_type_id != week.planned_room_type_id or (
        room.id in week.shared_room_ids & week.occupied_rooms
    )


def teacher_week_meetings(week: SubstituteWeekFacts, teacher_id: int) -> tuple[TeacherMeeting, ...]:
    meetings: list[TeacherMeeting] = []
    for (
        school_date,
        start_time,
        end_time,
        role_type_id,
        participant_mode,
        listed,
    ) in week.meetings:
        if participant_mode == "ALL":
            participates = True
        elif participant_mode == "LISTED":
            participates = teacher_id in listed
        elif participant_mode == "ALL_EXCEPT":
            participates = teacher_id not in listed
        else:
            participates = False
        if participates:
            meetings.append(
                TeacherMeeting(
                    teacher_id=teacher_id,
                    school_date=school_date,
                    start_local=start_time,
                    end_local=end_time,
                    role_type_id=role_type_id,
                )
            )
    return tuple(meetings)


@dataclass(frozen=True)
class SubstituteRoomRequest:
    """The rooms the room rules must be translated for, after the rule-free decisions."""

    lesson: LessonFact
    subject: SubjectFact
    class_ids: tuple[int, ...]
    member_log_ids: tuple[int, ...]
    item_id: int
    timeslot_id: int
    eligible: frozenset[int]
    original_fits: bool
    active_rooms: tuple[RoomFact, ...]


def substitute_room_request(
    week: SubstituteWeekFacts,
    item_id: int,
    timeslot_id: int,
    lesson: LessonFact,
    subject: SubjectFact,
    class_ids: Sequence[int],
    *,
    member_log_ids: Sequence[int],
) -> tuple[int | None, str] | SubstituteRoomRequest:
    """Decide the room without rules, or ask for the rooms to be judged by them."""
    # An activity stays where it is, whatever the room type (S20).
    if is_activity(lesson, class_ids, week):
        return lesson.room_id, ""
    original = next((room for room in week.rooms if room.id == lesson.room_id), None)
    home_ids = {
        week.class_home_rooms[class_id]
        for class_id in class_ids
        if class_id in week.class_home_rooms
    }
    subject_is_normal = subject.room_type_id in week.normal_room_types
    original_fits = original is not None and (
        original.room_type_id == subject.room_type_id
        or (subject_is_normal and original.id in home_ids)
    )
    if not week.room_rules and not subject.requires_computers:
        # No room rule and no computers: keep the old room judgment unchanged (F4-R42).
        if original is None:
            return lesson.room_id, ""
        if original.room_type_id == subject.room_type_id or (
            subject_is_normal and original.id in home_ids
        ):
            return lesson.room_id, ""
        return None, ""
    if any(class_id not in week.class_sizes for class_id in class_ids):
        return lesson.room_id, ""
    active_rooms = tuple(room for room in week.rooms if not room.archived)
    eligibility = assess_room_eligibility(
        [(room.id, room.room_type_id, room.capacity) for room in active_rooms],
        required_room_type=subject.room_type_id,
        required_capacity=sum(week.class_sizes[class_id] for class_id in class_ids),
        home_room_ids=[
            week.class_home_rooms[class_id]
            for class_id in class_ids
            if class_id in week.class_home_rooms
        ],
        subject_is_normal=subject_is_normal,
    )
    return SubstituteRoomRequest(
        lesson=lesson,
        subject=subject,
        class_ids=tuple(class_ids),
        member_log_ids=tuple(member_log_ids),
        item_id=item_id,
        timeslot_id=timeslot_id,
        eligible=eligibility.eligible_room_ids,
        original_fits=original_fits,
        active_rooms=active_rooms,
    )


def pick_substitute_room(
    week: SubstituteWeekFacts,
    request: SubstituteRoomRequest,
    choice: RoomChoice | None,
) -> tuple[int | None, str]:
    """The room the request may use given the translated room choice, or None and its sentence."""
    lesson = request.lesson
    class_ids = request.class_ids
    sentence = choice.sentence if choice is not None else ""
    buildings = {
        building_of_class_on(
            week.class_building_days, week.class_building_ids, class_id, lesson.school_date
        )
        for class_id in class_ids
    }
    known = {building for building in buildings if building is not None}
    if len(known) > 1:
        return None, sentence
    eligible = request.eligible
    if week.has_buildings and None not in buildings and known:
        room_buildings = {
            room.id: room.building_id
            for room in request.active_rooms
            if room.building_id is not None
        }
        if room_buildings:
            building_id = next(iter(known))
            eligible = frozenset(
                room_id for room_id in eligible if room_buildings.get(room_id) == building_id
            )
    allowed = eligible
    if choice is not None and choice.allowed is not None:
        allowed = allowed & choice.allowed
    excluded_logs = set(request.member_log_ids)
    excluded_logs.add(request.item_id)
    occupied = set(week.occupied_rooms)
    occupied.update(
        room_id
        for timeslot_id, room_id, source_log_id in week.lesson_blocks
        if timeslot_id == request.timeslot_id
        and (source_log_id is None or source_log_id not in excluded_logs)
    )
    if (
        request.original_fits
        and (choice is None or choice.allowed is None or lesson.room_id in choice.allowed)
        and lesson.room_id not in occupied
    ):
        return lesson.room_id, ""
    free = [room_id for room_id in allowed if room_id not in occupied]
    if not free:
        return None, sentence
    chosen = min(
        free,
        key=lambda room_id: (
            room_choice_rank(week.class_home_rooms, class_ids, room_id, choice),
            room_id,
        ),
    )
    return chosen, ""
