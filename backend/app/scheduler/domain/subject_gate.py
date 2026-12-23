"""The one subject gate every builder and mover shares (Phase 4, F4-R14, R23, R33, R44).

Module holds depend on the credit position of each editable lesson in its
assignment. Simultaneous limits count the true peak concurrency of UTC lesson
intervals across all buildings. Facts never break a hold and any excess only
facts make is not refused.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

from .calendar import Period
from .candidate import Assignment, PlanningSnapshot
from .rule_primitives import ModuleHold, SimultaneousLimit


class SubjectGate:
    """Module holds and simultaneous limits of one snapshot."""

    def __init__(self, snapshot: PlanningSnapshot) -> None:
        self.snapshot = snapshot
        rules = snapshot.school_rules
        assert rules is not None
        self.rules = rules
        grouped: dict[int, list[ModuleHold]] = defaultdict(list)
        for hold in rules.module_holds:
            grouped[hold.assignment_id].append(hold)
        self._holds = {key: tuple(rows) for key, rows in grouped.items()}
        self._limits_by_assignment: dict[int, list[SimultaneousLimit]] = defaultdict(list)
        for limit in rules.simultaneous_limits:
            for identity in limit.assignment_ids:
                self._limits_by_assignment[identity].append(limit)
        self._placed: dict[int, list[Period]] = defaultdict(list)
        self._facts: dict[int, list[Period]] = defaultdict(list)
        self._ranges: dict[int, dict[int, tuple[int, int]]] = {}
        self._base: dict[int, int] = {}

    @classmethod
    def of(cls, snapshot: PlanningSnapshot) -> SubjectGate | None:
        rules = snapshot.school_rules
        if rules is None or not (rules.module_holds or rules.simultaneous_limits):
            return None
        return cls(snapshot)

    def add(self, assignment_id: int, period: Period, sign: int = 1, *, fact: bool = False) -> None:
        rows = self._facts if fact else self._placed
        if sign > 0:
            rows[assignment_id].append(period)
            return
        if period in rows[assignment_id]:
            rows[assignment_id].remove(period)
        else:
            other = self._placed if fact else self._facts
            if period in other[assignment_id]:
                other[assignment_id].remove(period)

    def refuses(
        self, assignment: Assignment, period: Period, pending: Sequence[Period] = ()
    ) -> bool:
        return (
            self._hold_breach(
                assignment, [*self._placed[assignment.assignment_id], period, *pending]
            )
            is not None
            or self._limit_breach(assignment, [period, *pending]) is not None
        )

    def refuses_removal(self, assignment: Assignment, period: Period) -> bool:
        identity = assignment.assignment_id
        if not self._holds.get(identity) or period not in self._placed[identity]:
            return False
        remaining = list(self._placed[identity])
        remaining.remove(period)
        return self._hold_breach(assignment, remaining) is not None

    def refusal_sentence(
        self, assignment: Assignment, period: Period, pending: Sequence[Period] = ()
    ) -> str | None:
        hold = self._hold_breach(
            assignment, [*self._placed[assignment.assignment_id], period, *pending]
        )
        if hold is not None:
            return hold.sentence
        limit = self._limit_breach(assignment, [period, *pending])
        return None if limit is None else limit.sentence

    # ------------------------------------------------------------------ holds

    def _module_ranges(self, assignment: Assignment) -> dict[int, tuple[int, int]]:
        identity = assignment.assignment_id
        if identity not in self._ranges:
            ranges: dict[int, tuple[int, int]] = {}
            cursor = 0
            for module in sorted(assignment.modules, key=lambda row: row.sequence):
                ranges[module.module_id] = (cursor, cursor + module.required_minutes)
                cursor += module.required_minutes
            self._ranges[identity] = ranges
        return self._ranges[identity]

    def _base_credit(self, assignment_id: int) -> int:
        if assignment_id not in self._base:
            self._base[assignment_id] = sum(
                self.snapshot.executed_for(assignment_id).values()
            ) + sum(
                lesson.credit_minutes
                for lesson in self.snapshot.protected_lessons
                if lesson.assignment_id == assignment_id
            )
        return self._base[assignment_id]

    def _hold_breach(self, assignment: Assignment, editable: Sequence[Period]) -> ModuleHold | None:
        identity = assignment.assignment_id
        holds = self._holds.get(identity)
        if not holds:
            return None
        ranges = self._module_ranges(assignment)
        cursor = self._base_credit(identity)
        for period in sorted(
            editable, key=lambda row: (row.school_date, row.start_utc, row.end_utc)
        ):
            high = cursor + period.duration_minutes
            for hold in self.rules.module_holds_on(identity, period.school_date):
                start, end = ranges[hold.module_id]
                if cursor < end and start < high:
                    return hold
            cursor = high
        return None

    # ------------------------------------------------------------------ limits

    def _limit_breach(
        self, assignment: Assignment, added: Sequence[Period]
    ) -> SimultaneousLimit | None:
        identity = assignment.assignment_id
        for limit in self._limits_by_assignment.get(identity, ()):
            new = [row for row in added if row.school_date in limit.days]
            if not new:
                continue
            if self._exceeds(limit, new):
                return limit
        return None

    def _exceeds(self, limit: SimultaneousLimit, new: Sequence[Period]) -> bool:
        events: dict[datetime, list[int]] = defaultdict(lambda: [0, 0])
        for other_id in limit.assignment_ids:
            for row in (*self._placed.get(other_id, ()), *self._facts.get(other_id, ())):
                if row.school_date in limit.days:
                    events[row.start_utc][0] += 1
                    events[row.end_utc][0] -= 1
        for row in new:
            events[row.start_utc][1] += 1
            events[row.end_utc][1] -= 1
        active_existing = active_new = 0
        for moment in sorted(events):
            existing_delta, new_delta = events[moment]
            active_existing += existing_delta
            active_new += new_delta
            if active_new > 0 and active_existing + active_new > limit.maximum:
                return True
        return False
