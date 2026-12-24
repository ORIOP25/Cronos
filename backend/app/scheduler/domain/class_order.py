"""The order of the classes of one teacher (W20): share hours, or come first.

One measure answers for both constructors, the annual quota plan and the tests.
These rules only order choices: they never refuse a lesson.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any

from app.scheduler.domain.role_capacity import iso_week_of
from app.scheduler.domain.rule_primitives import ClassOrder, SchoolRuleSet


class ClassTurns:
    def __init__(self, orders: Sequence[ClassOrder]) -> None:
        self.balances = tuple(row for row in orders if row.max_difference_minutes is not None)
        self._priorities: dict[tuple[int, date], set[int]] = {}
        for row in orders:
            if row.max_difference_minutes is None:
                for day in row.days:
                    self._priorities.setdefault((row.teacher_id, day), set()).update(row.class_ids)
        self._at: dict[tuple[int, date], list[int]] = {}
        for index, row in enumerate(self.balances):
            for day in row.days:
                self._at.setdefault((row.teacher_id, day), []).append(index)
        # Minutes per (class, ISO week) of each balance rule, on the rule's days.
        self._used: list[Counter[tuple[int, tuple[int, int]]]] = [Counter() for _ in self.balances]

    @classmethod
    def of(cls, rules: SchoolRuleSet | None) -> ClassTurns | None:
        """``None`` without these rules, so a school without them pays nothing."""
        return cls(rules.class_orders) if rules and rules.class_orders else None

    def in_force(self, teacher_id: int, day: date) -> bool:
        return (teacher_id, day) in self._at or (teacher_id, day) in self._priorities

    def add(
        self, teacher_id: int, class_ids: Iterable[int], day: date, minutes: int, sign: int = 1
    ) -> None:
        week = iso_week_of(day)
        for index in self._at.get((teacher_id, day), ()):
            for class_id in class_ids:
                if class_id in self.balances[index].class_ids:
                    self._used[index][(class_id, week)] += sign * minutes

    def add_lessons(self, lessons: Iterable, assignments: Mapping[int, Any]) -> None:
        """Count lessons; ``assignments`` are those of the snapshot, by identity."""
        for lesson in lessons:
            assignment = assignments.get(lesson.assignment_id)
            if assignment is not None:
                self.add(
                    lesson.teacher_id or assignment.teacher_id,
                    assignment.class_ids,
                    lesson.period.school_date,
                    lesson.period.duration_minutes,
                )

    def rank(
        self, teacher_id: int, class_ids: Sequence[int], day: date, minutes: int
    ) -> tuple[int, int]:
        """Lower goes first: ``(minutes above a balance, 1 when behind a priority)``."""
        week = iso_week_of(day)
        above = 0
        for index in self._at.get((teacher_id, day), ()):
            rule, used = self.balances[index], self._used[index]
            # Every class of a joint lesson gets the minutes, so compare the week after it.
            after = {
                class_id: used[(class_id, week)] + (minutes if class_id in class_ids else 0)
                for class_id in rule.class_ids
            }
            for class_id in class_ids:
                if class_id in after:
                    least = min(value for other, value in after.items() if other != class_id)
                    above += max(0, after[class_id] - least - rule.max_difference_minutes)
        first = self._priorities.get((teacher_id, day))
        behind = 1 if first and first.isdisjoint(class_ids) else 0
        return above, behind

    def excess(self) -> dict[tuple[int, tuple[int, int]], int]:
        """Minutes above the allowed difference per (balance rule, ISO week) counted so far."""
        result = {}
        for index, (rule, used) in enumerate(zip(self.balances, self._used, strict=True)):
            for week in sorted({week for (_class, week), minutes in used.items() if minutes}):
                values = [used[(class_id, week)] for class_id in rule.class_ids]
                above = max(values) - min(values) - rule.max_difference_minutes
                result[(index, week)] = max(0, above)
        return result


def balance_excess(
    rules: SchoolRuleSet | None, lessons: Iterable, assignments: Mapping[int, Any]
) -> dict[tuple[int, tuple[int, int]], int]:
    """The measure of a finished timetable, on the same counting as the constructors."""
    turns = ClassTurns.of(rules)
    if turns is None:
        return {}
    turns.add_lessons(lessons, assignments)
    return turns.excess()
