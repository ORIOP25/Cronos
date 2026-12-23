"""Class hour limits and lunch turns as linear constraints of the CP models (W08, W10).

The short day stays out of both models on purpose: its accepted exceptions depend
on the whole timetable, so ``class_day_repair`` handles it after placement.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import PlanningSnapshot
from app.scheduler.domain.class_day_shape import DayShape, Interval
from app.scheduler.domain.priority_value import _local_interval
from app.scheduler.domain.role_capacity import iso_week_of
from app.scheduler.infrastructure.class_hour_gate import ClassHourGate

# Three empty grid hours between two shifts are one more than a lunch may skip (W08).
_FORBIDDEN_GAP_SLOTS = 3


def max_week_minutes(snapshot: PlanningSnapshot) -> int | None:
    rules = snapshot.school_rules
    return rules.class_hours.max_week_minutes if rules and rules.class_hours else None


def protected_class_days(snapshot: PlanningSnapshot) -> dict[tuple[int, date], int]:
    """Protected minutes of each class and date."""
    classes = {row.assignment_id: row.class_ids for row in snapshot.assignments}
    minutes: dict[tuple[int, date], int] = defaultdict(int)
    for lesson in snapshot.protected_lessons:
        for class_id in classes.get(lesson.assignment_id, ()):
            minutes[(class_id, lesson.period.school_date)] += lesson.period.duration_minutes
    return minutes


def protected_class_weeks(snapshot: PlanningSnapshot) -> dict[tuple[int, tuple[int, int]], int]:
    """Protected and already given minutes of each class and ISO week."""
    rules = snapshot.school_rules.class_hours if snapshot.school_rules else None
    minutes: dict[tuple[int, tuple[int, int]], int] = defaultdict(
        int, rules.given_minutes() if rules else {}
    )
    for (class_id, day), total in protected_class_days(snapshot).items():
        minutes[(class_id, iso_week_of(day))] += total
    return minutes


def add_week_caps(
    model: Any,
    snapshot: PlanningSnapshot,
    terms_by_class_week: Mapping[tuple[int, tuple[int, int]], Sequence[tuple[int, Any]]],
    used: Mapping[tuple[int, tuple[int, int]], int],
) -> None:
    """``terms`` are ``(minutes, variable)``; ``used`` is what other windows already took."""
    cap = max_week_minutes(snapshot)
    if cap is None:
        return
    protected = protected_class_weeks(snapshot)
    for key, terms in sorted(terms_by_class_week.items()):
        budget = max(0, cap - protected.get(key, 0) - used.get(key, 0))
        model.Add(sum(minutes * variable for minutes, variable in terms) <= budget)


def add_window_day_caps(
    model: Any,
    snapshot: PlanningSnapshot,
    load_terms: Mapping[tuple[str, int, int], Sequence[Any]],
    dates_by_class_window: Mapping[tuple[int, int], set[date]],
) -> None:
    """A quota window holds at most what each of its school days can hold."""
    gate = ClassHourGate.of(snapshot)
    if gate is None:
        return
    protected = protected_class_days(snapshot)
    for (class_id, window), dates in sorted(dates_by_class_window.items()):
        caps = [
            _day_capacity(*gate.shape(class_id, day), protected.get((class_id, day), 0))
            for day in dates
        ]
        if None not in caps:
            model.Add(sum(load_terms[("class", class_id, window)]) <= sum(caps))


def add_week_part_caps(
    model: Any,
    snapshot: PlanningSnapshot,
    terms: Mapping[tuple[int, tuple[int, int], int], Sequence[tuple[int, Any]]],
    periods: Mapping[tuple[int, tuple[int, int], int], set[Period]],
) -> None:
    """The part of an ISO week inside one window holds only the hours of its own days.

    Without it a week split between two windows could be planned beyond what its
    days can take, and the detailed placement of the later window has no solution.
    """
    gate = ClassHourGate.of(snapshot)
    if gate is None:
        return
    protected = protected_class_days(snapshot)
    for key, rows in sorted(terms.items()):
        class_id = key[0]
        minutes: dict[date, int] = defaultdict(int)
        for period in periods[key]:
            minutes[period.school_date] += period.duration_minutes
        bound = 0
        for day, total in minutes.items():
            fixed = protected.get((class_id, day), 0)
            capacity = _day_capacity(*gate.shape(class_id, day), fixed)
            bound += total if capacity is None else min(total, capacity)
        model.Add(sum(duration * variable for duration, variable in rows) <= bound)


def _day_capacity(shape: DayShape, slots: Sequence[Interval], protected: int) -> int | None:
    """The minutes new lessons can use: the daily cap without the protected lessons.

    A day with turns also loses the hours of its cheapest turn.
    """
    max_day = None if shape.max_day is None else max(0, shape.max_day - protected)
    if not shape.turns:
        return max_day
    lunch = min(
        sum(end - start for start, end in slots if start < turn_end and turn_start < end)
        for turn_start, turn_end in shape.turns
    )
    capacity = sum(end - start for start, end in slots) - lunch
    return capacity if max_day is None else min(max_day, capacity)


def add_day_rules(
    model: Any,
    gate: ClassHourGate,
    class_id: int,
    day: date,
    rows: Sequence[tuple[Period, Any]],
) -> None:
    """The daily cap and lunch turns of one class day; a protected row carries ``1``."""
    shape, slots = gate.shape(class_id, day)
    editable = [(period, variable) for period, variable in rows if type(variable) is not int]
    if not editable:
        return
    if shape.max_day is not None:
        fixed = sum(period.duration_minutes for period, variable in rows if type(variable) is int)
        model.Add(
            sum(period.duration_minutes * variable for period, variable in editable)
            <= max(0, shape.max_day - fixed)
        )
    if shape.turns:
        _add_turns(model, shape.turns, slots, [(_local_interval(p), v) for p, v in rows])


def _add_turns(
    model: Any,
    turns: Sequence[Interval],
    slots: Sequence[Interval],
    rows: Sequence[tuple[Interval, Any]],
) -> None:
    """A day with an editable lesson needs a free turn that is one-sided or short (W08).

    That is exactly what ``day_reasons`` accepts. The clauses run over one occupancy
    literal per grid hour, so their number does not grow with the assignments.
    """
    by_hour: dict[Interval, list[Any]] = defaultdict(list)
    for interval, variable in rows:
        by_hour[interval].append(variable)
    occupied: dict[Interval, Any] = {}
    editable: list[Any] = []
    for interval, variables in sorted(by_hour.items()):
        if any(type(variable) is int for variable in variables):
            occupied[interval] = model.NewConstant(1)
            continue
        occupied[interval] = model.NewBoolVar("")
        model.AddMaxEquality(occupied[interval], variables)
        editable.append(occupied[interval])

    def any_of(literals: Sequence[Any]) -> Any:
        flag = model.NewBoolVar("")
        for literal in literals:
            model.AddImplication(literal, flag)
        return flag

    def overlapping(start: int, end: int) -> list[Any]:
        return [flag for (left, right), flag in occupied.items() if left < end and start < right]

    hours = sorted(slots)
    spans = [
        (hours[first][0], hours[first + _FORBIDDEN_GAP_SLOTS - 1][1])
        for first in range(len(hours) - _FORBIDDEN_GAP_SLOTS + 1)
    ]
    before: dict[int, Any] = {}
    after: dict[int, Any] = {}
    usable = []
    for turn_start, turn_end in turns:
        free = model.NewBoolVar("")
        for flag in overlapping(turn_start, turn_end):
            model.AddImplication(free, flag.Not())
        usable.append(free)
        # A gap holding the turn and three grid hours, between two lessons, is too long.
        for first_start, last_end in spans:
            start, end = min(first_start, turn_start), max(last_end, turn_end)
            if start not in before:
                before[start] = any_of([f for (_, r), f in occupied.items() if r <= start])
            if end not in after:
                after[end] = any_of([f for (left, _), f in occupied.items() if left >= end])
            model.AddBoolOr(
                [free.Not(), before[start].Not(), after[end].Not(), *overlapping(start, end)]
            )
    # Protected lessons alone are a fact: the rule binds only a day with editable lessons.
    model.AddBoolOr([any_of(editable).Not(), *usable])
