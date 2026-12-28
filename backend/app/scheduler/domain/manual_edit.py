"""One lesson moved, created or removed by hand: the only judge of the edit (W02).

The list of places of a lesson and the writing of the edit call the same functions.
They use the checks of ``validate_candidate``, so what an edit accepts the next
generation accepts too. The published timetable may already break a rule: an edit is
refused only when it breaks something more.

The judge differs from the validator in two points:

- a new short day refuses a move or a creation even where the validator would accept it
  at the end of the year;
- a removal may leave a partial lesson in a unit with hours to place. The validator asks
  for complete lessons there; the next generation completes them.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum

from .calendar import Period
from .candidate import (
    Assignment,
    PlanningSnapshot,
    ScheduledLesson,
    UnavailableResource,
)
from .candidate_validation import (
    ValidationViolation,
    ValidationViolationCode,
    concentration_pairs,
    day_rule_breaches,
    day_violations,
    lesson_violations,
)
from .capacity import period_in_building
from .class_day_gaps import class_day_gap_minutes
from .day_swap import clashing, ordered_rooms, out_of_order
from .pins import booked_intervals, is_pinned
from .projection import (
    FutureLesson,
    ModuleSlice,
    UnplacedModule,
    project_module_slices,
    project_unplaced_modules,
)
from .role_capacity import iso_week_of

_Code = ValidationViolationCode


class Refusal(StrEnum):
    """Why an edit is impossible. The first of a list is the one to show."""

    PAST = "PAST"
    OUT_OF_CALENDAR = "OUT_OF_CALENDAR"
    NO_HOURS_LEFT = "NO_HOURS_LEFT"
    OTHER_LENGTH = "OTHER_LENGTH"
    CLASS_BUSY = "CLASS_BUSY"
    TEACHER_BUSY = "TEACHER_BUSY"
    CLASS_UNAVAILABLE = "CLASS_UNAVAILABLE"
    TEACHER_UNAVAILABLE = "TEACHER_UNAVAILABLE"
    SCHOOL_RULE = "SCHOOL_RULE"
    LUNCH = "LUNCH"
    CLASS_HOURS = "CLASS_HOURS"
    SHORT_DAY = "SHORT_DAY"
    TEACHER_HOURS = "TEACHER_HOURS"
    TEACHER_PRESENCE = "TEACHER_PRESENCE"
    BLOCK = "BLOCK"
    MODULE_ORDER = "MODULE_ORDER"
    TRAVEL = "TRAVEL"
    NO_ROOM = "NO_ROOM"
    INVALID = "INVALID"


class Notice(StrEnum):
    """What an edit costs without being forbidden (W12)."""

    TEACHER_DISCOURAGED = "TEACHER_DISCOURAGED"
    CLASS_GAP = "CLASS_GAP"
    OTHER_ROOM = "OTHER_ROOM"
    SHORT_DAY = "SHORT_DAY"
    GROUP_DAY_HOURS = "GROUP_DAY_HOURS"


class Lock(StrEnum):
    """Why a lesson cannot be edited at all (W06)."""

    STARTED = "STARTED"
    FIXED_TIME = "FIXED_TIME"


_REFUSAL_OF = {
    _Code.INACTIVE_TEACHER: Refusal.TEACHER_UNAVAILABLE,
    _Code.OUT_OF_CALENDAR: Refusal.OUT_OF_CALENDAR,
    _Code.EDITABLE_WINDOW_VIOLATION: Refusal.PAST,
    _Code.INELIGIBLE_ROOM: Refusal.NO_ROOM,
    _Code.NOT_IN_GRID: Refusal.OUT_OF_CALENDAR,
    _Code.MODULE_HOLD: Refusal.SCHOOL_RULE,
    _Code.SIMULTANEOUS_LIMIT: Refusal.SCHOOL_RULE,
    _Code.LUNCH_BREAK_VIOLATION: Refusal.LUNCH,
    _Code.CLASS_LUNCH: Refusal.LUNCH,
    _Code.CLASS_HOUR_LIMIT: Refusal.CLASS_HOURS,
    _Code.SHORT_DAY: Refusal.SHORT_DAY,
    _Code.ROLE_CAPACITY: Refusal.TEACHER_HOURS,
    _Code.TEACHER_HOUR_LIMIT: Refusal.TEACHER_HOURS,
    _Code.TEACHER_DAY_LIMIT: Refusal.TEACHER_HOURS,
    _Code.TEACHER_PRESENCE_VIOLATION: Refusal.TEACHER_PRESENCE,
    _Code.BLOCK_SHAPE: Refusal.BLOCK,
    _Code.PRECEDENCE_VIOLATION: Refusal.MODULE_ORDER,
    _Code.CONCENTRATION_ORDER: Refusal.MODULE_ORDER,
    _Code.TRAVEL_VIOLATION: Refusal.TRAVEL,
}
_BUSY = {
    UnavailableResource.CLASS: Refusal.CLASS_BUSY,
    UnavailableResource.TEACHER: Refusal.TEACHER_BUSY,
    UnavailableResource.ROOM: Refusal.NO_ROOM,
}
_ORDER = {reason: index for index, reason in enumerate(Refusal)}


@dataclass(frozen=True)
class Verdict:
    refusals: tuple[Refusal, ...] = ()
    notices: tuple[Notice, ...] = ()

    @property
    def accepted(self) -> bool:
        return not self.refusals


@dataclass(frozen=True)
class Place:
    """One grid time for a lesson: with a room when it is possible, with a reason when not."""

    period: Period
    lesson: ScheduledLesson | None
    verdict: Verdict


@dataclass(frozen=True)
class Occupied:
    """A published lesson that the plan no longer holds, but the timetable still shows."""

    lesson_id: int
    period: Period
    teacher_id: int
    room_id: int
    class_ids: tuple[int, ...]


class HandEditor:
    """Judges edits of one published timetable.

    ``snapshot.baseline_lessons`` must hold every lesson of the weeks in question and of
    the assignments that the edited one waits for or that wait for it.
    """

    def __init__(self, snapshot: PlanningSnapshot, occupied: Iterable[Occupied] = ()) -> None:
        # The stability window holds a generation back, not a person (F5-R27): only a
        # lesson that already started is a fact here.
        self.snapshot = replace(
            snapshot,
            protected_lessons=tuple(
                row
                for row in snapshot.protected_lessons
                if snapshot.now_utc is not None and row.period.start_utc <= snapshot.now_utc
            ),
            protected_dates=frozenset(),
        )
        self.lessons = snapshot.baseline_lessons
        self.occupied = tuple(occupied)
        self.assignments = {row.assignment_id: row for row in snapshot.assignments}
        self._by_week: dict[tuple[int, int], list[ScheduledLesson]] = defaultdict(list)
        self._by_assignment: dict[int, list[ScheduledLesson]] = defaultdict(list)
        for lesson in self.lessons:
            self._by_week[iso_week_of(lesson.period.school_date)].append(lesson)
            self._by_assignment[lesson.assignment_id].append(lesson)
        self._pairs = tuple({*snapshot.precedences, *concentration_pairs(snapshot)})

    # ------------------------------------------------------------------ questions

    def lock(self, lesson: ScheduledLesson) -> Lock | None:
        if self._started(lesson.period):
            return Lock.STARTED
        booked = booked_intervals(self._by_assignment[lesson.assignment_id])
        if is_pinned(self.snapshot, booked, lesson.assignment_id, lesson.period):
            return Lock.FIXED_TIME
        return None

    def missing_minutes(self, assignment_id: int) -> int:
        """The minutes that no published lesson gives yet."""
        return (
            sum(row.required_minutes for row in self.assignments[assignment_id].modules)
            - sum(self.snapshot.executed_for(assignment_id).values())
            - sum(row.credit_minutes for row in self._by_assignment[assignment_id])
        )

    def places(self, lesson: ScheduledLesson, periods: Iterable[Period]) -> list[Place]:
        """Every other time of ``periods`` on the grid of the lesson's classes."""
        assignment = self.assignments[lesson.assignment_id]
        return [
            self._best_room(lesson, lesson, period)
            for period in periods
            if period_in_building(self.snapshot, assignment, period)
            and not (period.overlaps(lesson.period))
        ]

    def draft(self, assignment_id: int, period: Period, lesson_id: int) -> ScheduledLesson:
        """A new lesson, with no more credit than the hours left."""
        assignment = self.assignments[assignment_id]
        return ScheduledLesson(
            lesson_id=lesson_id,
            assignment_id=assignment_id,
            period=period,
            room_id=self._usual_room(assignment),
            credit_minutes=max(
                1, min(period.duration_minutes, self.missing_minutes(assignment_id))
            ),
            slices=(),
            class_ids=assignment.class_ids,
        )

    def offer(self, assignment_id: int, period: Period, lesson_id: int) -> Place:
        """A new lesson of the assignment at ``period``, possible or not."""
        return self._best_room(None, self.draft(assignment_id, period, lesson_id), period)

    def lessons_of(self, assignment_id: int) -> tuple[ScheduledLesson, ...]:
        return tuple(self._by_assignment.get(assignment_id, ()))

    # ------------------------------------------------------------------ the judge

    def judge(
        self,
        before: ScheduledLesson | None,
        after: ScheduledLesson | None,
        *,
        restoring: bool = False,
    ) -> Verdict:
        """Move (both), create (no ``before``) or remove (no ``after``).

        ``restoring`` creates again a lesson that was removed, with the credit it had.
        """
        edited = after or before
        assignment = self.assignments[edited.assignment_id]
        refusals: set[Refusal] = set()
        notices: set[Notice] = set()
        if before is None and self.missing_minutes(assignment.assignment_id) <= 0:
            return Verdict((Refusal.NO_HOURS_LEFT,))
        if after is not None:
            refusals |= self._own_refusals(before, after, assignment, restoring)
            if refusals:
                # The day rules of an impossible hour say nothing useful and cost the most.
                return _verdict(refusals, notices)
        refusals |= self._order_refusals(before, after, assignment, restoring)
        for day in {row.period.school_date for row in (before, after) if row is not None}:
            old, new = self._around(before, after, assignment, day)
            broken = day_rule_breaches(self.snapshot, new, day) - day_rule_breaches(
                self.snapshot, old, day
            )
            refusals |= {_refusal(key[0]) for key in broken}
            for class_id in assignment.class_ids:
                was, now = (self._class_day(rows, class_id, day) for rows in (old, new))
                if self._short(class_id, day, now) and not self._short(class_id, day, was):
                    if after is None:
                        notices.add(Notice.SHORT_DAY)
                    else:
                        refusals.add(Refusal.SHORT_DAY)
                if self._gap(class_id, day, now) > self._gap(class_id, day, was):
                    notices.add(Notice.CLASS_GAP)
                if after is not None and day == after.period.school_date:
                    if self._group_day_over(class_id, day, now) > self._group_day_over(
                        class_id, day, was
                    ):
                        notices.add(Notice.GROUP_DAY_HOURS)
        if after is not None:
            if self._discouraged(after, assignment):
                notices.add(Notice.TEACHER_DISCOURAGED)
            if before is not None and before.room_id != after.room_id:
                notices.add(Notice.OTHER_ROOM)
        return _verdict(refusals, notices)

    def slices(self, assignment_id: int, lessons: Sequence[ScheduledLesson]) -> list[ModuleSlice]:
        """The modules that ``lessons`` give, in chronological order (F5-I09)."""
        if not lessons:
            return []
        return list(
            project_module_slices(
                self.assignments[assignment_id].modules,
                completed_minutes=self.snapshot.executed_for(assignment_id),
                lessons=_future(lessons),
                require_complete=False,
            )
        )

    def unplaced(
        self, assignment_id: int, lessons: Sequence[ScheduledLesson]
    ) -> tuple[UnplacedModule, ...]:
        """The modules with minutes that ``lessons`` do not give."""
        return project_unplaced_modules(
            self.assignments[assignment_id].modules,
            completed_minutes=self.snapshot.executed_for(assignment_id),
            lessons=_future(lessons),
            assignment_id=assignment_id,
        )

    def after_edit(
        self, before: ScheduledLesson | None, after: ScheduledLesson | None
    ) -> list[ScheduledLesson]:
        """The lessons of the edited assignment once the edit is made."""
        rows = [
            row
            for row in self._by_assignment[(after or before).assignment_id]
            if before is None or row.lesson_id != before.lesson_id
        ]
        return rows if after is None else [*rows, after]

    # ------------------------------------------------------------------ parts

    def _usual_room(self, assignment: Assignment) -> int:
        """The home room of its classes, when the unit can use it."""
        eligible = assignment.eligible_room_ids
        homes = (
            row.room_id
            for row in self.snapshot.home_rooms
            if row.class_id in assignment.class_ids and row.room_id in eligible
        )
        return next(homes, min(eligible))

    def _best_room(
        self, before: ScheduledLesson | None, draft: ScheduledLesson, period: Period
    ) -> Place:
        assignment = self.assignments[draft.assignment_id]
        if self._started(period):
            return Place(period, None, Verdict((Refusal.PAST,)))
        if before is not None and period.duration_minutes != before.period.duration_minutes:
            return Place(period, None, Verdict((Refusal.OTHER_LENGTH,)))
        refused: Verdict | None = None
        for room_id in ordered_rooms(self.snapshot, draft, assignment, period):
            after = replace(draft, period=period, room_id=room_id)
            verdict = self.judge(before, after)
            if verdict.accepted:
                return Place(period, after, verdict)
            if refused is None or refused.refusals == (Refusal.NO_ROOM,):
                refused = verdict
            # Another room only helps when the room, or the way to it, is the problem.
            if set(verdict.refusals) - {Refusal.NO_ROOM, Refusal.TRAVEL}:
                break
        return Place(period, None, refused or Verdict((Refusal.NO_ROOM,)))

    def _own_refusals(
        self,
        before: ScheduledLesson | None,
        after: ScheduledLesson,
        assignment: Assignment,
        restoring: bool,
    ) -> set[Refusal]:
        """What is wrong with the lesson by itself, and who is busy at that time."""
        if self._started(after.period):
            return {Refusal.PAST}
        if before is not None and after.period.duration_minutes != before.period.duration_minutes:
            return {Refusal.OTHER_LENGTH}
        # Creating gives no more than the hours left; a shorter credit is the last lesson.
        if before is None:
            most = min(after.period.duration_minutes, self.missing_minutes(after.assignment_id))
            if after.credit_minutes > most or (after.credit_minutes < most and not restoring):
                return {Refusal.INVALID}
        found: set[Refusal] = set()
        for row in lesson_violations(self.snapshot, after, assignments=self.assignments):
            # The modules are given out again after the edit: see ``_order_refusals``.
            if row.code not in (_Code.SLICE_MISMATCH, _Code.MODULE_HOLD):
                found.add(self._resource_refusal(row, after, assignment))
        others = [
            row
            for row in self._by_week[iso_week_of(after.period.school_date)]
            if row.period.school_date == after.period.school_date
            and row.lesson_id != after.lesson_id
        ]
        found |= {
            _BUSY[resource]
            for resource in clashing(after, others, self.assignments, self.snapshot.shared_room_ids)
        }
        teacher_id = after.teacher_id or assignment.teacher_id
        for row in self.occupied:
            if not row.period.overlaps(after.period):
                continue
            if row.room_id == after.room_id and row.room_id not in self.snapshot.shared_room_ids:
                found.add(Refusal.NO_ROOM)
            if row.teacher_id == teacher_id:
                found.add(Refusal.TEACHER_BUSY)
            if set(row.class_ids) & set(assignment.class_ids):
                found.add(Refusal.CLASS_BUSY)
        return found

    def _resource_refusal(
        self, row: ValidationViolation, lesson: ScheduledLesson, assignment: Assignment
    ) -> Refusal:
        if row.code is not _Code.RESOURCE_UNAVAILABLE:
            return _refusal(row.code)
        rules = self.snapshot.school_rules
        if rules and any(
            period.overlaps(lesson.period)
            for class_id in assignment.class_ids
            for period in rules.group_periods_on(class_id, lesson.period.school_date)
        ):
            return Refusal.CLASS_BUSY
        if row.resource_type == UnavailableResource.ROOM.value:
            return Refusal.NO_ROOM
        if row.resource_type == UnavailableResource.CLASS.value:
            return Refusal.CLASS_UNAVAILABLE
        if rules and rules.blocks(lesson.assignment_id, lesson.period):
            return Refusal.SCHOOL_RULE
        return Refusal.TEACHER_UNAVAILABLE

    def _order_refusals(
        self,
        before: ScheduledLesson | None,
        after: ScheduledLesson | None,
        assignment: Assignment,
        restoring: bool,
    ) -> set[Refusal]:
        """The order of the units and of the modules, and the held modules."""
        identity = assignment.assignment_id
        found: set[Refusal] = set()
        missing = self.missing_minutes(identity)
        for source, target in self.snapshot.precedences:
            # The validator accepts no lesson of a unit whose predecessor lacks hours.
            if before is None and target == identity and self.missing_minutes(source) > 0:
                found.add(Refusal.MODULE_ORDER)
            if after is None and source == identity and missing <= 0:
                if any(not self._started(row.period) for row in self._by_assignment[target]):
                    found.add(Refusal.MODULE_ORDER)
        tied = {identity}
        tied.update(other for pair in self._pairs if identity in pair for other in pair)
        edited = self.after_edit(before, after)
        rest = [row for key in tied - {identity} for row in self._by_assignment[key]]
        old = self._by_assignment[identity]
        if after is not None:
            broken = out_of_order(self.snapshot, [*rest, *edited]) - out_of_order(
                self.snapshot, [*rest, *old]
            )
            if restoring:
                broken.discard(("partial", after.lesson_id))
            if broken:
                found.add(Refusal.MODULE_ORDER)
        rules = self.snapshot.school_rules
        if rules and rules.module_holds:
            if self._held(identity, edited) > self._held(identity, old):
                found.add(Refusal.SCHOOL_RULE)
        return found

    def _held(self, assignment_id: int, lessons: Sequence[ScheduledLesson]) -> int:
        """Future lessons that credit a module held by a rule on their date."""
        modules: dict[int, set[int]] = defaultdict(set)
        for piece in self.slices(assignment_id, lessons):
            modules[piece.lesson_id].add(piece.module_id)
        return sum(
            any(
                hold.module_id in modules[row.lesson_id]
                for hold in self.snapshot.school_rules.module_holds_on(
                    assignment_id, row.period.school_date
                )
            )
            for row in lessons
            if not self._started(row.period)
        )

    def _around(
        self,
        before: ScheduledLesson | None,
        after: ScheduledLesson | None,
        assignment: Assignment,
        day: date,
    ) -> tuple[list[ScheduledLesson], list[ScheduledLesson]]:
        """The lessons of that week that share a day rule with the edit: without and with it."""
        edited = after or before
        teacher_id = edited.teacher_id or assignment.teacher_id
        rules = self.snapshot.school_rules
        limited = {
            other
            for limit in (rules.simultaneous_limits if rules else ())
            if assignment.assignment_id in limit.assignment_ids
            for other in limit.assignment_ids
        }
        week = iso_week_of(day)
        old = []
        for row in self._by_week[week]:
            owner = self.assignments[row.assignment_id]
            if (
                (row.teacher_id or owner.teacher_id) == teacher_id
                or set(owner.class_ids) & set(assignment.class_ids)
                or (row.period.school_date == day and row.assignment_id in limited)
            ):
                old.append(row)
        new = [row for row in old if before is None or row.lesson_id != before.lesson_id]
        if after is not None and iso_week_of(after.period.school_date) == week:
            new.append(after)
        return old, new

    def _class_day(
        self, lessons: Sequence[ScheduledLesson], class_id: int, day: date
    ) -> list[ScheduledLesson]:
        return [
            row
            for row in lessons
            if row.period.school_date == day
            and class_id in self.assignments[row.assignment_id].class_ids
        ]

    def _short(self, class_id: int, day: date, lessons: Sequence[ScheduledLesson]) -> bool:
        return any(
            row.code is _Code.SHORT_DAY
            for row in day_violations(self.snapshot, class_id, day, lessons)
        )

    def _gap(self, class_id: int, day: date, lessons: Sequence[ScheduledLesson]) -> int:
        return class_day_gap_minutes(self.snapshot, class_id, day, [row.period for row in lessons])

    def _group_day_over(self, class_id: int, day: date, lessons: Sequence[ScheduledLesson]) -> int:
        """Minutes above the daily maximum of a student who is also in a group that day."""
        rules = self.snapshot.school_rules
        maximum = rules.class_hours.max_day_minutes if rules and rules.class_hours else None
        groups = rules.group_periods_on(class_id, day) if rules else ()
        if maximum is None or not groups:
            return 0
        minutes = sum(row.period.duration_minutes for row in lessons)
        # Parallel groups of one class are one hour for a student.
        minutes += _minutes({(row.start_utc, row.end_utc) for row in groups})
        return max(0, minutes - maximum)

    def _discouraged(self, lesson: ScheduledLesson, assignment: Assignment) -> bool:
        teacher_id = lesson.teacher_id or assignment.teacher_id
        day = lesson.period.school_date
        return any(
            row.overlaps(lesson.period)
            for row in (
                *self.snapshot.soft_unavailable_on(UnavailableResource.TEACHER, teacher_id, day),
                *self.snapshot.role_unavailable_on(UnavailableResource.TEACHER, teacher_id, day),
            )
        )

    def _started(self, period: Period) -> bool:
        return self.snapshot.now_utc is not None and period.start_utc <= self.snapshot.now_utc


def _minutes(intervals: Iterable[tuple]) -> int:
    return sum(int((end - start).total_seconds()) // 60 for start, end in intervals)


def _future(lessons: Sequence[ScheduledLesson]) -> tuple[FutureLesson, ...]:
    return tuple(
        FutureLesson(
            row.lesson_id,
            row.period.school_date,
            row.period.start_local.hour * 60 + row.period.start_local.minute,
            row.period.duration_minutes,
            row.credit_minutes,
        )
        for row in lessons
    )


def _refusal(code: ValidationViolationCode) -> Refusal:
    return _REFUSAL_OF.get(code, Refusal.INVALID)


def _verdict(refusals: Iterable[Refusal], notices: Iterable[Notice]) -> Verdict:
    return Verdict(
        tuple(sorted(refusals, key=_ORDER.__getitem__)),
        tuple(row for row in Notice if row in set(notices)),
    )
