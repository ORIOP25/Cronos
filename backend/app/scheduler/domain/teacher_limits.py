"""How much of each teacher week limit is used (W11).

One tracker answers for the validator, the shortfalls and every engine step that
adds or moves a lesson, so they cannot disagree. A joint lesson counts once.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from typing import Any

from app.scheduler.domain.rule_primitives import SchoolRuleSet, TeacherWeekLimit


class TeacherWeeks:
    def __init__(self, limits: Sequence[TeacherWeekLimit]) -> None:
        self.limits = tuple(limits)
        self._at: dict[tuple[int, date], list[int]] = {}
        for index, limit in enumerate(self.limits):
            for day in limit.days:
                self._at.setdefault((limit.teacher_id, day), []).append(index)
        # Minutes per date of each limit.
        self._used: list[Counter[date]] = [Counter() for _ in self.limits]

    @classmethod
    def of(cls, rules: SchoolRuleSet | None) -> TeacherWeeks | None:
        """``None`` without teacher limits, so a school without them pays nothing."""
        return cls(rules.teacher_limits) if rules and rules.teacher_limits else None

    def _counting(self, teacher_id: int, class_ids: Iterable[int], day: date) -> Iterable[int]:
        return (
            index
            for index in self._at.get((teacher_id, day), ())
            if self.limits[index].counts(class_ids)
        )

    def add(
        self, teacher_id: int, class_ids: Iterable[int], day: date, minutes: int, sign: int = 1
    ) -> None:
        for index in self._counting(teacher_id, class_ids, day):
            self._used[index][day] += sign * minutes

    def minutes(self, index: int) -> int:
        return sum(self._used[index].values())

    def days(self, index: int) -> frozenset[date]:
        return frozenset(day for day, minutes in self._used[index].items() if minutes > 0)

    def refusing(
        self,
        teacher_id: int,
        class_ids: Sequence[int],
        day: date,
        minutes: int,
        pending: Sequence[tuple[Sequence[int], date, int]] = (),
    ) -> TeacherWeekLimit | None:
        """The limit that one more lesson would break, with ``pending`` not yet added."""
        for index in self._counting(teacher_id, class_ids, day):
            limit = self.limits[index]
            extra = [row for row in pending if row[1] in limit.days and limit.counts(row[0])]
            if limit.max_minutes is not None:
                total = self.minutes(index) + minutes + sum(row[2] for row in extra)
                if total > limit.max_minutes:
                    return limit
            if limit.max_days is not None:
                used = self.days(index) | {row[1] for row in extra}
                if day not in used and len(used) >= limit.max_days:
                    return limit
        return None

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

    def wants(self, teacher_id: int, class_ids: Iterable[int], day: date) -> bool:
        """True while a minimum that this lesson would feed is not met."""
        return any(
            (minimum := self.limits[index].min_minutes) is not None
            and self.minutes(index) < minimum
            for index in self._counting(teacher_id, class_ids, day)
        )

    def state(self) -> tuple:
        """Deterministic picture of the usage, for cache keys."""
        return tuple(
            (index, tuple(sorted((day.isoformat(), value) for day, value in used.items() if value)))
            for index, used in enumerate(self._used)
            if used
        )


def remaining_limits(
    limits: Sequence[TeacherWeekLimit], given: Sequence[tuple[int, Sequence[int], date, int]]
) -> tuple[TeacherWeekLimit, ...]:
    """What is left of each limit after the lessons already given (W11).

    ``given`` holds ``(teacher_id, class_ids, day, minutes)``, one row per lesson.
    Hours go down; a day already used leaves a day limit, because another lesson
    on it costs nothing; a minimum that is met disappears.
    """
    if not given:
        return tuple(limits)
    weeks = TeacherWeeks(limits)
    for row in given:
        weeks.add(*row)
    remaining = []
    for index, limit in enumerate(weeks.limits):
        used = weeks.minutes(index)
        if not used:
            remaining.append(limit)
            continue
        minimum, maximum, days = limit.min_minutes, limit.max_minutes, limit.days
        max_days = limit.max_days
        if minimum is not None:
            minimum = max(0, minimum - used) or None
        if maximum is not None:
            maximum = max(0, maximum - used)
        if max_days is not None:
            taken = weeks.days(index)
            days = tuple(day for day in days if day not in taken)
            max_days = max(0, max_days - len(taken))
        if days and (minimum, maximum, max_days) != (None, None, None):
            remaining.append(
                replace(
                    limit,
                    days=days,
                    min_minutes=minimum,
                    max_minutes=maximum,
                    max_days=max_days,
                )
            )
    return tuple(remaining)
