"""Lessons at a fixed time ("Aula em hora marcada"): the only definition of a pin.

Constructors, repair, compaction, validator, models and shortfalls read pins here:

- ``open_pins(snapshot)``: the pins that can still be planned, by date and start, each
  with its open periods, its usable alternatives and the lessons still to give.
- ``pins_at(snapshot, period)``: the open pins that ask for this time.
- ``pin_wants(snapshot, booked, assignment_id, period)``: a pin still asks for this
  lesson, which is not booked yet.
- ``is_pinned(snapshot, booked, assignment_id, period)``: without this booked lesson a
  pin would have fewer than it asks, so it counts as fixed and is not moved.
- ``place_pins(snapshot, assignment_id, period)``: the open pins that put it in a place.
- ``pin_shortfalls(snapshot, candidate)``: ``(open pin, missing minutes)``.

A pin is a request: it never makes a proposal invalid. A school without pins pays nothing.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import date, time

from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    CandidateSchedule,
    LessonInterval,
    PlanningSnapshot,
    ScheduledLesson,
    is_physically_protected,
)
from app.scheduler.domain.rule_primitives import Pin

_Time = tuple[date, time, time]
#: The local intervals of the booked lessons, by assignment and day.
Booked = Mapping[tuple[int, date], Sequence[tuple[int, int]]]


def period_time(period: Period) -> _Time:
    return period.school_date, period.start_local, period.end_local


def _all_pins(snapshot: PlanningSnapshot) -> tuple[Pin, ...]:
    return snapshot.school_rules.pins if snapshot.school_rules else ()


def _can_teach(snapshot: PlanningSnapshot, assignment_id: int, day: date) -> bool:
    assignment = snapshot.assignment_for(assignment_id)
    return (
        assignment is not None
        and not snapshot.teacher_is_inactive(assignment.teacher_id)
        and day <= snapshot.assignment_end_date(assignment)
        and not any(snapshot.blocked_on(class_id, day) for class_id in assignment.class_ids)
    )


def _open_pins(snapshot: PlanningSnapshot) -> tuple[Pin, ...]:
    protected = {(row.assignment_id, period_time(row.period)) for row in snapshot.protected_lessons}
    found = []
    for pin in _all_pins(snapshot):
        day = pin.periods[0].school_date
        usable = tuple(row for row in pin.assignment_ids if _can_teach(snapshot, row, day))
        given = [
            period
            for period in pin.periods
            if any((row, period_time(period)) in protected for row in pin.assignment_ids)
        ]
        free = tuple(
            period
            for period in pin.periods
            if period not in given and not is_physically_protected(snapshot, period)
        )
        lessons = pin.lessons - len(given)
        if len(free) < len(pin.periods):
            # What the closed periods can no longer hold is not asked any more.
            lessons = min(lessons, len(free))
        if usable and free and lessons > 0:
            found.append(replace(pin, assignment_ids=usable, periods=free, lessons=lessons))
    return tuple(sorted(found, key=lambda row: (row.periods[0].start_utc, row.periods[-1].end_utc)))


def open_pins(snapshot: PlanningSnapshot) -> tuple[Pin, ...]:
    return snapshot.memoized(_open_pins) if _all_pins(snapshot) else ()


def _open_by_time(snapshot: PlanningSnapshot) -> dict[_Time, tuple[Pin, ...]]:
    found: dict[_Time, list[Pin]] = defaultdict(list)
    for pin in open_pins(snapshot):
        for period in pin.periods:
            found[period_time(period)].append(pin)
    return {key: tuple(rows) for key, rows in found.items()}


def pins_at(snapshot: PlanningSnapshot, period: Period) -> tuple[Pin, ...]:
    if not _all_pins(snapshot):
        return ()
    return snapshot.memoized(_open_by_time).get(period_time(period), ())


def place_pins(snapshot: PlanningSnapshot, assignment_id: int, period: Period) -> tuple[Pin, ...]:
    """The open pins that ask this assignment to have this lesson in a place (S20)."""
    rules = snapshot.school_rules
    if rules is None or not rules.has_places:
        return ()
    return tuple(
        pin
        for pin in pins_at(snapshot, period)
        if pin.room_ids and assignment_id in pin.assignment_ids
    )


def booked_intervals(lessons: Iterable[ScheduledLesson]) -> Booked:
    booked: defaultdict[tuple[int, date], list[tuple[int, int]]] = defaultdict(list)
    for lesson in lessons:
        day = lesson.period.school_date
        booked[(lesson.assignment_id, day)].append(LessonInterval.of(lesson.period))
    return booked


def _given(pin: Pin, booked: Booked) -> int:
    """The booked lessons of the pin's assignments inside its window."""
    return sum(
        LessonInterval.of(period) in booked.get((assignment_id, period.school_date), ())
        for period in pin.periods
        for assignment_id in pin.assignment_ids
    )


def pin_wants(
    snapshot: PlanningSnapshot, booked: Booked, assignment_id: int, period: Period
) -> bool:
    return any(
        assignment_id in pin.assignment_ids and _given(pin, booked) < pin.lessons
        for pin in pins_at(snapshot, period)
    )


def is_pinned(
    snapshot: PlanningSnapshot, booked: Booked, assignment_id: int, period: Period
) -> bool:
    return any(
        assignment_id in pin.assignment_ids and _given(pin, booked) <= pin.lessons
        for pin in pins_at(snapshot, period)
    )


def pin_shortfalls(
    snapshot: PlanningSnapshot, candidate: CandidateSchedule
) -> tuple[tuple[Pin, int], ...]:
    """What each open pin did not get, in minutes.

    A pin whose assignments have nothing left to place and whose date is after their
    last lesson is not judged: the hours are all given.
    """
    pins = open_pins(snapshot)
    if not pins:
        return ()
    taught: dict[int, set[_Time]] = defaultdict(set)
    last: dict[int, date] = {}
    for lesson in candidate.lessons:
        taught[lesson.assignment_id].add(period_time(lesson.period))
        day = lesson.period.school_date
        last[lesson.assignment_id] = max(day, last.get(lesson.assignment_id, day))
    pending = {row.assignment_id for row in candidate.unplaced}
    found = []
    for pin in pins:
        given = {time_ for row in pin.assignment_ids for time_ in taught.get(row, ())}
        empty = [period for period in pin.periods if period_time(period) not in given]
        missing = pin.lessons - (len(pin.periods) - len(empty))
        day = pin.periods[0].school_date
        judged = not pending.isdisjoint(pin.assignment_ids) or any(
            day <= last[row] for row in pin.assignment_ids if row in last
        )
        if missing <= 0 or not judged:
            continue
        minutes = sum(period.duration_minutes for period in empty[:missing])
        # More lessons asked than the window holds: each extra one is a usual lesson.
        minutes += max(0, missing - len(empty)) * pin.periods[0].duration_minutes
        found.append((pin, minutes))
    return tuple(found)
