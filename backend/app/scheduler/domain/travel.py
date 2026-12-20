"""Pure building-travel rules for one teacher's school day (W18, F3-D12..D14).

No clock, database, solver or environment access lives here. The validator,
the constructors and the compaction pass call these helpers so the rule has a
single source of truth.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import time

from app.scheduler.domain.candidate import PlanningSnapshot, ScheduledLesson


def _minute_of_day(value: time) -> int:
    return value.hour * 60 + value.minute


def lesson_building(snapshot: PlanningSnapshot, lesson: ScheduledLesson) -> int | None:
    """Building where the lesson happens: its room, then its class, then the period."""
    building_id = snapshot.room_building.get(lesson.room_id)
    if building_id is not None:
        return building_id
    assignment = snapshot.assignment_for(lesson.assignment_id)
    if assignment is not None:
        buildings = {
            snapshot.class_building_on(class_id, lesson.period.school_date)
            for class_id in assignment.class_ids
        }
        if len(buildings) == 1:
            only = next(iter(buildings))
            if only is not None:
                return only
    return lesson.period.building_id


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
    switches = building_switches(snapshot, lessons)
    if len(switches) > 1:
        return "A teacher switches building more than once in one day."
    for switch in switches:
        gap = switch.gap_minutes
        if gap < 0:
            # Overlapping lessons are already reported as RESOURCE_CONFLICT.
            continue
        if gap < snapshot.travel_minutes:
            return "A teacher has less than the school travel minutes between buildings."
    return None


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
