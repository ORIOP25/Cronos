"""Bounded repair of the class days that break their shape (W10).

Every class day starts short, so the minimum cannot gate a single placement, and
a released or missing middle lesson can leave a day without a lunch turn. After a
timetable exists, each broken day is fixed with, in this order: the class's
unplaced hours; its lessons moved to other days; lessons brought from other days;
and, last, releasing lessons, which the diagnostics report as ``SHORT_DAY``.
Every move goes through the recovery pass, so every hard rule and gate applies.
A release also releases the lessons that only hold because of the released one
(teacher presence, precedence). Past the deadline it only releases, so the result
is valid either way.

Last, a weighted pass closes the class days it left with a second gap hour (owner
rule, 23 Oct 2026): a released or moved lesson can open one that no single placement
sees. A gap that was published, or that an absence opened, is not touched,
and no lesson is left out to close a gap.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import date
from math import inf
from time import monotonic

from app.scheduler.domain.availability_priority import is_avoided
from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import CandidateSchedule, PlanningSnapshot, PriorityWeights
from app.scheduler.domain.candidate_validation import (
    accepted_short_days,
    last_compliant_day,
    validate_candidate,
)
from app.scheduler.domain.capacity import eligible_periods, residual_minutes
from app.scheduler.domain.class_day_gaps import class_day_excess_minutes
from app.scheduler.domain.class_day_shape import DayReason, Interval, day_reasons
from app.scheduler.domain.pins import booked_intervals, is_pinned, pin_wants
from app.scheduler.domain.priority_value import _gap_minutes, _local_interval
from app.scheduler.infrastructure.class_hour_gate import ClassHourGate

# ponytail: two fixing rounds, then whatever still breaks is released. Raise it only
# if a real school shows lessons unplaced that a third round would keep.
_FIXING_ROUNDS = 2
# Lessons are brought from this many of the class's other days, which bounds the search.
_DONOR_DAYS = 10

_SHORT = (DayReason.SHORT_DAY,)


def repair_class_days(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    candidate: CandidateSchedule,
    *,
    deadline: float = inf,
    should_cancel: Callable[[], bool] | None = None,
    weights: PriorityWeights | None = None,
    strict: bool = False,
    fill: bool = False,
    may_leave_unplaced: bool = False,
) -> CandidateSchedule:
    """The candidate itself when every class day already has an accepted shape and gaps.

    ``weights``, ``strict``, ``fill`` and ``may_leave_unplaced`` are those of the
    calling pass: the repair places no lesson that the pass itself would have refused.
    """

    def out_of_time() -> bool:
        return monotonic() >= deadline or (should_cancel is not None and should_cancel())

    shapes = _Shapes(snapshot)

    def repair(candidate: CandidateSchedule, *, refuses_gaps: bool = False) -> _Repair:
        return _Repair(
            shapes,
            periods,
            candidate,
            out_of_time,
            weights=weights,
            strict=strict,
            fill=fill,
            may_leave_unplaced=may_leave_unplaced,
            refuses_gaps=refuses_gaps,
        )

    # The unweighted route keeps its own gap rules.
    def opened_days(plan: CandidateSchedule) -> list[tuple]:
        return _opened_days(snapshot, plan) if weights is not None else []

    def closed(plan: CandidateSchedule) -> CandidateSchedule:
        opened = opened_days(plan)
        return repair(plan, refuses_gaps=True).close_gaps(plan, opened) if opened else plan

    rules = snapshot.school_rules.class_hours if snapshot.school_rules else None
    if (
        rules is not None
        and (rules.short_day is not None or rules.lunch_turns)
        and _has_broken_day(shapes, snapshot, candidate)
    ):
        first = repair(candidate)
        result = closed(first.run())
        if not (first.opened_gap and opened_days(result)):
            return result
        # A gap that a move opened did not close: repair again without such moves.
        other = closed(repair(candidate, refuses_gaps=True).run())
        if out_of_time():
            return result
        return min(
            (result, other), key=lambda plan: (len(opened_days(plan)), _unplaced_minutes(plan))
        )
    return closed(candidate)


class _Shapes:
    """What the validator says about one class day, from that day's intervals."""

    def __init__(self, snapshot: PlanningSnapshot) -> None:
        self.snapshot = snapshot
        self.gate = ClassHourGate.of(snapshot)
        self._last_possible: dict[int, date] = {}

    def reasons(self, class_id: int, day: date, intervals: list[Interval]) -> tuple[DayReason, ...]:
        if not intervals or self.gate is None:
            return ()
        shape, slots = self.gate.shape(class_id, day)
        return day_reasons(intervals, slots, shape)

    def excused(
        self,
        class_id: int,
        day: date,
        reasons: tuple[DayReason, ...],
        minutes_from_day: Callable[[], int],
        fixed: bool,
    ) -> bool:
        """The W10 exceptions, which only ever excuse a short day."""
        if reasons != _SHORT:
            return False
        short_day = self.snapshot.school_rules.class_hours.short_day
        return (
            fixed
            or minutes_from_day() < short_day.single
            or day > self._last_possible_day(class_id)
        )

    def _last_possible_day(self, class_id: int) -> date:
        if class_id not in self._last_possible:
            self._last_possible[class_id] = last_compliant_day(self.snapshot, class_id)
        return self._last_possible[class_id]


def _has_broken_day(
    shapes: _Shapes, snapshot: PlanningSnapshot, candidate: CandidateSchedule
) -> bool:
    """One pass over the lessons, so that a good timetable costs almost nothing."""
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    protected = {row.lesson_id for row in snapshot.protected_lessons}
    days: defaultdict[tuple[int, date], list[Interval]] = defaultdict(list)
    minutes: defaultdict[int, defaultdict[date, int]] = defaultdict(lambda: defaultdict(int))
    fixed: set[tuple[int, date]] = set()
    movable: set[tuple[int, date]] = set()
    booked = booked_intervals(candidate.lessons)
    for lesson in candidate.lessons:
        day = lesson.period.school_date
        for class_id in assignments[lesson.assignment_id].class_ids:
            days[(class_id, day)].append(_local_interval(lesson.period))
            minutes[class_id][day] += lesson.period.duration_minutes
            if lesson.lesson_id not in protected:
                movable.add((class_id, day))
            # A pinned lesson is as fixed as a protected one (W10 (c)).
            if lesson.lesson_id in protected or is_pinned(
                snapshot, booked, lesson.assignment_id, lesson.period
            ):
                fixed.add((class_id, day))
    for (class_id, day), intervals in days.items():
        reasons = shapes.reasons(class_id, day, intervals)
        if (
            reasons
            and (class_id, day) in movable
            and not shapes.excused(
                class_id,
                day,
                reasons,
                lambda class_id=class_id, day=day: _minutes_from(minutes[class_id], day),
                (class_id, day) in fixed,
            )
        ):
            return True
    return False


def _excess_gap(snapshot: PlanningSnapshot, day: date, intervals: Iterable[Interval]) -> int:
    """Gap minutes of a class day above the tolerated hour."""
    slots = snapshot.day_grid(day.weekday())
    return class_day_excess_minutes(_gap_minutes(intervals, slots, snapshot.lunch_rule))


def _opened_days(snapshot: PlanningSnapshot, candidate: CandidateSchedule) -> list[tuple]:
    """``(class, date, excess to keep)`` of the days with more excess gap than they had.

    They had the gaps of their published lessons that can still be taught. So a gap that
    was published, or that an absence opens, stays for a substitution.
    """

    def class_days(lessons) -> dict[tuple[int, date], list]:
        days = defaultdict(list)
        for lesson in lessons:
            for class_id in snapshot.assignment_for(lesson.assignment_id).class_ids:
                days[(class_id, lesson.period.school_date)].append(lesson)
        return days

    def excess(day: date, lessons) -> int:
        return _excess_gap(snapshot, day, {_local_interval(row.period) for row in lessons})

    gaps = {
        key: minutes
        for key, lessons in class_days(candidate.lessons).items()
        if (minutes := excess(key[1], lessons)) > 0
    }
    if not gaps:
        return []
    protected = {row.lesson_id for row in snapshot.protected_lessons}

    def taught(lesson) -> bool:
        assignment = snapshot.assignment_for(lesson.assignment_id)
        return lesson.lesson_id in protected or (
            not snapshot.teacher_is_inactive(assignment.teacher_id)
            and bool(eligible_periods(snapshot, assignment, (lesson.period,)))
        )

    published = class_days(
        row
        for row in (*snapshot.protected_lessons, *snapshot.baseline_lessons)
        if snapshot.assignment_for(row.assignment_id) is not None
    )
    kept = {key: excess(key[1], filter(taught, published.get(key, ()))) for key in gaps}
    return [
        (class_id, day, kept[(class_id, day)])
        for class_id, day in sorted(gaps, key=lambda key: (key[1], key[0]))
        if gaps[(class_id, day)] > kept[(class_id, day)]
    ]


def _minutes_from(minutes: Mapping[date, int], day: date) -> int:
    return sum(value for other, value in minutes.items() if other >= day)


def _unplaced_minutes(candidate: CandidateSchedule) -> int:
    return sum(row.minutes for row in candidate.unplaced)


def _any_booking(_booking) -> bool:
    return True


class _Repair:
    def __init__(
        self,
        shapes: _Shapes,
        periods: tuple[Period, ...],
        candidate: CandidateSchedule,
        out_of_time: Callable[[], bool],
        *,
        weights: PriorityWeights | None,
        strict: bool,
        fill: bool,
        may_leave_unplaced: bool = False,
        refuses_gaps: bool = False,
    ) -> None:
        # Imported here: the recovery pass itself calls the repair.
        from app.scheduler.infrastructure.recovery_construction import _RecoveryPass

        self.shapes = shapes
        self.snapshot = snapshot = shapes.snapshot
        self.out_of_time = out_of_time
        self.plan = _RecoveryPass(
            snapshot,
            periods,
            deadline=inf,
            should_cancel=None,
            weights=weights,
            strict=strict,
            fill=fill,
            allow_partial=may_leave_unplaced,
        )
        self.published = {
            (row.assignment_id, row.period.start_utc) for row in snapshot.baseline_lessons
        }
        self.units: defaultdict[int, list] = defaultdict(list)
        for assignment in snapshot.assignments:
            for class_id in assignment.class_ids:
                self.units[class_id].append(assignment)
        self.successors: defaultdict[int, list[int]] = defaultdict(list)
        for source, target in snapshot.precedences:
            self.successors[source].append(target)
        #: The bookings of each class day, teacher day and assignment that can change.
        self.booked: defaultdict[tuple[int, date], list] = defaultdict(list)
        self.teacher_days: defaultdict[tuple[int, date], list] = defaultdict(list)
        self.by_assignment: defaultdict[int, list] = defaultdict(list)
        #: class -> dates with any lesson, protected ones included
        self.class_days: defaultdict[int, set[date]] = defaultdict(set)
        #: class days that have reasons to be rejected; ``dirty`` ones are stale
        self.shaped: dict[tuple[int, date], tuple[DayReason, ...]] = {}
        self.dirty: set[tuple[int, date]] = set()
        self.moved: set[tuple[int, object]] = set()
        #: The lesson that ``absorb`` is placing: no day may borrow it.
        self.pinned = None
        #: Without it, a move inside a day may open a second gap hour that a later one closes.
        self.refuses_gaps = refuses_gaps
        self.opened_gap = False
        for row in snapshot.protected_lessons:
            for class_id in self.plan.assignments[row.assignment_id].class_ids:
                self.class_days[class_id].add(row.period.school_date)
        for lesson in sorted(candidate.lessons, key=lambda row: row.period.start_utc):
            if lesson.lesson_id not in self.plan.protected_ids:
                assignment = self.plan.assignments[lesson.assignment_id]
                self.add(assignment, lesson.period, lesson.room_id)
        self.unplaced_before = dict(self.plan.remaining)

    # Bookings

    def add(self, assignment, period: Period, room: int):
        booking = self.plan.retain(assignment, period, room)
        day = period.school_date
        for class_id in assignment.class_ids:
            self.booked[(class_id, day)].append(booking)
            self.class_days[class_id].add(day)
            self.dirty.add((class_id, day))
        self.teacher_days[(assignment.teacher_id, day)].append(booking)
        self.by_assignment[assignment.assignment_id].append(booking)
        return booking

    def remove(self, booking) -> None:
        self.plan.undo(booking)
        day = booking.period.school_date
        for class_id in booking.assignment.class_ids:
            self.booked[(class_id, day)].remove(booking)
            if not self.intervals(class_id, day):
                self.class_days[class_id].discard(day)
            self.dirty.add((class_id, day))
        self.teacher_days[(booking.assignment.teacher_id, day)].remove(booking)
        self.by_assignment[booking.assignment.assignment_id].remove(booking)

    def is_pinned(self, booking) -> bool:
        return is_pinned(
            self.snapshot,
            self.plan.assignment_occupancy,
            booking.assignment.assignment_id,
            booking.period,
        )

    def movable(self, class_id: int, day: date) -> list:
        """The bookings the repair may choose to move: no pin needs them."""
        return [row for row in self.booked[(class_id, day)] if not self.is_pinned(row)]

    def was_published(self, booking) -> bool:
        return (booking.assignment.assignment_id, booking.period.start_utc) in self.published

    def restore(self, booking) -> None:
        self.add(booking.assignment, booking.period, booking.room)

    def place(self, assignment, period: Period):
        """Book the period when every hard rule and the calling pass allow it."""
        if not self.open(assignment, period):
            return None
        plan = self.plan
        if not plan.ready(assignment.assignment_id, period) or any(
            row.start_utc < period.end_utc
            for target in self.successors[assignment.assignment_id]
            for row, _, _ in plan.selections.get(target, ())
        ):
            return None
        if (
            plan.strict
            and is_avoided(self.snapshot, assignment, period, evitar_kinds=plan.evitar_kinds)
            and not pin_wants(
                self.snapshot, plan.assignment_occupancy, assignment.assignment_id, period
            )
        ):
            return None
        if not plan.admits_class_days(assignment, period):
            return None
        rooms = plan.free_rooms(assignment, period)
        if not rooms:
            return None
        booking = self.add(assignment, period, rooms[0])
        if not self.presence_kept(assignment.teacher_id, period.school_date):
            self.remove(booking)
            return None
        return booking

    def open(self, assignment, period: Period) -> bool:
        """Cheap test first: an eligible period that no class of the unit already uses."""
        eligible = self.plan.eligible.get(assignment.assignment_id)
        if eligible is None:
            eligible = self.plan.eligible[assignment.assignment_id] = set(
                eligible_periods(self.snapshot, assignment, self.plan.canonical)
            )
        if period not in eligible:
            return False
        start, end = _local_interval(period)
        return not any(
            left < end and start < right
            for class_id in assignment.class_ids
            for left, right in self.intervals(class_id, period.school_date)
        )

    def excess(self, class_id: int, day: date) -> int:
        return _excess_gap(self.snapshot, day, self.intervals(class_id, day))

    def source_gaps_kept(self, booking, moved=None) -> bool:
        """True when its source day has no more excess gap without the booking.

        ``moved`` is the booking that replaced it on the same date, if any.
        """
        if not self.plan.enforces_class_days:
            return True
        source = booking.period.school_date
        for class_id in booking.assignment.class_ids:
            before = [*self.intervals(class_id, source), _local_interval(booking.period)]
            if moved is not None:
                before.remove(_local_interval(moved.period))
            if self.excess(class_id, source) > _excess_gap(self.snapshot, source, before):
                return False
        return True

    def move(self, booking, period: Period):
        """The booking at ``period``, or ``None`` with nothing changed."""
        if not self.open(booking.assignment, period):
            return None
        source = booking.period.school_date
        self.remove(booking)
        moved = None
        if self.presence_kept(booking.assignment.teacher_id, source) and (
            period.school_date == source or self.source_gaps_kept(booking)
        ):
            moved = self.place(booking.assignment, period)
        if (
            moved is not None
            and period.school_date == source
            and not self.source_gaps_kept(booking, moved)
        ):
            if self.refuses_gaps:
                self.remove(moved)
                moved = None
            else:
                self.opened_gap = True
        if moved is None:
            self.restore(booking)
        return moved

    def place_on(self, assignment, days: list[date]):
        """A booking on the first of ``days`` that still has an accepted shape with it."""
        for day in days:
            for period in self.plan.periods_by_date[day]:
                new = self.place(assignment, period)
                if new is None:
                    continue
                if all(self.ok(member, day) for member in assignment.class_ids):
                    return new
                self.remove(new)
        return None

    # State of a class day

    def presence_kept(self, teacher_id: int, day: date) -> bool:
        return (
            teacher_id not in self.plan.minimum_teachers
            or not self.plan.occupancy[("teacher", teacher_id, day)]
            or self.plan.complies(teacher_id, day)
        )

    def intervals(self, class_id: int, day: date) -> list[Interval]:
        return self.plan.occupancy.get(("class", class_id, day), [])

    def excused(self, class_id: int, day: date, reasons: tuple[DayReason, ...]) -> bool:
        def minutes_from_day() -> int:
            return sum(
                end - start
                for other in self.class_days[class_id]
                if other >= day
                for start, end in self.intervals(class_id, other)
            )

        fixed = len(self.intervals(class_id, day)) > len(self.movable(class_id, day))
        return self.shapes.excused(class_id, day, reasons, minutes_from_day, fixed)

    def ok(self, class_id: int, day: date) -> bool:
        reasons = self.shapes.reasons(class_id, day, self.intervals(class_id, day))
        return not reasons or self.excused(class_id, day, reasons)

    def broken(self) -> list[tuple[int, date]]:
        """Days the repair must change, in date order; only touched days are recomputed."""
        for class_id, day in self.dirty:
            reasons = self.shapes.reasons(class_id, day, self.intervals(class_id, day))
            if reasons and self.booked[(class_id, day)]:
                self.shaped[(class_id, day)] = reasons
            else:
                self.shaped.pop((class_id, day), None)
        self.dirty.clear()
        return sorted(
            (key for key, reasons in self.shaped.items() if not self.excused(*key, reasons)),
            key=lambda key: (key[1], key[0]),
        )

    def other_days(self, class_id: int, day: date) -> list[date]:
        """The class's other days with lessons, the nearest first."""
        return sorted(
            self.class_days[class_id] - {day},
            key=lambda other: (abs((other - day).days), other),
        )

    def latest_first(self, class_id: int, day: date) -> list:
        return sorted(
            self.movable(class_id, day), key=lambda row: row.period.start_utc, reverse=True
        )

    # Steps

    def fill_unplaced(self, class_id: int, day: date) -> bool:
        """Complete the day with the class's unplaced hours; all or nothing."""
        added = []
        for period in self.plan.periods_by_date[day]:
            if self.ok(class_id, day):
                break
            for assignment in self.units[class_id]:
                if self.plan.remaining[assignment.assignment_id] > 0:
                    new = self.place(assignment, period)
                    if new is not None:
                        added.append(new)
                        break
        if self.ok(class_id, day):
            return True
        for new in reversed(added):
            self.remove(new)
        return False

    def disperse(self, class_id: int, day: date) -> bool:
        """Move lessons off the day until it has an accepted shape; all or nothing."""
        others = self.other_days(class_id, day)
        if DayReason.CLASS_LUNCH in self.shaped.get((class_id, day), ()):
            # One lesson may be all that stands in the lunch turn.
            for booking in self.latest_first(class_id, day):
                if self.relocate(class_id, booking, others, only_if_ok=True):
                    return True
        done: list[tuple] = []
        for booking in self.latest_first(class_id, day):
            new = self.relocate(class_id, booking, others)
            if new is None:
                break
            done.append((new, booking))
            if self.ok(class_id, day):
                return True
        for new, old in reversed(done):
            self.remove(new)
            self.restore(old)
        return False

    def relocate(self, class_id: int, booking, others: list[date], *, only_if_ok: bool = False):
        source = booking.period.school_date
        self.remove(booking)
        new = None
        if self.presence_kept(booking.assignment.teacher_id, source) and self.source_gaps_kept(
            booking
        ):
            new = self.place_on(booking.assignment, others)
        if new is not None and only_if_ok and not self.ok(class_id, source):
            self.remove(new)
            new = None
        if new is None:
            self.restore(booking)
        return new

    def borrow(self, class_id: int, day: date) -> bool:
        """Fill the day with unplaced hours and lessons of other days; all or nothing.

        A day that gives a lesson must keep an accepted shape, or end empty.
        """
        added: list[tuple] = []  # (new booking, the booking it replaced or None)
        for period in self.plan.periods_by_date[day]:
            if self.ok(class_id, day):
                break
            new, donor = self.serve(class_id, period)
            if new is not None:
                added.append((new, donor))
        if self.ok(class_id, day):
            return True
        for new, old in reversed(added):
            self.take_back(new, old)
        return False

    def serve(self, class_id: int, period: Period, *, accept=_any_booking, spare_published=False):
        """The first accepted booking at ``period``: an unplaced hour, or else a moved lesson."""
        for assignment in self.units[class_id]:
            if self.plan.remaining[assignment.assignment_id] > 0:
                new = self.place(assignment, period)
                if new is not None and accept(new):
                    return new, None
                if new is not None:
                    self.remove(new)
        return self.bring(class_id, period, accept=accept, spare_published=spare_published)

    def take_back(self, new, old) -> None:
        """Undo a booking and restore the one it replaced, if any."""
        self.remove(new)
        if old is not None:
            self.restore(old)

    def bring(self, class_id: int, period: Period, *, accept=_any_booking, spare_published=False):
        """``(new booking, donor)`` of a lesson moved to ``period``, or ``(None, None)``."""
        day = period.school_date
        others = self.class_days[class_id] - {day}
        later = sorted((other for other in others if other > day), reverse=True)
        earlier = sorted((other for other in others if other < day), reverse=True)
        # The day's own lessons last, to reshape a day that is full on one side of the lunch.
        sources = (*(later + earlier)[:_DONOR_DAYS], day)
        donors = [
            row
            for source in sources
            for row in self.latest_first(class_id, source)
            if row is not self.pinned and not (spare_published and self.was_published(row))
        ]
        # Unpublished lessons first: an update changes as few published ones as it can.
        # Among equals, one whose move leaves no more short blocks.
        gate = self.plan.block_gate
        donors.sort(
            key=lambda row: (
                self.was_published(row),
                0 if gate is None else gate.added_short_lessons(row.assignment, row.period, period),
            )
        )
        for donor in donors:
            new = self.move(donor, period)
            if new is None:
                continue
            source = donor.period.school_date
            if (
                source == day
                or all(self.ok(member, source) for member in donor.assignment.class_ids)
            ) and accept(new):
                return new, donor
            self.remove(new)
            self.restore(donor)
        return None, None

    def close_day(self, class_id: int, day: date, keep: int) -> bool:
        """Bring the excess gap of the day down to ``keep``; true when anything moved.

        A published lesson moves only when no other change closes the gap.
        """
        changed = False
        while self.excess(class_id, day) > keep and not self.out_of_time():
            if not any(
                step(class_id, day, spare_published=spare_published)
                for spare_published in (True, False)
                for step in (self.fill_gap, self.move_edge)
            ):
                break
            changed = True
        return changed

    def gap_state(self, class_id: int, day: date) -> tuple[int, int]:
        """The excess gap of the day, and the unplaced minutes of the plan."""
        return self.excess(class_id, day), sum(self.plan.remaining.values())

    def closes(self, new, class_id: int, day: date, before: tuple[int, int]) -> bool:
        """Less excess gap and nothing more unplaced, with the holds and day shapes kept."""
        gate = self.plan.subject_gate
        excess, unplaced = self.gap_state(class_id, day)
        return (
            excess < before[0]
            and unplaced <= before[1]
            and (gate is None or gate.first_hold_breach_period(new.assignment) is None)
            and all(
                self.ok(member, touched)
                for touched in {day, new.period.school_date}
                for member in new.assignment.class_ids
            )
        )

    def fill_gap(self, class_id: int, day: date, *, spare_published: bool) -> bool:
        """Teach the class in an empty hour between its lessons."""
        before = self.gap_state(class_id, day)

        def accept(new) -> bool:
            return self.closes(new, class_id, day, before)

        for period in self.plan.periods_by_date[day]:
            intervals = self.intervals(class_id, day)
            start, end = _local_interval(period)
            if start < min(intervals)[1] or max(intervals)[0] < end:
                continue
            new, _donor = self.serve(
                class_id, period, accept=accept, spare_published=spare_published
            )
            if new is not None:
                return True
        return False

    def move_edge(self, class_id: int, day: date, *, spare_published: bool) -> bool:
        """Move the last or the first lessons of the day to other days, as few as possible.

        One lesson may not do: the rest of its shift could be too short to stay alone.
        The side with fewer published lessons goes first.
        """
        bookings = self.latest_first(class_id, day)
        return any(
            self.move_away(class_id, day, side)
            for count in range(1, len(bookings) + 1)
            for side in sorted(
                (bookings[:count], bookings[::-1][:count]),
                key=lambda side: sum(self.was_published(row) for row in side),
            )
            if not (spare_published and any(self.was_published(row) for row in side))
        )

    def move_away(self, class_id: int, day: date, bookings: list) -> bool:
        """Move the lessons to other days when that closes a gap; all or nothing."""
        before = self.gap_state(class_id, day)
        others = self.other_days(class_id, day)
        moved: list[tuple] = []
        for booking in bookings:
            new = self.relocate(class_id, booking, others)
            if new is None:
                break
            moved.append((new, booking))
        if len(moved) == len(bookings) and all(
            self.closes(new, class_id, day, before) for new, _old in moved
        ):
            return True
        for new, old in reversed(moved):
            self.take_back(new, old)
        return False

    def _release_hold_breaches(self, assignment_id: int) -> None:
        """Release the first lesson that breaks a hold, until the assignment is clean."""
        gate = self.plan.subject_gate
        if gate is None:
            return
        assignment = self.plan.assignments[assignment_id]
        while (period := gate.first_hold_breach_period(assignment)) is not None:
            booking = next(
                (row for row in self.by_assignment[assignment_id] if row.period == period),
                None,
            )
            if booking is None:
                return
            self.release(booking)

    def release(self, booking) -> None:
        """Leave the lesson unplaced, with everything that only held because of it."""
        assignment, day = booking.assignment, booking.period.school_date
        gate = self.plan.subject_gate
        breaks_hold = gate is not None and gate.refuses_removal(assignment, booking.period)
        held = self.presence_kept(assignment.teacher_id, day)
        self.remove(booking)
        self.release_successors(assignment.assignment_id)
        if breaks_hold:
            self._release_hold_breaches(assignment.assignment_id)
        if held:
            self.restore_presence(assignment.teacher_id, day)

    def _trim_booking(self, class_id: int, day: date):
        # A pinned lesson goes last, when only pinned lessons break the day.
        candidates = self.latest_first(class_id, day) or sorted(
            self.booked[(class_id, day)], key=lambda row: row.period.start_utc, reverse=True
        )
        last, first = candidates[0], candidates[-1]
        gate = self.plan.subject_gate
        if (
            gate is not None
            and gate.refuses_removal(last.assignment, last.period)
            and not gate.refuses_removal(first.assignment, first.period)
        ):
            return first
        return last

    def release_successors(self, assignment_id: int) -> None:
        for target in self.successors[assignment_id]:
            while self.by_assignment[target]:
                self.release(self.by_assignment[target][-1])

    def restore_presence(self, teacher_id: int, day: date) -> None:
        while not self.presence_kept(teacher_id, day) and self.teacher_days[(teacher_id, day)]:
            self.release(
                max(
                    self.teacher_days[(teacher_id, day)],
                    key=lambda row: (not self.is_pinned(row), row.period.start_utc),
                )
            )

    def trim(self, class_id: int, day: date) -> None:
        """Take lessons off the end of the day until its shape is accepted.

        Each step releases a lesson or moves it, and a lesson is moved once at most.
        """
        others = self.other_days(class_id, day)
        while self.booked[(class_id, day)] and not self.ok(class_id, day):
            booking = self._trim_booking(class_id, day)
            assignment = booking.assignment
            key = (assignment.assignment_id, booking.period.start_utc)
            if self.out_of_time() or key in self.moved:
                self.release(booking)
                continue
            held = self.presence_kept(assignment.teacher_id, day)
            gate = self.plan.subject_gate
            breaks_hold = gate is not None and gate.refuses_removal(assignment, booking.period)
            self.remove(booking)
            new = self.place_on(assignment, others)
            if new is None:
                self.release_successors(assignment.assignment_id)
                if breaks_hold:
                    self._release_hold_breaches(assignment.assignment_id)
            else:
                self.moved.add((assignment.assignment_id, new.period.start_utc))
            if held:
                self.restore_presence(assignment.teacher_id, day)

    # Run

    def candidate(self) -> CandidateSchedule:
        from app.scheduler.infrastructure.recovery_construction import _build_partial_candidate

        # Normalising rewrites credits, which ``remove`` must still find afterwards.
        selections = self.plan.selections
        self.plan.selections = defaultdict(list, {k: list(v) for k, v in selections.items()})
        self.plan.normalize_selections()
        result = _build_partial_candidate(self.snapshot, self.plan.selections)
        self.plan.selections = selections
        return result

    def close_gaps(self, source: CandidateSchedule, opened: list[tuple]) -> CandidateSchedule:
        """The plan with fewer opened gaps, or ``source`` when none can close."""
        # A pass that may give a second gap hour to place every lesson keeps it.
        if not self.plan.enforces_class_days:
            return source
        changed = False
        for class_id, day, keep in opened:
            changed = self.close_day(class_id, day, keep) or changed
        if not changed:
            return source
        result = self.candidate()
        return result if validate_candidate(self.snapshot, result).valid else source

    def fix(self) -> None:
        for _round in range(_FIXING_ROUNDS):
            for class_id, day in self.broken():
                if self.out_of_time():
                    return
                if not (
                    self.ok(class_id, day)
                    or self.fill_unplaced(class_id, day)
                    or self.disperse(class_id, day)
                ):
                    self.borrow(class_id, day)

    def absorb(self) -> bool:
        """Put the hours the repair released on days that other lessons can complete."""
        placed = False
        for assignment in self.snapshot.assignments:
            before = self.unplaced_before[assignment.assignment_id]
            while self.plan.remaining[assignment.assignment_id] > before and self.absorb_one(
                assignment
            ):
                placed = True
        return placed

    def absorb_one(self, assignment) -> bool:
        for day, periods in self.plan.periods_by_date.items():
            if self.out_of_time():
                return False
            for period in periods:
                new = self.place(assignment, period)
                if new is None:
                    continue
                self.pinned = new
                complete = all(
                    self.ok(class_id, day) or self.borrow(class_id, day)
                    for class_id in assignment.class_ids
                )
                self.pinned = None
                if complete:
                    return True
                # One class of a joint lesson may have borrowed lessons that need this one.
                self.release(new)
        return False

    def run(self) -> CandidateSchedule:
        self.fix()
        result = self.settle()
        if self.absorb():
            retried = self.settle()
            if _unplaced_minutes(retried) < _unplaced_minutes(result):
                return retried
        return result

    def settle(self) -> CandidateSchedule:
        """Release what still breaks a day, until the validator accepts every day."""
        while True:
            self.drop_surplus()
            # Every trim releases or moves a lesson of a broken day, so this ends.
            while broken := self.broken():
                for class_id, day in broken:
                    self.trim(class_id, day)
            if self.drop_surplus():
                continue
            result = self.candidate()
            # The validator is the check: what it still rejects loses a lesson.
            accepted = {
                (class_id, day) for class_id, day, _ in accepted_short_days(self.snapshot, result)
            }
            missed = [
                key
                for key, reasons in self.shaped.items()
                if DayReason.SHORT_DAY in reasons and key not in accepted
            ]
            released = False
            for class_id, day in missed:
                if self.movable(class_id, day):
                    self.release(self._trim_booking(class_id, day))
                    released = True
            # A round that releases nothing would repeat for ever.
            if not released:
                return result

    def drop_surplus(self) -> bool:
        """Unbook what ``candidate`` would leave out, so every day is judged as written.

        A lesson with less credit than its length, moved before others of its unit,
        takes its whole length in date order: the last ones then have no hours left.
        """
        dropped = False
        for assignment in self.snapshot.assignments:
            rows = sorted(
                self.by_assignment.get(assignment.assignment_id, ()),
                key=lambda row: row.period.start_utc,
            )
            left = residual_minutes(self.snapshot, assignment.assignment_id)
            kept = 0
            while kept < len(rows) and left > 0:
                left -= rows[kept].period.duration_minutes
                kept += 1
            if kept == len(rows):
                continue
            held = [
                row.period.school_date
                for row in rows[kept:]
                if self.presence_kept(assignment.teacher_id, row.period.school_date)
            ]
            # Booked again in date order, the credits are those of ``candidate``.
            for booking in rows:
                self.remove(booking)
            for booking in rows[:kept]:
                self.restore(booking)
            for day in held:
                self.restore_presence(assignment.teacher_id, day)
            dropped = True
        return dropped
