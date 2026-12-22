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
from app.scheduler.domain.class_day_shape import Interval
from app.scheduler.domain.priority_value import _local_interval
from app.scheduler.domain.role_capacity import iso_week_of
from app.scheduler.infrastructure.class_hour_gate import ClassHourGate

# Three empty grid hours between two shifts are one more than a lunch may skip (W08).
_FORBIDDEN_GAP_SLOTS = 3


def max_week_minutes(snapshot: PlanningSnapshot) -> int | None:
    rules = snapshot.school_rules
    return rules.class_hours.max_week_minutes if rules and rules.class_hours else None


def protected_class_weeks(snapshot: PlanningSnapshot) -> dict[tuple[int, tuple[int, int]], int]:
    """Protected minutes of each class and ISO week."""
    classes = {row.assignment_id: row.class_ids for row in snapshot.assignments}
    minutes: dict[tuple[int, tuple[int, int]], int] = defaultdict(int)
    for lesson in snapshot.protected_lessons:
        for class_id in classes.get(lesson.assignment_id, ()):
            week = iso_week_of(lesson.period.school_date)
            minutes[(class_id, week)] += lesson.period.duration_minutes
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
    """A quota window holds at most the daily cap of each of its school days."""
    gate = ClassHourGate.of(snapshot)
    if gate is None:
        return
    for (class_id, window), dates in sorted(dates_by_class_window.items()):
        caps = [gate.shape(class_id, day)[0].max_day for day in dates]
        if None not in caps:
            model.Add(sum(load_terms[("class", class_id, window)]) <= sum(caps))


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
    def overlapping(start: int, end: int) -> list[Any]:
        return [variable for (left, right), variable in rows if left < end and start < right]

    free = []
    for start, end in turns:
        taken = overlapping(start, end)
        if any(type(variable) is int for variable in taken):
            continue
        flag = model.NewBoolVar("")
        for variable in taken:
            model.Add(flag + variable <= 1)
        free.append(flag)
    if not free:
        return  # Protected lessons took every turn: a fact, not something to solve.
    model.AddBoolOr(free)
    hours = sorted(slots)
    for first in range(len(hours) - _FORBIDDEN_GAP_SLOTS + 1):
        start, end = hours[first][0], hours[first + _FORBIDDEN_GAP_SLOTS - 1][1]
        if not any(start < turn_end and turn_start < end for turn_start, turn_end in turns):
            continue
        before = [variable for (_, right), variable in rows if right <= start]
        after = [variable for (left, _), variable in rows if left >= end]
        inside = overlapping(start, end)
        if any(type(variable) is int for variable in inside):
            continue
        for earlier in before:
            for later in after:
                # Not (earlier and later and an empty gap).
                clause = [v.Not() for v in (earlier, later) if type(v) is not int]
                if clause:  # Two protected lessons around a gap are a fact.
                    model.AddBoolOr([*clause, *inside])
