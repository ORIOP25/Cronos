"""The one block and concentration gate every builder and mover shares (Phase 4)."""

from __future__ import annotations

from bisect import bisect_left, insort
from collections.abc import Sequence
from datetime import date

from .block_shape import BlockLimits, adjacent, block_breaches, runs
from .calendar import Period
from .candidate import Assignment, PlanningSnapshot
from .candidate_validation import block_day, concentration_chains, local_interval


class BlockGate:
    """Booked lessons by assignment day, and the placed span of concentrated ones."""

    def __init__(self, snapshot: PlanningSnapshot) -> None:
        self.snapshot = snapshot
        self.rules = snapshot.school_rules.block_rules
        self.days: dict[tuple[int, date], list] = {}
        for assignment_id, day, start, end in self.rules.given:
            self.days.setdefault((assignment_id, day), []).append((start, end))
        self.earlier: dict[int, tuple[int, ...]] = {}
        self.later: dict[int, tuple[int, ...]] = {}
        for chain in concentration_chains(snapshot):
            for index, identity in enumerate(chain):
                self.earlier[identity] = chain[:index]
                self.later[identity] = chain[index + 1 :]
        # Sorted bounds of every lesson (ends) and of the editable ones (starts).
        self.ends: dict[int, list] = {}
        self.starts: dict[int, list] = {}
        self.strict = False
        # Held back by ``waits`` through all of the last walk, and so far in this one.
        self.owed: frozenset[int] = frozenset()
        self.waited: set[int] = set()
        self._day_cache: dict[tuple[int, date], tuple | None] = {}

    @classmethod
    def of(cls, snapshot: PlanningSnapshot) -> BlockGate | None:
        rules = snapshot.school_rules.block_rules if snapshot.school_rules else None
        return None if rules is None else cls(snapshot)

    def add(self, assignment_id: int, period: Period, sign: int = 1, *, fact: bool = False):
        key = (assignment_id, period.school_date)
        interval = local_interval(period)
        if sign > 0:
            self.days.setdefault(key, []).append(interval)
            insort(self.ends.setdefault(assignment_id, []), period.end_utc)
            if not fact:
                insort(self.starts.setdefault(assignment_id, []), period.start_utc)
            return
        self.days[key].remove(interval)
        _discard(self.ends[assignment_id], period.end_utc)
        if not fact:
            _discard(self.starts[assignment_id], period.start_utc)

    def context(self, assignment: Assignment, day: date):
        key = (assignment.assignment_id, day)
        if key not in self._day_cache:
            self._day_cache[key] = block_day(self.snapshot, assignment, day)
        return self._day_cache[key]

    def limits(self, assignment: Assignment, day: date) -> BlockLimits | None:
        context = self.context(assignment, day)
        return None if context is None else context[0]

    def refuses(self, assignment: Assignment, period: Period, pending: Sequence[Period] = ()):
        """True when one more lesson would break a hard block or concentration limit."""
        identity = assignment.assignment_id
        if any(
            self.ends.get(other) and self.ends[other][-1] > period.start_utc
            for other in self.earlier.get(identity, ())
        ) or any(
            self.starts.get(other) and self.starts[other][0] < period.end_utc
            for other in self.later.get(identity, ())
        ):
            return True
        context = self.context(assignment, period.school_date)
        if context is None:
            return False
        limits, slots, shapes = context
        new = local_interval(period)
        booked = self.days.get((identity, period.school_date), [])
        rows = [
            *booked,
            *(local_interval(row) for row in pending if row.school_date == period.school_date),
            new,
        ]
        return bool(block_breaches(rows, limits, slots, shapes, frozenset((new,))))

    def waits(self, identity: int, period: Period, remaining, last_eligible) -> bool:
        """A chronological pass holds the next assignment while an earlier one can grow."""
        held = any(
            remaining[other] > 0
            and last_eligible.get(other) is not None
            and last_eligible[other] >= period.start_utc
            for other in self.earlier.get(identity, ())
        )
        if held:
            self.waited.add(identity)
        else:
            self.waited.discard(identity)  # It had its turn in this walk.
        return held

    def extends(self, assignment: Assignment, period: Period) -> bool:
        """True when the lesson touches a block already booked that day."""
        context = self.context(assignment, period.school_date)
        if context is None:
            return False
        new = local_interval(period)
        return any(
            adjacent(row, new, context[1]) or adjacent(new, row, context[1])
            for row in self.days.get((assignment.assignment_id, period.school_date), ())
        )

    def stages(self) -> tuple[tuple[bool, bool], ...]:
        """(ask for whole blocks, hold the next concentrated assignment), in turn.

        Only what a walk leaves unplaced goes in shorter blocks. An assignment that was
        held asks for whole blocks in the next walk, so each assignment of a chain may
        need one more walk; only what still waits after that stops waiting for an
        earlier one that cannot grow.
        """
        held = max(map(len, self.earlier.values()), default=0)
        if not held:
            return ((True, False), (False, False))
        return ((True, True), *((False, True),) * (held + 1), (True, False), (False, False))

    def start_walk(self, strict: bool, *, last: bool) -> None:
        self.strict = strict
        self.owed = frozenset() if last else frozenset(self.waited)
        self.waited = set()

    def asks_whole_blocks(self, identity: int) -> bool:
        return self.strict or identity in self.owed

    def added_short_lessons(self, assignment: Assignment, source: Period, target: Period) -> int:
        """How many more lessons of short blocks a move from ``source`` to ``target`` leaves."""
        identity = assignment.assignment_id
        days = {
            day: list(self.days.get((identity, day), ()))
            for day in (source.school_date, target.school_date)
        }

        def short() -> int:
            return sum(self.short_lessons(assignment, day, rows) for day, rows in days.items())

        before = short()
        days[source.school_date].remove(local_interval(source))
        days[target.school_date].append(local_interval(target))
        return short() - before

    def length(self, assignment: Assignment, period: Period, remaining: int) -> int | None:
        """Lessons to book at once for whole blocks; ``None`` leaves the hour for later."""
        context = self.context(assignment, period.school_date)
        if context is None or context[0].block_min is None:
            return 1
        limits = context[0]
        minimum = limits.block_min
        left = -(-remaining // period.duration_minutes)
        longest = min(value for value in (limits.block_max, limits.day_max, left) if value)
        if self.extends(assignment, period):
            # A remainder too small for a block joins this one, or waits.
            if 0 < left - 1 < minimum:
                return left if left <= longest else None
            return 1
        if left < minimum:
            return None
        return left if 0 < left - minimum < minimum and left <= longest else minimum

    def follows(self, assignment: Assignment, previous: Period, later: Period) -> bool:
        context = self.context(assignment, previous.school_date)
        return context is not None and adjacent(
            local_interval(previous), local_interval(later), context[1]
        )

    def short_lessons(self, assignment: Assignment, day: date, intervals) -> int:
        """Lessons of the day that sit in blocks shorter than the requested one."""
        context = self.context(assignment, day)
        if context is None or context[0].block_min is None:
            return 0
        return sum(
            len(run) for run in runs(intervals, context[1]) if len(run) < context[0].block_min
        )


def _discard(rows: list, value) -> None:
    del rows[bisect_left(rows, value)]
