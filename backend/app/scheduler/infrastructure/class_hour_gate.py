"""Class hour limits and lunch turns as constructor gates (W08, W10).

The short day is not a gate, because every class day starts short; the repair in
``class_day_repair`` handles it. All questions are answered from the running
state of one class day and one class ISO week, never from a scan of the lessons.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from datetime import date

from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import PlanningSnapshot
from app.scheduler.domain.candidate_validation import class_day_shape
from app.scheduler.domain.class_day_shape import DayShape, Interval, day_reasons, within_minutes
from app.scheduler.domain.pins import open_pins
from app.scheduler.domain.priority_value import _local_interval
from app.scheduler.domain.role_capacity import iso_week_of


class ClassHourGate:
    def __init__(self, snapshot: PlanningSnapshot) -> None:
        rules = snapshot.school_rules.class_hours
        self.snapshot = snapshot
        self.max_week = rules.max_week_minutes
        self.week_minutes: dict[tuple[int, tuple[int, int]], int] = defaultdict(
            int, rules.given_minutes()
        )
        self._shapes: dict[tuple[int, date], tuple[DayShape, tuple[Interval, ...]]] = {}
        self._gate_shapes: dict[tuple[int, date], DayShape] = {}
        # Only a pin books a lesson ahead of the walk.
        self._pinned_days = frozenset(
            (class_id, pin.periods[0].school_date)
            for pin in open_pins(snapshot)
            for assignment_id in pin.assignment_ids
            for class_id in snapshot.assignment_for(assignment_id).class_ids
        )

    @classmethod
    def of(cls, snapshot: PlanningSnapshot) -> ClassHourGate | None:
        """``None`` without class hour rules, so those schools pay nothing."""
        rules = snapshot.school_rules
        return cls(snapshot) if rules is not None and rules.class_hours is not None else None

    def shape(self, class_id: int, day: date) -> tuple[DayShape, tuple[Interval, ...]]:
        """``class_day_shape``, memoised."""
        key = (class_id, day)
        if key not in self._shapes:
            self._shapes[key] = class_day_shape(self.snapshot, class_id, day)
        return self._shapes[key]

    def has_turns(self, class_id: int, day: date) -> bool:
        """The turns of the day's building replace the school lunch rule for the class."""
        return bool(self.shape(class_id, day)[0].turns)

    def add(self, class_ids: Sequence[int], period: Period, sign: int = 1) -> None:
        week = iso_week_of(period.school_date)
        for class_id in class_ids:
            self.week_minutes[(class_id, week)] += sign * period.duration_minutes

    def refuses(
        self,
        class_id: int,
        period: Period,
        day_intervals: Sequence[Interval],
        pending_week_minutes: int = 0,
    ) -> bool:
        """True when the period would break a cap or leave the day without its lunch turn.

        ``day_intervals`` are the class's booked local intervals of that date. A lunch
        longer than allowed counts only its hours before the period: the constructors
        walk forward in time, so later hours can still be filled. Where a lesson is
        already booked later on a day with a pin, the whole day is judged.
        """
        if self.max_week is not None:
            used = self.week_minutes[(class_id, iso_week_of(period.school_date))]
            if used + pending_week_minutes + period.duration_minutes > self.max_week:
                return True
        shape, slots = self.shape(class_id, period.school_date)
        if shape.max_day is None and not shape.turns:
            return False
        new = _local_interval(period)
        intervals = [*day_intervals, new]
        if not within_minutes(intervals, shape.max_day):
            return True
        if not shape.turns:
            return False
        key = (class_id, period.school_date)
        if key not in self._gate_shapes:
            self._gate_shapes[key] = replace(shape, short_day=None)
        if key in self._pinned_days and any(start >= new[1] for start, _ in day_intervals):
            past = slots
        else:
            past = [slot for slot in slots if slot[1] <= new[0]]
        return bool(day_reasons(intervals, past, self._gate_shapes[key]))
