"""Pure substitute rules: facts, room judgment, school rules and role capacity.

The infrastructure loads the week, converts the models to these facts and
translates the school rules. These functions only decide with values.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from fractions import Fraction
from functools import partial
from zoneinfo import ZoneInfo

from app.core.text import fold_text, format_hours
from app.scheduler.domain.availability_marks import (
    AvailabilityMark,
    alternation_week,
    mark_at,
)
from app.scheduler.domain.block_shape import BlockRules, block_breaches
from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    ClassBuildingDayRule,
    LunchRule,
    Unavailability,
    building_of_class_on,
)
from app.scheduler.domain.class_day_shape import DayShape
from app.scheduler.domain.home_rooms import room_choice_rank
from app.scheduler.domain.projection import (
    FutureLesson,
    ModuleRequirement,
    residual_module_ranges,
)
from app.scheduler.domain.role_capacity import (
    ProtectedRoleSlot,
    TeacherMeeting,
    TeacherRole,
    non_yielding_minutes,
    period_forbidden,
    union_minutes,
)
from app.scheduler.domain.role_capacity import (
    available_minutes as role_available_minutes,
)
from app.scheduler.domain.room_eligibility import assess_room_eligibility
from app.scheduler.domain.rule_primitives import ClassHourRules, RoomChoice, SchoolRuleSet
from app.scheduler.domain.school_rules import SchoolRule, TargetKind
from app.scheduler.domain.teacher_limits import TeacherWeeks
from app.scheduler.domain.travel import (
    teacher_day_lunch_complies,
    travel_violation_for_placements,
)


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
    lunch_required: bool = True


@dataclass(frozen=True)
class SubjectFact:
    id: int
    room_type_id: int
    is_technological: bool
    requires_computers: bool


@dataclass(frozen=True)
class AssignmentFact:
    id: int
    class_id: int


@dataclass(frozen=True)
class CandidateFact:
    """A candidate teacher and subject pair, as the ranking reads them."""

    teacher_id: int
    teacher_name: str
    subject_id: int
    subject_name: str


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
    availability_by_teacher: Mapping[int, Mapping[tuple[int, int], int]]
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
    # Lesson blocks: the translated block rules, the class day shape and the
    # published lessons and active substitute blocks of each assignment day.
    block_rules: BlockRules | None = None
    class_hours: ClassHourRules | None = None
    lunch_rule: LunchRule | None = None
    building_has_own_grid: Mapping[int, bool] = field(default_factory=dict)
    published_intervals_by_assignment: Mapping[tuple[int, date], tuple[tuple[int, int], ...]] = (
        field(default_factory=dict)
    )
    # (assignment, date) -> (source log id or None, local start, local end).
    block_intervals_by_assignment: Mapping[
        tuple[int, date], tuple[tuple[int | None, int, int], ...]
    ] = field(default_factory=dict)
    # (teacher, date, building or None) -> date whose availability marks count.
    swapped_days: Mapping[tuple[int, date, int | None], date] = field(default_factory=dict)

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


def _marked_score(
    week: SubstituteWeekFacts,
    teacher: TeacherFact,
    day: date,
    timeslot_id: int,
    swapped_days: Mapping[tuple[int, date, int | None], date],
) -> int | None:
    building_id = next(
        (
            block.building_id
            for block in week.grid_by_day.get(day, ())
            if block.timeslot_id == timeslot_id
        ),
        None,
    )
    mark_day, mark_timeslot_id = week.marked_cell(
        swapped_days, teacher.id, day, timeslot_id, building_id
    )
    return week.availability_by_teacher.get(teacher.id, {}).get(
        (alternation_week(mark_day, teacher.availability_alternation_start), mark_timeslot_id)
    )


def _teaches_on_day(week: SubstituteWeekFacts, teacher_id: int, day: date) -> bool:
    if any(
        row_day == day
        for row_day, _start, _end in week.published_intervals_by_teacher.get(teacher_id, ())
    ):
        return True
    if any(
        row_day == day
        for row_day, _start, _end in week.block_intervals_by_teacher.get(teacher_id, ())
    ):
        return True
    if not week.group_lessons:
        return False
    zone = ZoneInfo(week.timezone_name)
    return any(
        row.teacher_id == teacher_id and row.starts_at.astimezone(zone).date() == day
        for row in week.group_lessons
    )


def candidate_name_key(candidate: CandidateFact) -> tuple[str, str, int, int]:
    """Case- and accent-insensitive name order, made total by teacher and subject ids."""
    return (
        fold_text(candidate.teacher_name),
        fold_text(candidate.subject_name),
        candidate.teacher_id,
        candidate.subject_id,
    )


def candidate_rank_key(
    candidate: CandidateFact,
    *,
    week: SubstituteWeekFacts,
    missing_minutes: Mapping[int, int],
    teachers: Mapping[int, TeacherFact],
    lesson: LessonFact,
    timeslot_id: int,
) -> tuple:
    """Ranking key: missing hours, already teaching, not in Adicionais, then names."""
    teacher = teachers.get(candidate.teacher_id)
    additional = False
    if teacher is not None:
        score = _marked_score(week, teacher, lesson.school_date, timeslot_id, week.swapped_days)
        additional = mark_at(teacher.availability_submitted, score) is AvailabilityMark.ADICIONAIS
    return (
        -int(missing_minutes.get(candidate.subject_id, 0)),
        0 if _teaches_on_day(week, candidate.teacher_id, lesson.school_date) else 1,
        1 if additional else 0,
        *candidate_name_key(candidate),
    )


def ordered_candidates(
    candidates: Sequence[CandidateFact],
    *,
    week: SubstituteWeekFacts,
    missing_minutes: Mapping[int, int],
    teachers: Mapping[int, TeacherFact],
    lesson: LessonFact,
    timeslot_id: int,
) -> list[CandidateFact]:
    """The candidates in ranking order."""
    return sorted(
        candidates,
        key=lambda candidate: candidate_rank_key(
            candidate,
            week=week,
            missing_minutes=missing_minutes,
            teachers=teachers,
            lesson=lesson,
            timeslot_id=timeslot_id,
        ),
    )


def candidate_justification(
    candidate: CandidateFact,
    *,
    week: SubstituteWeekFacts,
    missing_minutes: Mapping[int, int],
    teachers: Mapping[int, TeacherFact],
    lesson: LessonFact,
    timeslot_id: int,
    joint: bool,
) -> str:
    """Why the candidate appears in this order, in full Portuguese sentences."""
    missing = int(missing_minutes.get(candidate.subject_id, 0))
    # To a tenth of an hour: lessons of 50 minutes would show four decimals.
    shown = format_hours(max(1, round(missing / 6)) * 6)
    classes = "às turmas" if joint else "à turma"
    verb = "Falta" if shown == "1" else "Faltam"
    sentences = [
        f"{verb} {shown} h desta disciplina {classes}."
        if missing > 0
        else "Esta disciplina não tem horas em falta."
    ]
    sentences.append(
        "Já tem aulas neste dia."
        if _teaches_on_day(week, candidate.teacher_id, lesson.school_date)
        else "Não tem aulas neste dia."
    )
    teacher = teachers.get(candidate.teacher_id)
    if teacher is not None:
        score = _marked_score(week, teacher, lesson.school_date, timeslot_id, week.swapped_days)
        if mark_at(teacher.availability_submitted, score) is AvailabilityMark.ADICIONAIS:
            sentences.append("Marcou esta hora em Adicionais.")
    return " ".join(sentences)


def availability_exclusions(
    week: SubstituteWeekFacts,
    teacher: TeacherFact,
    lesson: LessonFact,
    *,
    timeslot_id: int,
    swapped_days: Mapping[tuple[int, date, int | None], date],
) -> list[dict]:
    """A submitted teacher is excluded on a blank cell or over their own lunch (W06, W08).

    Adicionais and Cargos do not exclude, and a teacher who did not submit is free.
    """
    week_number = alternation_week(lesson.school_date, teacher.availability_alternation_start)
    score = _marked_score(week, teacher, lesson.school_date, timeslot_id, swapped_days)
    exclusions: list[dict] = []
    if mark_at(teacher.availability_submitted, score) is AvailabilityMark.BLANK:
        exclusions.append(
            exclusion(
                "unavailable",
                "O professor deixou este bloco em branco na sua disponibilidade.",
                "availability",
            )
        )
    lunch_start = week.lunch_preferences_by_teacher.get(teacher.id, {}).get(
        (lesson.school_date.weekday(), week_number)
    )
    minimum = week.lunch_minimum
    if lunch_start is not None and minimum is not None:
        begin = lunch_start.hour * 60 + lunch_start.minute
        if (
            lesson.start_local.hour * 60 + lesson.start_local.minute < begin + minimum
            and begin < lesson.end_local.hour * 60 + lesson.end_local.minute
        ):
            exclusions.append(
                exclusion(
                    "teacher_lunch",
                    "A aula sobrepõe-se ao almoço escolhido pelo professor.",
                    "availability",
                )
            )
    return exclusions


def school_rule_exclusions(
    week: SubstituteWeekFacts,
    lesson: LessonFact,
    *,
    school_rules: SchoolRuleSet | None,
    unavailable: tuple[Unavailability, ...],
) -> list[dict]:
    """A school rule forbids this teacher or this subject at the time of the lesson."""
    period = normalize_period(
        lesson.school_date, lesson.start_local, lesson.end_local, week.timezone_name
    )
    blocked = school_rules is not None and school_rules.blocks(0, period)
    if not blocked and not any(row.overlaps(period) for row in unavailable):
        return []
    return [
        exclusion(
            "school_rule",
            "Uma regra da escola não permite esta substituição neste horário.",
            "availability",
        )
    ]


def school_days(week: SubstituteWeekFacts) -> tuple[date, ...]:
    """The days of the week with lessons, not blocked and inside the school year."""
    return tuple(
        day
        for day, blocks in week.grid_by_day.items()
        if blocks
        and day.weekday() < 5
        and day not in week.blocked_dates
        and week.week_start <= day <= week.week_end
    )


def class_grid_building(
    class_building_ids: Mapping[int, int],
    class_building_days: Sequence[ClassBuildingDayRule],
    building_has_own_grid: Mapping[int, bool],
    class_id: int,
    on_date: date,
) -> int | None:
    """Building whose grid a class follows on ``on_date`` (F3-D05, F3-D08, F3-R26).

    A class building day active on the date wins (first by id); a building
    without its own grid falls back to the class building; no class building
    gives None.
    """
    class_building_id = class_building_ids.get(class_id)
    if class_building_id is None:
        return None
    override = next(
        (
            rule.building_id
            for rule in class_building_days
            if rule.class_id == class_id
            and rule.weekday == on_date.weekday()
            and (rule.valid_from is None or rule.valid_from <= on_date)
            and (rule.valid_until is None or on_date <= rule.valid_until)
        ),
        None,
    )
    building_id = override or class_building_id
    if building_has_own_grid.get(building_id) is False:
        return class_building_id
    return building_id


@dataclass(frozen=True)
class _TravelSnapshot:
    """The slice of a planning snapshot the travel rules read (F3-R20)."""

    travel_minutes: int
    lunch_rule: LunchRule | None
    lunch_dispensed_teacher_ids: frozenset[int] = frozenset()
    teacher_lunch_days: frozenset[tuple[int, date]] = frozenset()
    own_lunch: tuple[tuple[int, int], ...] = ()

    def teacher_lunch_intervals(
        self, teacher_id: int, school_date: date
    ) -> tuple[tuple[int, int], ...]:
        return self.own_lunch


def travel_exclusions(
    lesson: LessonFact,
    teacher: TeacherFact,
    *,
    timezone_name: str,
    travel_minutes: int,
    lunch_rule: LunchRule | None,
    lunch_start: time | None,
    published_placements: Sequence[tuple[Period, int | None]],
    group_placements: Sequence[tuple[Period, int | None]],
    block_placements: Sequence[tuple[Period, int | None]],
    proposed_building_id: int | None,
) -> list[dict]:
    """Exclude a substitute whose day with this lesson breaks travel (F3-R20) or lunch (F5-D21)."""
    school_date = lesson.school_date
    proposed_period = normalize_period(
        school_date,
        lesson.start_local,
        lesson.end_local,
        timezone_name,
        building_id=proposed_building_id,
    )
    if any(period.overlaps(proposed_period) for period, _building_id in block_placements):
        return [
            exclusion(
                "operational_conflict",
                "Candidato em conflito com uma substituição já planeada.",
                "availability",
            )
        ]
    current = [*published_placements, *group_placements, *block_placements]
    placements = [*current, (proposed_period, proposed_building_id)]
    own_lunch: tuple[tuple[int, int], ...] = ()
    lunch_days: frozenset[tuple[int, date]] = frozenset()
    if lunch_rule is not None and lunch_start is not None:
        start_minutes = lunch_start.hour * 60 + lunch_start.minute
        end_minutes = start_minutes + lunch_rule.minimum_minutes
        if end_minutes <= 24 * 60:
            own_lunch = ((start_minutes, end_minutes),)
            lunch_days = frozenset({(teacher.id, school_date)})
    snapshot = _TravelSnapshot(
        travel_minutes=travel_minutes,
        lunch_rule=lunch_rule,
        lunch_dispensed_teacher_ids=(
            frozenset() if teacher.lunch_required else frozenset({teacher.id})
        ),
        teacher_lunch_days=lunch_days,
        own_lunch=own_lunch,
    )
    lunch_complies = partial(teacher_day_lunch_complies, snapshot, teacher.id, school_date)
    distinct_buildings = {
        building_id for _period, building_id in placements if building_id is not None
    }
    if len(distinct_buildings) <= 1:
        # A day that had no lunch before does not lose it with this lesson.
        if lunch_complies(placements) or not lunch_complies(current):
            return []
        return [exclusion("teacher_lunch", "A aula deixa o professor sem almoço.", "availability")]
    if travel_violation_for_placements(snapshot, placements) is None and lunch_complies(placements):
        return []
    return [
        exclusion(
            "travel",
            "O candidato não tem tempo para viajar entre edifícios.",
            "travel",
        )
    ]


def lesson_module_ids(
    modules: Sequence[ModuleRequirement],
    completed_minutes: Mapping[int, int],
    lesson: FutureLesson,
    earlier: Sequence[FutureLesson],
) -> tuple[int, ...]:
    """Modules a substitute lesson gives, after executed and earlier published credit.

    Until the next generation the published lessons can already fill the plan. A lesson
    after all of them gives the end of it.
    """
    ranges = residual_module_ranges(modules, completed_minutes)
    if not ranges:
        return ()
    last_start = ranges[-1][2] - lesson.credit_minutes
    start = max(0, min(sum(row.credit_minutes for row in earlier), last_start))
    end = start + lesson.credit_minutes
    return tuple(
        module_id
        for module_id, module_start, module_end in ranges
        if module_start < end and start < module_end
    )


def next_residual_is_joint(
    modules: Sequence[ModuleRequirement],
    completed_minutes: Mapping[int, int],
    joint_module_ids: Set[int],
) -> bool:
    """True when the next module with missing minutes of this assignment is joint."""
    target = next(
        (
            module.module_id
            for module in modules
            if completed_minutes.get(module.module_id, 0) < module.required_minutes
        ),
        None,
    )
    return target is not None and target in joint_module_ids


def joint_residual_minutes(
    assignment_ids: Sequence[int],
    modules_by_assignment: Mapping[int, Sequence[ModuleRequirement]],
    completed_by_assignment: Mapping[int, Mapping[int, int]],
    joint_module_ids: Set[int],
) -> int:
    """Joint residual of the group: requirement minus the joint progress (J14).

    Only the assignments of the substitute teacher count, one per member class.
    """
    if not assignment_ids:
        return 0
    required: dict[int, int] = {}
    for assignment_id in assignment_ids:
        for module in modules_by_assignment.get(assignment_id, ()):
            if module.module_id in joint_module_ids:
                required.setdefault(module.module_id, module.required_minutes)
    progress = {
        module_id: max(
            (
                completed_by_assignment.get(assignment_id, {}).get(module_id, 0)
                for assignment_id in assignment_ids
            ),
            default=0,
        )
        for module_id in joint_module_ids
    }
    return sum(
        max(0, required.get(module_id, 0) - progress.get(module_id, 0))
        for module_id in joint_module_ids
    )


def block_limit_exclusions(
    week: SubstituteWeekFacts,
    lesson: LessonFact,
    assignments: Sequence[AssignmentFact],
    *,
    member_log_ids: Sequence[int],
) -> list[dict]:
    """Exclude a substitute whose subject would break the class block limits (F5-R40)."""
    rules = week.block_rules
    if rules is None or not assignments:
        return []
    day = lesson.school_date
    lesson_interval = (
        lesson.start_local.hour * 60 + lesson.start_local.minute,
        lesson.end_local.hour * 60 + lesson.end_local.minute,
    )
    excluded_logs = set(member_log_ids)
    for assignment in assignments:
        limits = rules.limits_on(assignment.id, day)
        if limits is None:
            continue
        # A single building has nothing to tell apart: its lunch turns carry no building.
        class_building = (
            building_of_class_on(
                week.class_building_days, week.class_building_ids, assignment.class_id, day
            )
            if week.has_buildings
            else None
        )
        grid_building = class_grid_building(
            week.class_building_ids,
            week.class_building_days,
            week.building_has_own_grid,
            assignment.class_id,
            day,
        )
        # Only the shifts and the lunch of the class matter for the block limits.
        hours, lunch = week.class_hours, week.lunch_rule
        shape = DayShape(
            turns=hours.turns_for(class_building) if hours else (),
            lunch=(lunch.window_start_minutes, lunch.window_end_minutes, lunch.minimum_minutes)
            if lunch
            else None,
        )
        slots = tuple(
            sorted(
                (block.start_minute, block.end_minute)
                for block in week.grid_by_day.get(day, ())
                if block.building_id in (None, grid_building)
            )
        )
        intervals = [
            *week.published_intervals_by_assignment.get((assignment.id, day), ()),
            *(
                (start_minute, end_minute)
                for source_log_id, start_minute, end_minute in (
                    week.block_intervals_by_assignment.get((assignment.id, day), ())
                )
                if source_log_id not in excluded_logs
            ),
            lesson_interval,
        ]
        if block_breaches(intervals, limits, slots, (shape,), frozenset({lesson_interval})):
            return [
                exclusion(
                    "block_limit",
                    "A disciplina do substituto passaria o limite de tempos seguidos ou "
                    "por dia desta turma.",
                    "assignment",
                )
            ]
    return []


def subject_rule_exclusions(
    translated: SchoolRuleSet | None,
    week: SubstituteWeekFacts,
    lesson: LessonFact,
    *,
    stable_key: str,
    subject_id: int,
    assignments: Sequence[AssignmentFact],
    modules_by_assignment: Mapping[int, Sequence[ModuleRequirement]],
    completed_by_assignment: Mapping[int, Mapping[int, int]],
    earlier_lessons: Mapping[int, Sequence[FutureLesson]],
    lesson_future: FutureLesson,
) -> list[dict]:
    """A substitute neither teaches a held module nor breaks a simultaneous limit."""
    if translated is None or not assignments:
        return []
    if translated.module_holds:
        for assignment in assignments:
            modules = modules_by_assignment.get(assignment.id, ())
            if not modules:
                continue
            holds = [
                hold
                for hold in translated.module_holds
                if hold.assignment_id == assignment.id and lesson.school_date in hold.days
            ]
            if not holds:
                continue
            module_ids = lesson_module_ids(
                modules,
                completed_by_assignment.get(assignment.id, {}),
                lesson_future,
                earlier_lessons.get(assignment.id, ()),
            )
            if any(hold.module_id in module_ids for hold in holds):
                return [
                    exclusion(
                        "school_rule",
                        "Uma regra da escola não permite dar este módulo neste dia.",
                        "availability",
                    )
                ]
    start_minute = lesson.start_local.hour * 60 + lesson.start_local.minute
    end_minute = lesson.end_local.hour * 60 + lesson.end_local.minute
    for limit in translated.simultaneous_limits:
        if not limit.assignment_ids:
            continue
        # MAX_SIMULTANEOUS reaches every assignment of the subject in the
        # organization, and a joint lesson counts once in the week map.
        intervals = [
            (start, end)
            for row_key, start, end in week.subject_intervals_by_day.get(
                (subject_id, lesson.school_date), ()
            )
            if row_key != stable_key
        ]
        overlapping = [
            (start, end) for start, end in intervals if start < end_minute and start_minute < end
        ]
        points = {
            start_minute,
            *(start for start, _end in overlapping if start > start_minute),
        }
        for point in sorted(points):
            count = 1 + sum(1 for start, end in overlapping if start <= point < end)
            if count > limit.maximum:
                return [
                    exclusion(
                        "school_rule",
                        "Uma regra da escola limita o número de professores desta "
                        "disciplina em simultâneo.",
                        "availability",
                    )
                ]
    return []


def common_lesson_minutes(week: SubstituteWeekFacts, lesson: LessonFact) -> int:
    """The school's common lesson length, or this lesson's minutes without a grid."""
    minutes = int((lesson.ends_at - lesson.starts_at).total_seconds() // 60)
    lengths = Counter(
        block.end_minute - block.start_minute
        for blocks in week.grid_by_day.values()
        for block in blocks
    )
    return lengths.most_common(1)[0][0] if lengths else minutes


def teacher_limit_exclusions(
    week: SubstituteWeekFacts,
    teacher: TeacherFact,
    lesson: LessonFact,
    class_ids: Sequence[int],
    *,
    school_rules: SchoolRuleSet | None,
) -> list[dict]:
    """The lesson must not take the teacher above the week's hours or days (W11)."""
    weeks = TeacherWeeks.of(school_rules)
    if weeks is None:
        return []
    minutes = int((lesson.ends_at - lesson.starts_at).total_seconds() // 60)
    for classes, day, taught, begins in week.teaching_by_teacher.get(teacher.id, ()):
        # The block of this very lesson: confirming it again adds nothing.
        if (day, begins) == (lesson.school_date, lesson.start_local) and set(classes) & set(
            class_ids
        ):
            continue
        weeks.add(teacher.id, classes, day, taught)
    if weeks.refusing(teacher.id, tuple(class_ids), lesson.school_date, minutes) is None:
        return []
    return [
        exclusion(
            "school_rule",
            "Uma regra da escola limita as horas ou os dias de aulas deste professor.",
            "availability",
        )
    ]


def role_margin(
    week: SubstituteWeekFacts, teacher_id: int, *, school_rules: SchoolRuleSet | None
) -> int | Fraction:
    """The margin of the teacher's roles this week, as the snapshot computes it."""
    if school_rules is None:
        return week.margin_percent
    return school_rules.margin_percent(
        teacher_id, week.iso_year, week.iso_week, week.margin_percent
    )


def role_meeting_exclusions(
    week: SubstituteWeekFacts,
    teacher: TeacherFact,
    lesson: LessonFact,
    *,
    swapped_days: Mapping[tuple[int, date, int | None], date],
    unavailable: tuple[Unavailability, ...],
    school_rules: SchoolRuleSet | None,
) -> list[dict]:
    """Exclude a candidate over a protected role slot, a meeting or the weekly cap (W22)."""
    lesson_period = normalize_period(
        lesson.school_date, lesson.start_local, lesson.end_local, week.timezone_name
    )
    role_rows = week.role_rows_by_teacher.get(teacher.id, ())
    slot_templates = week.slot_templates_by_teacher.get(teacher.id, ())
    slots = tuple(
        ProtectedRoleSlot(
            teacher_id=teacher.id,
            weekday=weekday,
            start_local=start_time,
            end_local=end_time,
            week=template_week,
            alternation_start=teacher.availability_alternation_start,
        )
        for template_week, weekday, start_time, end_time in slot_templates
    )
    meetings = teacher_week_meetings(week, teacher.id)
    exclusions: list[dict] = []
    if any(meeting.overlaps(lesson_period) for meeting in meetings):
        exclusions.append(
            exclusion(
                "meeting",
                "O professor participa numa reunião neste horário.",
                "availability",
            )
        )
    role_blocked = False
    if period_forbidden(teacher.id, lesson_period, slots=slots):
        role_blocked = True
        exclusions.append(
            exclusion(
                "role",
                "O professor tem um cargo protegido neste horário.",
                "availability",
            )
        )
    if not role_rows or role_blocked:
        return exclusions
    reserved = non_yielding_minutes(
        teacher.id,
        role_rows,
        meetings,
        week.iso_year,
        week.iso_week,
        weeks_per_year=week.weeks_per_year,
        margin_percent=role_margin(week, teacher.id, school_rules=school_rules),
    )
    if reserved is None:
        return exclusions
    grid_by_weekday: dict[int, tuple[tuple[int, int, int | None], ...]] = {}
    for offset in range(7):
        day = week.monday + timedelta(days=offset)
        grid_by_weekday[day.weekday()] = tuple(
            (block.start_minute, block.end_minute, block.building_id)
            for block in week.grid_by_day.get(day, ())
        )
    availability_marks = week.availability_by_teacher.get(teacher.id, frozenset())
    lunch_preferences = week.lunch_preferences_by_teacher.get(teacher.id, {})
    forbidden_by_day: dict[date, tuple[tuple[int, int, int | None], ...]] = {}
    for offset in range(7):
        day = week.monday + timedelta(days=offset)
        turn = alternation_week(day, teacher.availability_alternation_start)
        blocks = week.grid_by_day.get(day, ())
        intervals: list[tuple[int, int, int | None]] = []
        if teacher.availability_submitted:
            for block in blocks:
                mark_day, timeslot_id = week.marked_cell(
                    swapped_days, teacher.id, day, block.timeslot_id, block.building_id
                )
                mark_week = alternation_week(mark_day, teacher.availability_alternation_start)
                if (mark_week, timeslot_id) not in availability_marks:
                    intervals.append((block.start_minute, block.end_minute, block.building_id))
        if week.lunch_minimum is not None:
            lunch_start = lunch_preferences.get((day.weekday(), turn))
            if lunch_start is not None:
                start_minutes = lunch_start.hour * 60 + lunch_start.minute
                if start_minutes + week.lunch_minimum <= 24 * 60:
                    intervals.append((start_minutes, start_minutes + week.lunch_minimum, None))
        intervals.extend(
            (slot.interval[0], slot.interval[1], None) for slot in slots if slot.applies_on(day)
        )
        intervals.extend(
            (meeting.interval[0], meeting.interval[1], None)
            for meeting in meetings
            if meeting.school_date == day
        )
        intervals.extend(
            (
                row.period.start_local.hour * 60 + row.period.start_local.minute,
                row.period.end_local.hour * 60 + row.period.end_local.minute,
                None,
            )
            for row in unavailable
            if row.period.school_date == day
        )
        forbidden_by_day[day] = tuple(intervals)
    available = role_available_minutes(
        week.iso_year,
        week.iso_week,
        grid_intervals_by_weekday=grid_by_weekday,
        blocked_dates=week.blocked_dates,
        origin=week.week_start,
        hard_end_date=week.week_end,
        forbidden_intervals=lambda day: forbidden_by_day.get(day, ()),
    )
    cap = max(0, available - reserved)
    intervals_by_day: dict[date, list[tuple[int, int]]] = defaultdict(list)
    for day, start_minute, end_minute in week.published_intervals_by_teacher.get(teacher.id, ()):
        intervals_by_day[day].append((start_minute, end_minute))
    for day, start_minute, end_minute in week.block_intervals_by_teacher.get(teacher.id, ()):
        intervals_by_day[day].append((start_minute, end_minute))
    intervals_by_day[lesson.school_date].append(
        (
            lesson.start_local.hour * 60 + lesson.start_local.minute,
            lesson.end_local.hour * 60 + lesson.end_local.minute,
        )
    )
    spent = sum(union_minutes(rows) for rows in intervals_by_day.values())
    if spent > cap:
        exclusions.append(
            exclusion(
                "role",
                "As horas de aulas semanais do professor excedem a capacidade reservada para cargos.",
                "availability",
            )
        )
    return exclusions
