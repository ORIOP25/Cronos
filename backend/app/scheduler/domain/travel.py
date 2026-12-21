"""Pure building-travel rules for one teacher's school day (W18, F3-D12..D14).

No clock, database, solver or environment access lives here. The validator,
the constructors and the compaction pass call these helpers so the rule has a
single source of truth.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import time
from itertools import pairwise

from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import Assignment, PlanningSnapshot, ScheduledLesson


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
    """Local-minute intervals occupied by travel between buildings on one day."""
    minutes = snapshot.travel_minutes
    if minutes <= 0:
        return ()
    known = _ordered_known(placements)
    intervals: list[tuple[int, int]] = []
    for (previous, previous_building), (following, following_building) in pairwise(known):
        if previous_building == following_building:
            continue
        if _switch_gap_minutes(previous, following) < 0:
            continue
        end = previous.end_local
        start_minute = end.hour * 60 + end.minute
        intervals.append((start_minute, start_minute + minutes))
    return tuple(intervals)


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
    """Candidate travel placements for one teacher day (F3-D14, F3-R03).

    A valid single switch allows travel right after the previous lesson or right
    before the next one, so lunch may come before or after the trip. Days without
    a valid switch keep no occupied interval: a short gap already raises a travel
    violation and must not also shrink the lunch break.
    """
    minutes = snapshot.travel_minutes
    switches = building_switches(snapshot, lessons)
    if minutes <= 0 or len(switches) != 1 or switches[0].gap_minutes < minutes:
        return ((),)
    switch = switches[0]
    early = _minute_of_day(switch.previous.period.end_local)
    late = _minute_of_day(switch.following.period.start_local) - minutes
    options = [((early, early + minutes),)]
    if late != early:
        options.append(((late, late + minutes),))
    return tuple(options)


def travel_occupied_intervals(
    snapshot: PlanningSnapshot, lessons: Sequence[ScheduledLesson]
) -> tuple[tuple[int, int], ...]:
    """Default (earliest) travel placement intervals for one teacher day."""
    return travel_occupied_options(snapshot, lessons)[0]
