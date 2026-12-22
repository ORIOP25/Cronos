"""Bounded repair of the class days that are short without an accepted reason (W10).

Every class day starts short, so the minimum cannot gate a single placement. After
a timetable exists, each unexcused short day is completed with lessons from the
class's latest days, or its lessons move to other days of the class; what still
cannot comply is left unplaced, which the diagnostics report as ``SHORT_DAY``.
Moves go through the recovery pass, so every hard rule and gate applies to them.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from math import inf

from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import CandidateSchedule, PlanningSnapshot
from app.scheduler.domain.candidate_validation import ValidationViolationCode as Code
from app.scheduler.domain.candidate_validation import accepted_short_days, day_violations
from app.scheduler.domain.class_day_shape import day_reasons

# ponytail: two fixing rounds, then whatever is still short is released. Raise it only
# if a real school shows lessons unplaced that a third round would keep.
_FIXING_ROUNDS = 2
# Lessons are borrowed from this many of the class's latest days, which bounds the search.
_DONOR_DAYS = 10


def repair_short_days(
    snapshot: PlanningSnapshot, periods: tuple[Period, ...], candidate: CandidateSchedule
) -> CandidateSchedule:
    """The candidate itself when it has no unexcused short day."""
    rules = snapshot.school_rules.class_hours if snapshot.school_rules else None
    if rules is None or rules.short_day is None or not _short_days(snapshot, candidate):
        return candidate
    return _Repair(snapshot, periods, candidate).run()


def _short_days(snapshot: PlanningSnapshot, candidate: CandidateSchedule) -> list[tuple[int, date]]:
    """``(class, date)`` rows the validator would reject, in date order."""
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    days = defaultdict(list)
    for lesson in candidate.lessons:
        for class_id in assignments[lesson.assignment_id].class_ids:
            days[(class_id, lesson.period.school_date)].append(lesson)
    short = [
        key
        for key, lessons in days.items()
        if any(row.code is Code.SHORT_DAY for row in day_violations(snapshot, *key, lessons))
    ]
    if not short:
        return []
    accepted = {(class_id, day) for class_id, day, _ in accepted_short_days(snapshot, candidate)}
    return sorted((key for key in short if key not in accepted), key=lambda key: (key[1], key[0]))


class _Repair:
    def __init__(
        self,
        snapshot: PlanningSnapshot,
        periods: tuple[Period, ...],
        candidate: CandidateSchedule,
    ) -> None:
        # Imported here: the recovery pass itself calls the repair.
        from app.scheduler.infrastructure.recovery_construction import _Booking, _RecoveryPass

        self.snapshot = snapshot
        self.booking = _Booking
        self.plan = _RecoveryPass(
            snapshot,
            periods,
            deadline=inf,
            should_cancel=None,
            weights=None,
            strict=False,
            fill=False,
            allow_partial=True,
        )
        self.plan.prepare_eligible()
        self.periods_by_date = self.plan.periods_by_date
        #: class id -> date -> the movable bookings of that day
        self.days: defaultdict[int, defaultdict[date, list]] = defaultdict(
            lambda: defaultdict(list)
        )
        protected = self.plan.protected_ids
        for lesson in sorted(candidate.lessons, key=lambda row: row.period.start_utc):
            if lesson.lesson_id not in protected:
                assignment = self.plan.assignments[lesson.assignment_id]
                self.add(assignment, lesson.period, lesson.room_id)

    def add(self, assignment, period: Period, room: int):
        booking = self.plan.retain(assignment, period, room)
        for class_id in assignment.class_ids:
            self.days[class_id][period.school_date].append(booking)
        return booking

    def remove(self, booking) -> None:
        self.plan.undo(booking)
        for class_id in booking.assignment.class_ids:
            self.days[class_id][booking.period.school_date].remove(booking)

    def restore(self, booking) -> None:
        self.add(booking.assignment, booking.period, booking.room)

    def place(self, assignment, period: Period):
        """Book the period when every hard rule, order and presence rule allows it."""
        if period not in self.plan.eligible[assignment.assignment_id]:
            return None
        if not self.order_kept(assignment, period):
            return None
        rooms = self.plan.free_rooms(assignment, period)
        if not rooms:
            return None
        booking = self.add(assignment, period, rooms[0])
        if not self.presence_kept(assignment.teacher_id, period.school_date):
            self.remove(booking)
            return None
        return booking

    def move(self, booking, period: Period):
        """The booking at ``period``, or ``None`` with nothing changed."""
        source = booking.period.school_date
        self.remove(booking)
        moved = None
        if self.presence_kept(booking.assignment.teacher_id, source):
            moved = self.place(booking.assignment, period)
        if moved is None:
            self.restore(booking)
        return moved

    def order_kept(self, assignment, period: Period) -> bool:
        plan = self.plan
        for source, target in self.snapshot.precedences:
            if target == assignment.assignment_id and (
                plan.remaining.get(source, 0) > 0
                or (source in plan.last_end and plan.last_end[source] > period.start_utc)
            ):
                return False
            if source == assignment.assignment_id and any(
                row.start_utc < period.end_utc for row, _, _ in plan.selections.get(target, ())
            ):
                return False
        return True

    def presence_kept(self, teacher_id: int, day: date) -> bool:
        return (
            teacher_id not in self.plan.minimum_teachers
            or not self.plan.occupancy[("teacher", teacher_id, day)]
            or self.plan.complies(teacher_id, day)
        )

    def complies(self, class_id: int, day: date) -> bool:
        intervals = self.plan.occupancy[("class", class_id, day)]
        if not intervals:
            return True
        shape, slots = self.plan.class_gate.shape(class_id, day)
        return not day_reasons(intervals, slots, shape)

    def complete(self, class_id: int, day: date) -> bool:
        """Fill the day with unplaced hours and lessons of later days; all or nothing."""
        added: list[tuple] = []  # (new booking, the booking it replaced or None)
        units = [row for row in self.plan.assignments.values() if class_id in row.class_ids]
        for period in self.periods_by_date[day]:
            if self.complies(class_id, day):
                break
            new = None
            for assignment in units:
                if self.plan.remaining[assignment.assignment_id] > 0:
                    new = self.place(assignment, period)
                    if new is not None:
                        added.append((new, None))
                        break
            if new is not None:
                continue
            # Later days first, latest first; then the day's own lessons, to
            # reshape a day that is full on one side of the lunch.
            later = sorted((d for d in self.days[class_id] if d > day), reverse=True)
            for source in (*later[:_DONOR_DAYS], day):
                for donor in reversed(self.days[class_id][source][:]):
                    new = self.move(donor, period)
                    if new is not None:
                        added.append((new, donor))
                        break
                if new is not None:
                    break
        if self.complies(class_id, day):
            return True
        for new, old in reversed(added):
            self.remove(new)
            if old is not None:
                self.restore(old)
        return False

    def disperse(self, class_id: int, day: date) -> None:
        """Move the day's lessons to days of the class that stay compliant with one more."""
        others = sorted(d for d, rows in self.days[class_id].items() if rows and d != day)
        for booking in self.days[class_id][day][:]:
            self.remove(booking)
            if not (
                self.presence_kept(booking.assignment.teacher_id, day)
                and any(self.place_on(booking.assignment, class_id, other) for other in others)
            ):
                self.restore(booking)

    def place_on(self, assignment, class_id: int, day: date) -> bool:
        for period in self.periods_by_date[day]:
            new = self.place(assignment, period)
            if new is None:
                continue
            if all(self.complies(member, day) for member in assignment.class_ids):
                return True
            self.remove(new)
        return False

    def candidate(self) -> CandidateSchedule:
        from app.scheduler.infrastructure.recovery_construction import _build_partial_candidate

        self.plan.normalize_selections()
        return _build_partial_candidate(self.snapshot, self.plan.selections)

    def run(self) -> CandidateSchedule:
        for _round in range(_FIXING_ROUNDS):
            for class_id, day in _short_days(self.snapshot, self.candidate()):
                if not self.complies(class_id, day) and not self.complete(class_id, day):
                    self.disperse(class_id, day)
        # Every step takes a lesson off a day that does not comply, so this loop ends.
        while short := _short_days(self.snapshot, result := self.candidate()):
            for class_id, day in short:
                self.trim(class_id, day)
        return result

    def trim(self, class_id: int, day: date) -> None:
        """Take lessons off the end of the day until it complies; place each once elsewhere."""
        rows = self.days[class_id][day]
        others = sorted(d for d, bookings in self.days[class_id].items() if bookings and d != day)
        while rows:
            booking = max(rows, key=lambda row: row.period.start_utc)
            self.remove(booking)
            any(self.place_on(booking.assignment, class_id, other) for other in others)
            if self.complies(class_id, day):
                return
