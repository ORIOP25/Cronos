"""Pure building-travel rules of a school day: teacher (W18, F3-D12..D14) and class (S20).

No clock, database, solver or environment access lives here. The validator,
the constructors and the compaction pass call these helpers so the rule has a
single source of truth.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, time
from itertools import pairwise

from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    Assignment,
    PlanningSnapshot,
    ScheduledLesson,
    continuous_break_minutes,
)


def option_building(
    snapshot: PlanningSnapshot, assignment: Assignment, room_id: int, period: Period
) -> int | None:
    """Building where an option would happen: its room, then its class, then the period."""
    building_id = snapshot.room_building.get(room_id)
    if building_id is not None:
        return building_id
    buildings = {
        snapshot.class_building_on(class_id, period.school_date)
        for class_id in assignment.class_ids
    }
    if len(buildings) == 1:
        only = next(iter(buildings))
        if only is not None:
            return only
    return period.building_id


def _minute_of_day(value: time) -> int:
    return value.hour * 60 + value.minute


def lesson_building(snapshot: PlanningSnapshot, lesson: ScheduledLesson) -> int | None:
    """Building where the lesson happens: its room, then its class, then the period."""
    assignment = snapshot.assignment_for(lesson.assignment_id)
    if assignment is not None:
        return option_building(snapshot, assignment, lesson.room_id, lesson.period)
    building_id = snapshot.room_building.get(lesson.room_id)
    if building_id is not None:
        return building_id
    return lesson.period.building_id


def class_travel_forbids(
    snapshot: PlanningSnapshot,
    class_id: int,
    first: tuple[Period, int | None],
    second: tuple[Period, int | None],
) -> bool:
    """True when a class cannot have both (period, building) lessons (S20).

    Two buildings on a day of a class with a known building means one of them is
    outside it; the travel time of the school must separate the two lessons.
    Overlapping lessons are a class conflict, not a travel one. This is the only
    definition of a forbidden pair: models list it, constructors ask it.
    """
    if not snapshot.room_building or first[1] is None or second[1] is None:
        return False
    if first[1] == second[1] or first[0].school_date != second[0].school_date:
        return False
    if snapshot.class_building_on(class_id, first[0].school_date) is None:
        return False
    earlier, later = sorted((first[0], second[0]), key=lambda period: period.start_utc)
    return 0 <= _switch_gap_minutes(earlier, later) < snapshot.travel_minutes


def class_travel_applies(snapshot: PlanningSnapshot) -> bool:
    """Whether a class can be outside its building, so a pass must ask about its travel.

    A place is a building without classes. Once its rule is off, only published
    lessons can still be there.
    """
    if not snapshot.room_building:
        return False
    rules = snapshot.school_rules
    if snapshot.shared_room_ids or (rules is not None and rules.has_places):
        return True
    home = set(snapshot.class_building_ids.values())
    return any(
        snapshot.room_building.get(lesson.room_id) not in home
        for lesson in snapshot.protected_lessons
    )


def class_may_attend(
    snapshot: PlanningSnapshot,
    class_id: int,
    period: Period,
    building_id: int | None,
    placements: Iterable[tuple[Period, int | None]],
) -> bool:
    """True when a lesson here leaves the class its travel time from its other lessons."""
    lesson = (period, building_id)
    return not any(class_travel_forbids(snapshot, class_id, lesson, row) for row in placements)


def _ordered_known(
    placements: Sequence[tuple[Period, int | None]],
) -> list[tuple[Period, int]]:
    ordered = sorted(
        enumerate(placements),
        key=lambda item: (item[1][0].start_utc, item[1][0].end_utc, item[0]),
    )
    return [
        (period, building_id)
        for _index, (period, building_id) in ordered
        if building_id is not None
    ]


def _switch_gap_minutes(previous: Period, following: Period) -> int:
    seconds = (following.start_utc - previous.end_utc).total_seconds()
    return int(seconds // 60)


def travel_violation_for_placements(
    snapshot: PlanningSnapshot, placements: Sequence[tuple[Period, int | None]]
) -> str | None:
    """Why one teacher's day with these (period, building) placements breaks the rule."""
    known = _ordered_known(placements)
    switches = [
        (previous, following, previous_building, following_building)
        for (previous, previous_building), (following, following_building) in pairwise(known)
        if previous_building != following_building
    ]
    if len(switches) > 1:
        return "A teacher switches building more than once in one day."
    for previous, following, _previous_building, _following_building in switches:
        gap = _switch_gap_minutes(previous, following)
        if gap < 0:
            # Overlapping lessons are already reported as RESOURCE_CONFLICT.
            continue
        if gap < snapshot.travel_minutes:
            return "A teacher has less than the school travel minutes between buildings."
    return None


def travel_intervals_for_placements(
    snapshot: PlanningSnapshot, placements: Sequence[tuple[Period, int | None]]
) -> tuple[tuple[int, int], ...]:
    """Default (earliest) travel placement intervals for one teacher day."""
    return travel_options_for_placements(snapshot, placements)[0]


def travel_options_for_placements(
    snapshot: PlanningSnapshot, placements: Sequence[tuple[Period, int | None]]
) -> tuple[tuple[tuple[int, int], ...], ...]:
    """Candidate travel placements for one teacher day (F3-D14, F3-R03).

    A valid single switch allows travel right after the previous lesson or right
    before the next one, so lunch may come before or after the trip. Days without
    a valid switch keep no occupied interval: a short gap already raises a travel
    violation and must not also shrink the lunch break.
    """
    minutes = snapshot.travel_minutes
    if minutes <= 0:
        return ((),)
    known = _ordered_known(placements)
    switches = [
        (previous, following)
        for (previous, previous_building), (following, following_building) in pairwise(known)
        if previous_building != following_building
    ]
    if len(switches) != 1:
        return ((),)
    previous, following = switches[0]
    if _switch_gap_minutes(previous, following) < minutes:
        return ((),)
    early = _minute_of_day(previous.end_local)
    late = _minute_of_day(following.start_local) - minutes
    options = [((early, early + minutes),)]
    if late != early:
        options.append(((late, late + minutes),))
    return tuple(options)


def _interval_free(intervals: Sequence[tuple[int, int]], start: int, end: int) -> bool:
    return all(not (left < end and start < right) for left, right in intervals)


def teacher_day_lunch_complies(
    snapshot: PlanningSnapshot,
    teacher_id: int,
    school_date: date,
    placements: Sequence[tuple[Period, int | None]],
) -> bool:
    """True when the teacher's day keeps a valid lunch under the school or own-lunch rule.

    Standard days require a continuous free window alongside at least one valid travel
    placement. Own-lunch days keep the teacher's chosen interval whole: it must be clear
    of every lesson and of at least one travel placement (W18, F3-R03).
    """
    rule = snapshot.lunch_rule
    if rule is None or teacher_id in snapshot.lunch_dispensed_teacher_ids:
        return True
    day = [placement for placement in placements if placement[0].school_date == school_date]
    lessons = [
        (_minute_of_day(period.start_local), _minute_of_day(period.end_local))
        for period, _building in day
    ]
    options = travel_options_for_placements(snapshot, day)
    if (teacher_id, school_date) in snapshot.teacher_lunch_days:
        if options == ((),):
            return True
        own = snapshot.teacher_lunch_intervals(teacher_id, school_date)
        if not own:
            return True
        return any(
            _interval_free(lessons, start, end)
            and any(_interval_free(option, start, end) for option in options)
            for start, end in own
        )
    return any(
        continuous_break_minutes([*lessons, *option], rule) >= rule.minimum_minutes
        for option in options
    )


def rooms_in_current_building(
    snapshot: PlanningSnapshot,
    assignment: Assignment,
    period: Period,
    rooms: Sequence[int],
    current_room: int,
) -> tuple[int, ...]:
    """Eligible rooms restricted to the current building when the class has no building.

    Without a class building on the date, two rooms of different buildings would let a
    room change move the lesson between buildings and create a travel conflict (F3-R03).
    """
    ordered = tuple(rooms)
    if snapshot.class_building_on(assignment.class_ids[0], period.school_date) is not None:
        return ordered
    if len({snapshot.room_building.get(room_id) for room_id in ordered}) <= 1:
        return ordered
    building = snapshot.room_building.get(current_room)
    pinned = tuple(room for room in ordered if snapshot.room_building.get(room) == building)
    return pinned or ordered


def pair_breaks_lunch(snapshot: PlanningSnapshot, earlier: Period, later: Period) -> bool:
    """True when a cross-building pair leaves no continuous lunch break inside the window.

    The proof considers only the pair and its travel interval: other lessons can only
    reduce the free time, so a day holding the pair fails the lunch rule. A free slot
    outside the pair's gap keeps the pair compatible (F3-R03).
    """
    rule = snapshot.lunch_rule
    if rule is None or earlier.school_date != later.school_date:
        return False
    if earlier.start_utc > later.start_utc:
        earlier, later = later, earlier
    start = earlier.start_local.hour * 60 + earlier.start_local.minute
    end = earlier.end_local.hour * 60 + earlier.end_local.minute
    later_start = later.start_local.hour * 60 + later.start_local.minute
    later_end = later.end_local.hour * 60 + later.end_local.minute
    window_start = rule.window_start_minutes
    window_end = rule.window_end_minutes
    travel = snapshot.travel_minutes
    gap_start = max(end + travel, window_start)
    gap_end = min(later_start, window_end)
    if gap_end - gap_start >= rule.minimum_minutes:
        return False
    occupied = []
    for left, right in ((start, end), (end, end + travel), (later_start, later_end)):
        if left < window_end and window_start < right:
            occupied.append((max(left, window_start), min(right, window_end)))
    occupied.sort()
    merged: list[tuple[int, int]] = []
    for left, right in occupied:
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))
    free: list[tuple[int, int]] = []
    cursor = window_start
    for left, right in merged:
        if left > cursor:
            free.append((cursor, left))
        cursor = max(cursor, right)
    if cursor < window_end:
        free.append((cursor, window_end))
    return not any(
        max(0, min(right, gap_start) - left) + max(0, right - max(left, gap_end))
        >= rule.minimum_minutes
        for left, right in free
    )


@dataclass(frozen=True)
class BuildingSwitch:
    """Two consecutive lessons of one teacher and day in different buildings."""

    previous: ScheduledLesson
    following: ScheduledLesson
    previous_building: int
    following_building: int

    @property
    def gap_minutes(self) -> int:
        seconds = (self.following.period.start_utc - self.previous.period.end_utc).total_seconds()
        return int(seconds // 60)


def building_switches(
    snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson]
) -> tuple[BuildingSwitch, ...]:
    """Consecutive lesson pairs whose known buildings differ, in chronological order."""
    ordered = sorted(
        lessons,
        key=lambda lesson: (
            lesson.period.start_utc,
            lesson.period.end_utc,
            lesson.lesson_id,
        ),
    )
    switches: list[BuildingSwitch] = []
    previous: ScheduledLesson | None = None
    previous_building: int | None = None
    for lesson in ordered:
        building = lesson_building(snapshot, lesson)
        if building is None:
            continue
        if previous is not None and building != previous_building:
            switches.append(BuildingSwitch(previous, lesson, previous_building, building))
        previous, previous_building = lesson, building
    return tuple(switches)


def day_travel_violation(
    snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson]
) -> str | None:
    """Why one teacher's day breaks the travel rule, or None when it complies."""
    return travel_violation_for_placements(
        snapshot, [(lesson.period, lesson_building(snapshot, lesson)) for lesson in lessons]
    )


def travel_occupied_options(
    snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson]
) -> tuple[tuple[tuple[int, int], ...], ...]:
    """Candidate travel placements for one teacher day (F3-D14, F3-R03)."""
    return travel_options_for_placements(
        snapshot, [(lesson.period, lesson_building(snapshot, lesson)) for lesson in lessons]
    )


def travel_occupied_intervals(
    snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson]
) -> tuple[tuple[int, int], ...]:
    """Default (earliest) travel placement intervals for one teacher day."""
    return travel_occupied_options(snapshot, lessons)[0]
