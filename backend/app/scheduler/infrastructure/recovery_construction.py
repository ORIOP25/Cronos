"""Repair published positions using current resources and residual demand."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from fractions import Fraction
from time import monotonic
from typing import NamedTuple

from app.scheduler.domain.availability_priority import AvailabilityLedger, is_avoided
from app.scheduler.domain.block_gate import BlockGate
from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    PlanningSnapshot,
    ScheduledLesson,
    allocate_lesson_identity,
    continuous_break_minutes,
)
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.capacity import (
    available_rooms,
    canonical_periods,
    eligible_periods,
    has_inactive_residual,
    residual_minutes,
    rooms_for,
)
from app.scheduler.domain.class_order import ClassTurns
from app.scheduler.domain.pins import pin_wants, pins_at
from app.scheduler.domain.priorities import PriorityWeights
from app.scheduler.domain.priority_value import (
    WeeklyHistory,
    _fills_hour,
    _local_interval,
    _option_measures,
    _pace_lag,
    _pace_peers,
    _preference_value,
    _room_value,
    option_value,
)
from app.scheduler.domain.projection import (
    FutureLesson,
    UnplacedModule,
    project_module_slices,
)
from app.scheduler.domain.role_capacity import iso_week_of
from app.scheduler.domain.subject_gate import SubjectGate
from app.scheduler.domain.teacher_limits import TeacherWeeks
from app.scheduler.domain.travel import (
    class_travel_applies,
    option_building,
    teacher_day_lunch_complies,
    travel_options_for_placements,
    travel_violation_for_placements,
)
from app.scheduler.infrastructure.class_day_repair import repair_class_days
from app.scheduler.infrastructure.class_hour_gate import ClassHourGate
from app.scheduler.infrastructure.construction_support import (
    _continues_open_presence,
    _evitar_kinds,
    _gives_up,
    _longest_presences,
    _minimum_presence_teachers,
    _predecessors_ready,
    _presence_day_complies,
    _presence_left_fits,
    _resource_keys,
    _scarcity,
    _slots_by_day,
    class_day_excess_option_value,
    class_day_gap_refused,
    classes_may_attend,
    complete_chains,
    give_way_to_later_lessons,
    keep_every_hour,
    leaving_no_trace,
    walk_again,
)
from app.scheduler.infrastructure.constructive import (
    _deficit_teachers,
    _fairness_key,
    _fairness_ratios,
    _select_period_in_order,
    strict_window_periods,
)
from app.scheduler.infrastructure.pin_booking import book_pins, walk_steps
from app.scheduler.infrastructure.placement_model import (
    _baseline_sources,
    _build_candidate,
    _module_completed,
    _pair_published_identities,
)


class _Booking(NamedTuple):
    """One lesson booked by a recovery pass, with the credit that undo returns."""

    assignment: Assignment
    period: Period
    room: int
    credit: int
    previous_turns: tuple[tuple[int, int], ...] = ()


def _build_partial_candidate(
    snapshot: PlanningSnapshot,
    selections: Mapping[int, list[tuple[Period, int, int]]],
) -> CandidateSchedule:
    """Like ``_build_candidate``, but the tail of each module sequence stays ``unplaced``."""
    lessons: list[ScheduledLesson] = []
    unplaced: list[UnplacedModule] = []
    used = {lesson.lesson_id for lesson in snapshot.protected_lessons} | set(
        snapshot.reserved_lesson_ids
    )
    sources = _baseline_sources(snapshot)
    for assignment in snapshot.assignments:
        rows = sorted(
            selections.get(assignment.assignment_id, ()),
            key=lambda row: (row[0].school_date, row[0].start_local),
        )
        completed = _module_completed(snapshot, assignment.assignment_id)
        identities = [
            allocate_lesson_identity(assignment.assignment_id, rank, used)
            for rank in range(1, len(rows) + 1)
        ]
        futures = tuple(
            FutureLesson(
                identity,
                period.school_date,
                period.start_local.hour * 60 + period.start_local.minute,
                period.duration_minutes,
                credit,
            )
            for identity, (period, _room, credit) in zip(identities, rows, strict=True)
        )
        slices = project_module_slices(
            assignment.modules,
            completed_minutes=completed,
            lessons=futures,
            require_complete=False,
        )
        by_lesson: dict[int, list] = defaultdict(list)
        placed: dict[int, int] = defaultdict(int)
        for slice_ in slices:
            by_lesson[slice_.lesson_id].append(slice_)
            placed[slice_.module_id] += slice_.credit_minutes
        for module in sorted(assignment.modules, key=lambda row: (row.sequence, row.module_id)):
            left = module.required_minutes - completed[module.module_id] - placed[module.module_id]
            if left > 0:
                unplaced.append(UnplacedModule(assignment.assignment_id, module.module_id, left))
        for identity, ((period, room_id, credit), future) in zip(
            identities, zip(rows, futures, strict=True), strict=True
        ):
            source = sources.get((assignment.assignment_id, period.start_utc, period.end_utc))
            lessons.append(
                ScheduledLesson(
                    lesson_id=identity,
                    assignment_id=assignment.assignment_id,
                    period=period,
                    room_id=room_id,
                    credit_minutes=credit,
                    slices=tuple(by_lesson.get(future.lesson_id, ())),
                    source_lesson_id=source,
                )
            )
    combined = _pair_published_identities(snapshot, (*snapshot.protected_lessons, *lessons))
    ordered = tuple(
        sorted(
            combined,
            key=lambda lesson: (
                lesson.period.school_date,
                lesson.period.start_local,
                lesson.lesson_id,
            ),
        )
    )
    return CandidateSchedule(ordered, unplaced=tuple(unplaced))


def construct_recovery(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    *,
    deadline: float,
    should_cancel: Callable[[], bool] | None = None,
    weights: PriorityWeights | None = None,
    allow_partial: bool = False,
) -> CandidateSchedule | None:
    """Retain valid positions, then fill missing credit at the earliest capacity.

    All current hard rules apply, including newly changed school data.
    The frozen prefix stays physical; future module slices are reprojected.
    An Evitar option is refused while its resource has spare hours (T08). If that
    leaves no schedule, one relaxed pass repeats the recovery without the refusal (T09).
    With ``allow_partial=True``, a pass that cannot complete returns a valid partial
    candidate with ``unplaced`` modules unless interrupted or empty.

    A chain of concentrated assignments that lacks hours gets a second attempt, in which
    its published lessons may move (``complete_chains``).
    """

    def interrupted() -> bool:
        return _interrupted(deadline, should_cancel)

    return keep_every_hour(
        snapshot,
        periods,
        lambda ordered, book_ahead: complete_chains(
            ordered,
            lambda target, released: _construct_passes(
                target,
                periods,
                deadline=deadline,
                should_cancel=should_cancel,
                weights=weights,
                allow_partial=allow_partial,
                released=released,
                book_ahead=book_ahead,
            ),
            interrupted,
            keeps_published=True,
        ),
        interrupted,
    )


def _construct_passes(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    *,
    deadline: float,
    should_cancel: Callable[[], bool] | None,
    weights: PriorityWeights | None,
    allow_partial: bool,
    released: frozenset[int] = frozenset(),
    book_ahead: bool = True,
) -> CandidateSchedule | None:
    """The strict, relaxed, fill and partial passes, in turn, until one gives a plan."""
    strict_periods = strict_window_periods(snapshot, periods, weights)
    candidate, refused = _construct_recovery(
        snapshot,
        strict_periods,
        deadline=deadline,
        should_cancel=should_cancel,
        weights=weights,
        released=released,
        book_ahead=book_ahead,
        strict=weights is None or bool(weights.teacher_preferences or weights.class_preferences),
        keep_partial=allow_partial,
    )
    if (
        candidate is None
        and (refused or strict_periods != periods)
        and not _interrupted(deadline, should_cancel)
    ):
        candidate, _ = _construct_recovery(
            snapshot,
            periods,
            deadline=deadline,
            should_cancel=should_cancel,
            weights=weights,
            released=released,
            book_ahead=book_ahead,
            strict=False,
            keep_partial=allow_partial,
        )
    if candidate is None and weights is not None and not _interrupted(deadline, should_cancel):
        candidate, _ = _construct_recovery(
            snapshot,
            periods,
            deadline=deadline,
            should_cancel=should_cancel,
            weights=weights,
            released=released,
            book_ahead=book_ahead,
            strict=False,
            fill=True,
            keep_partial=allow_partial,
        )
    if candidate is None and allow_partial and not _interrupted(deadline, should_cancel):
        candidate, _ = _construct_recovery(
            snapshot,
            periods,
            deadline=deadline,
            should_cancel=should_cancel,
            weights=weights,
            released=released,
            book_ahead=book_ahead,
            strict=False,
            fill=weights is not None,
            allow_partial=True,
        )
    return candidate


def _interrupted(deadline: float, should_cancel: Callable[[], bool] | None) -> bool:
    return monotonic() >= deadline or (should_cancel is not None and should_cancel())


class _RecoveryPass:
    """One recovery pass owns retained bookings, reversible credit and resources."""

    def __init__(
        self,
        snapshot: PlanningSnapshot,
        periods: tuple[Period, ...],
        *,
        deadline: float,
        should_cancel: Callable[[], bool] | None,
        weights: PriorityWeights | None,
        strict: bool,
        fill: bool,
        allow_partial: bool = False,
    ) -> None:
        self.snapshot = snapshot
        self.periods = periods
        self.deadline = deadline
        self.should_cancel = should_cancel
        self.weights = weights
        self.strict = strict
        self.fill = fill
        self.allow_partial = allow_partial
        self.keep_partial = False
        # Published lessons of these assignments may move.
        self.released: frozenset[int] = frozenset()
        # Pins go first: booked ahead of the walk, or else only offered first.
        self.book_ahead = True
        self.pin_groups: list[tuple[int, date, list[_Booking]]] = []
        # Assignments a block rule refused or delayed: only they gain from a later walk.
        self.held_back: set[int] = set()
        self.initialize_progress()
        self.initialize_reference()
        self.initialize_presence()
        self.initialize_precedence()
        self.class_gate = ClassHourGate.of(snapshot)
        self.subject_gate = SubjectGate.of(snapshot)
        self.teacher_weeks = TeacherWeeks.of(snapshot.school_rules)
        self.class_turns = ClassTurns.of(
            snapshot.school_rules, snapshot.assignments, self.remaining
        )
        self.block_gate = BlockGate.of(snapshot)
        self.hold_order = False
        self.last_eligible: dict[int, datetime] = {}
        self.initialize_protected()

    def initialize_progress(self):
        self.assignments = {row.assignment_id: row for row in self.snapshot.assignments}
        self.remaining = {
            identity: (
                0
                if self.snapshot.teacher_is_inactive(row.teacher_id)
                else residual_minutes(self.snapshot, identity)
            )
            for identity, row in self.assignments.items()
        }
        self.class_initial: dict[int, int] = defaultdict(int)
        for identity, assignment in self.assignments.items():
            for class_id in assignment.class_ids:
                self.class_initial[class_id] += self.remaining[identity]
        self.class_remaining: dict[int, int] = dict(self.class_initial)
        self.class_last_placed: dict[int, int] = defaultdict(int)
        self._place_turn = 0
        self.canonical = canonical_periods(self.periods)
        self.eligible = {}
        self.busy: dict[tuple, list[Period]] = defaultdict(list)
        self.occupancy: dict[tuple, list[tuple[int, int]]] = defaultdict(list)
        self.assignment_occupancy: dict[tuple[int, date], list[tuple[int, int]]] = defaultdict(list)
        self.teacher_day_buildings: dict[tuple, list[tuple[Period, int | None]]] = defaultdict(list)
        self._teacher_week_minutes: dict[tuple[int, tuple[int, int]], int] = defaultdict(int)
        self._weekly_cap_cache: dict[tuple[int, tuple[int, int]], int | None] = {}
        self.class_travel = class_travel_applies(self.snapshot)
        self.protected_intervals: dict[tuple, set[tuple[int, int]]] = defaultdict(set)
        self.selections: dict[int, list[tuple[Period, int, int]]] = defaultdict(list)
        self.protected_ids = {row.lesson_id for row in self.snapshot.protected_lessons}
        self.patterns: dict[tuple, int] = {}
        self.evitar_kinds = _evitar_kinds(self.weights)
        self.home_rooms = {row.class_id: row.room_id for row in self.snapshot.home_rooms}
        self.required = {
            identity: sum(module.required_minutes for module in row.modules)
            for identity, row in self.assignments.items()
        }
        schedulable = {
            identity: row
            for identity, row in self.assignments.items()
            if not self.snapshot.teacher_is_inactive(row.teacher_id)
        }
        self.pace_peers = _pace_peers(schedulable) if self.weights is not None else {}

    def initialize_reference(self):
        # Weekly stability compares a slot with the previous teaching day, as the metric does:
        # retained published lessons and lessons booked so far both count.
        self.weekly_history = WeeklyHistory(self.snapshot)
        for row in (*self.snapshot.protected_lessons, *self.snapshot.baseline_lessons):
            if row.assignment_id in self.assignments:
                for class_id in self.assignments[row.assignment_id].class_ids:
                    self.weekly_history.record(
                        class_id,
                        row.period.school_date,
                        row.period.start_local,
                        row.period.end_local,
                        row.assignment_id,
                    )

    def initialize_presence(self):
        self.dispensed_teachers = self.snapshot.lunch_dispensed_teacher_ids
        self.minimum_teachers = _minimum_presence_teachers(self.snapshot)
        self.slots_by_day = _slots_by_day(self.snapshot)
        self.longest_presence = _longest_presences(
            self.snapshot, self.minimum_teachers, self.slots_by_day
        )
        self.assignments_by_teacher: dict[int, list[Assignment]] = defaultdict(list)
        for row in self.snapshot.assignments:
            self.assignments_by_teacher[row.teacher_id].append(row)
        self.deficit_teachers = (
            _deficit_teachers(
                self.snapshot,
                self.periods,
                self.minimum_teachers,
                self.longest_presence,
                {teacher: self.minutes_left(teacher) for teacher in self.assignments_by_teacher},
            )
            if self.allow_partial and self.minimum_teachers
            else frozenset()
        )
        self.periods_by_date: dict[date, list[Period]] = defaultdict(list)
        for day_period in self.canonical:
            self.periods_by_date[day_period.school_date].append(day_period)

    def initialize_precedence(self):
        self.predecessors: dict[int, list[int]] = defaultdict(list)
        for source, target in self.snapshot.precedences:
            self.predecessors[target].append(source)

    def initialize_protected(self):
        self.protected_end: dict[int, datetime] = {}
        for row in self.snapshot.protected_lessons:
            assignment = self.assignments[row.assignment_id]
            teacher = row.teacher_id or assignment.teacher_id
            self.occupy(assignment, row.period, row.room_id, teacher, fact=True)
            self.protected_intervals[("teacher", teacher, row.period.school_date)].add(
                _local_interval(row.period)
            )
            current_end = self.protected_end.get(row.assignment_id)
            if current_end is None or row.period.end_utc > current_end:
                self.protected_end[row.assignment_id] = row.period.end_utc
        self.last_end: dict[int, datetime] = dict(self.protected_end)

    def prepare_eligible(self):
        for identity, assignment in self.assignments.items():
            if self.interrupted():
                return False
            self.eligible[identity] = set(
                eligible_periods(self.snapshot, assignment, self.canonical)
            )
        return True

    def retain_baseline(self):
        retained: list[_Booking] = []
        last_end = {}
        for row in sorted(
            (*self.snapshot.baseline_lessons, *self.snapshot.protected_lessons),
            key=lambda row: row.period.end_utc,
        ):
            last_end[row.assignment_id] = row.period.end_utc
        earlier = self.block_gate.earlier if self.block_gate else {}
        for row in sorted(
            self.snapshot.baseline_lessons, key=lambda row: (row.period.start_utc, row.lesson_id)
        ):
            if self.interrupted():
                return False
            assignment = self.assignments.get(row.assignment_id)
            if (
                assignment is None
                or row.lesson_id in self.protected_ids
                or self.remaining[row.assignment_id] <= 0
                or not self.ready(row.assignment_id, row.period)
            ):
                continue
            self.patterns.setdefault(
                (row.assignment_id, row.period.school_date.weekday(), row.period.start_local),
                row.room_id,
            )
            if (
                row.assignment_id in self.released
                or row.period not in self.eligible[row.assignment_id]
            ):
                continue
            if any(
                other in last_end and last_end[other] > row.period.start_utc
                for other in earlier.get(row.assignment_id, ())
            ):
                # Published out of the concentration order: only what respects it stays.
                continue
            if (
                self.strict
                and is_avoided(
                    self.snapshot, assignment, row.period, evitar_kinds=self.evitar_kinds
                )
                and not self.pin_wanted(assignment, row.period)
            ):
                # D10: a published lesson now in Evitar moves while the strict pass can
                # place it elsewhere; the relaxed pass keeps the published position.
                continue
            rooms = self.free_rooms(assignment, row.period)
            if not rooms:
                continue
            retained.append(
                self.retain(
                    assignment, row.period, row.room_id if row.room_id in rooms else rooms[0]
                )
            )
        self.release_broken_days(retained)
        return True

    # The pin desk (``pin_booking``): pins are retained, and undone when they cannot stay.

    def start_pins(self) -> None:
        self.pin_bookings: list[_Booking] = []

    def holds_pin(self, assignment_id: int, period: Period) -> bool:
        booked = self.assignment_occupancy.get((assignment_id, period.school_date), ())
        return _local_interval(period) in booked

    def try_pin(self, assignment_id: int, period: Period) -> bool:
        assignment = self.assignments[assignment_id]
        if self.remaining[assignment_id] <= 0:
            return False
        time_ = (period.school_date, period.start_local, period.end_local)
        target = next(
            (
                row
                for row in self.eligible[assignment_id]
                if (row.school_date, row.start_local, row.end_local) == time_
            ),
            None,
        )
        if (
            target is None
            or not self.ready(assignment_id, target)
            or (
                self.block_gate is not None
                and any(
                    self.remaining[row] for row in self.block_gate.earlier.get(assignment_id, ())
                )
            )
            or not self.admits_class_days(assignment, target)
        ):
            return False
        rooms = self.free_rooms(assignment, target)
        if not rooms:
            return False
        # A published lesson already at the pin keeps its room, so it stays the same lesson.
        preferred = [
            row.room_id
            for row in self.snapshot.baseline_lessons
            if row.assignment_id == assignment_id and row.period.start_utc == target.start_utc
        ] or [self.home_rooms.get(class_id) for class_id in assignment.class_ids]
        room = next((row for row in preferred if row in rooms), rooms[0])
        self.pin_bookings.append(self.retain(assignment, target, room))
        return True

    def undo_pins(self, count: int) -> None:
        for _ in range(count):
            self.undo(self.pin_bookings.pop())

    def keep_pins(self, teacher_id: int, day: date) -> None:
        # The presence minimum waits for the published lessons (``settle_pins``).
        if self.pin_bookings:
            self.pin_groups.append((teacher_id, day, self.pin_bookings))

    def settle_pins(self) -> None:
        """Undo the pins of a teacher day that cannot reach the presence minimum."""
        changed = False
        for teacher_id, day, booked in self.pin_groups:
            if teacher_id not in self.minimum_teachers or self.presence_settled(teacher_id, day):
                continue
            changed = True
            if not self.complete_presence(teacher_id, day, booked):
                for booking in reversed(booked):
                    self.undo(booking)
                booked.clear()
        if changed:
            self.initialize_options()

    def presence_settled(self, teacher_id: int, day: date) -> bool:
        return self.complies(teacher_id, day) and self.left_fits(
            teacher_id, self.minutes_left(teacher_id)
        )

    def complete_presence(self, teacher_id: int, day: date, booked: list[_Booking]) -> bool:
        """Add the teacher's other lessons of the date until the day is settled, or none."""
        added: list[_Booking] = []
        for period in self.periods_by_date[day]:
            choice = self.next_presence_lesson(teacher_id, period, [*booked, *added])
            if choice is None:
                continue
            added.append(self.retain(choice[0], period, choice[1]))
            if self.presence_settled(teacher_id, day):
                return True
        for booking in reversed(added):
            self.undo(booking)
        return False

    def classes_ahead(self) -> dict[date, set[int]]:
        ahead: defaultdict[date, set[int]] = defaultdict(set)
        for _teacher_id, day, booked in self.pin_groups:
            for booking in booked:
                ahead[day].update(booking.assignment.class_ids)
        return ahead

    def pin_wanted(self, assignment: Assignment, period: Period) -> bool:
        return pin_wants(self.snapshot, self.assignment_occupancy, assignment.assignment_id, period)

    def allows(
        self,
        assignment: Assignment,
        period: Period,
        planned: Sequence[tuple[Assignment, int]] = (),
    ) -> bool:
        """Whether the pass accepts the preferences; they never refuse a pin."""
        return (
            not self.strict
            or self.pin_wanted(assignment, period)
            or self._ledger.allows(assignment, period, planned, evitar_kinds=self.evitar_kinds)
        )

    def initialize_options(self):
        self._ledger = AvailabilityLedger.build(
            self.snapshot,
            self.eligible,
            self.remaining,
            occupied=(
                (self.assignments[identity], period)
                for identity, rows in self.selections.items()
                for period, _room, _credit in rows
            ),
        )
        self.index_options(self.assignments)

    def index_options(self, identities) -> None:
        self.options_by_period: dict[Period, list[Assignment]] = defaultdict(list)
        for identity, assignment in self.assignments.items():
            if identity in identities and self.remaining[identity] > 0:
                for period in self.eligible[identity]:
                    self.options_by_period[period].append(assignment)

    def out_of_time(self) -> bool:
        """The deadline passed; a cancelled run keeps nothing."""
        cancelled = self.should_cancel is not None and self.should_cancel()
        return not cancelled and self.interrupted()

    def interrupted(self) -> bool:
        return _interrupted(self.deadline, self.should_cancel)

    def ready(self, identity: int, period: Period) -> bool:
        """All predecessor units are finished before the period (WBS 3.4)."""
        return _predecessors_ready(
            self.predecessors, self.remaining, self.last_end, identity, period
        )

    def occupy(
        self,
        assignment: Assignment,
        period: Period,
        room: int,
        teacher: int,
        *,
        fact: bool = False,
    ) -> None:
        if self.block_gate is not None:
            self.block_gate.add(assignment.assignment_id, period, fact=fact)
        if self.subject_gate is not None:
            self.subject_gate.add(assignment.assignment_id, period, fact=fact)
        for key in _resource_keys(
            assignment, room, teacher, period.school_date, self.snapshot.shared_room_ids
        ):
            self.busy[key].append(period)
            if key[0] != "room":
                self.occupancy[key].append(_local_interval(period))
        self.assignment_occupancy[(assignment.assignment_id, period.school_date)].append(
            _local_interval(period)
        )
        placement = (period, option_building(self.snapshot, assignment, room, period))
        self.teacher_day_buildings[("teacher", teacher, period.school_date)].append(placement)
        if self.class_travel:
            for class_id in assignment.class_ids:
                self.teacher_day_buildings[("class", class_id, period.school_date)].append(
                    placement
                )
        if self.teacher_weeks is not None:
            self.teacher_weeks.add(
                teacher, assignment.class_ids, period.school_date, period.duration_minutes
            )
        if self.class_turns is not None:
            self.class_turns.add(
                teacher, assignment.class_ids, period.school_date, period.duration_minutes
            )
        self._teacher_week_minutes[(teacher, iso_week_of(period.school_date))] += (
            period.duration_minutes
        )
        if self.class_gate is not None:
            self.class_gate.add(assignment.class_ids, period)
        for class_id in assignment.class_ids:
            self.weekly_history.record(
                class_id,
                period.school_date,
                period.start_local,
                period.end_local,
                assignment.assignment_id,
            )

    def release(self, assignment: Assignment, period: Period, room: int, teacher: int) -> None:
        if self.block_gate is not None:
            self.block_gate.add(assignment.assignment_id, period, -1)
        if self.subject_gate is not None:
            self.subject_gate.add(assignment.assignment_id, period, -1)
        for key in _resource_keys(
            assignment, room, teacher, period.school_date, self.snapshot.shared_room_ids
        ):
            self.busy[key].remove(period)
            if key[0] != "room":
                self.occupancy[key].remove(_local_interval(period))
        self.assignment_occupancy[(assignment.assignment_id, period.school_date)].remove(
            _local_interval(period)
        )
        placement = (period, option_building(self.snapshot, assignment, room, period))
        self.teacher_day_buildings[("teacher", teacher, period.school_date)].remove(placement)
        if self.class_travel:
            for class_id in assignment.class_ids:
                self.teacher_day_buildings[("class", class_id, period.school_date)].remove(
                    placement
                )
        if self.teacher_weeks is not None:
            self.teacher_weeks.add(
                teacher, assignment.class_ids, period.school_date, period.duration_minutes, -1
            )
        if self.class_turns is not None:
            self.class_turns.add(
                teacher, assignment.class_ids, period.school_date, period.duration_minutes, -1
            )
        self._teacher_week_minutes[(teacher, iso_week_of(period.school_date))] -= (
            period.duration_minutes
        )
        if self.class_gate is not None:
            self.class_gate.add(assignment.class_ids, period, -1)
        for class_id in assignment.class_ids:
            self.weekly_history.release(
                class_id, period.school_date, period.start_local, period.end_local
            )

    def teaching_cap(self, teacher_id: int, period: Period) -> int | None:
        week = iso_week_of(period.school_date)
        key = (teacher_id, week)
        if key not in self._weekly_cap_cache:
            self._weekly_cap_cache[key] = self.snapshot.weekly_teaching_cap(teacher_id, *week)
        return self._weekly_cap_cache[key]

    def free_rooms(self, assignment: Assignment, period: Period) -> tuple[int, ...]:
        rooms, eligible = self._free_rooms_with_eligible(assignment, period)
        self._last_eligible_rooms = (assignment.assignment_id, period, eligible)
        return rooms

    def _eligible_rooms_for_option(
        self, assignment: Assignment, period: Period
    ) -> frozenset[int]:
        last = getattr(self, "_last_eligible_rooms", None)
        if last is not None and last[0] == assignment.assignment_id and last[1] == period:
            return last[2]
        return rooms_for(self.snapshot, assignment, period)

    def _free_rooms_with_eligible(self, assignment: Assignment, period: Period):
        school_date = period.school_date
        lunch = self.snapshot.lunch_rule
        gate = self.block_gate
        if gate is not None and (
            (
                self.hold_order
                and gate.waits(assignment.assignment_id, period, self.remaining, self.last_eligible)
            )
            or gate.refuses(assignment, period)
        ):
            self.held_back.add(assignment.assignment_id)
            return (), frozenset()
        if self.subject_gate is not None and self.subject_gate.refuses(assignment, period):
            self.held_back.add(assignment.assignment_id)
            return (), frozenset()
        for class_id in assignment.class_ids:
            key = ("class", class_id, school_date)
            if any(
                period.start_utc < row.end_utc and row.start_utc < period.end_utc
                for row in self.busy[key]
            ):
                return (), frozenset()
            gate = self.class_gate
            if gate is not None and gate.refuses(class_id, period, self.occupancy[key]):
                return (), frozenset()
            if (
                lunch is not None and (gate is None or not gate.has_turns(class_id, school_date))
            ) and (
                continuous_break_minutes((*self.occupancy[key], _local_interval(period)), lunch)
                < lunch.minimum_minutes
            ):
                return (), frozenset()
        teacher_key = ("teacher", assignment.teacher_id, school_date)
        if any(
            period.start_utc < row.end_utc and row.start_utc < period.end_utc
            for row in self.busy[teacher_key]
        ):
            return (), frozenset()
        cap = self.teaching_cap(assignment.teacher_id, period)
        if cap is not None and (
            self._teacher_week_minutes[(assignment.teacher_id, iso_week_of(school_date))]
            + period.duration_minutes
            > cap
        ):
            return (), frozenset()
        if self.teacher_weeks is not None and self.teacher_weeks.refusing(
            assignment.teacher_id,
            assignment.class_ids,
            school_date,
            period.duration_minutes,
        ):
            return (), frozenset()
        teacher_day = list(self.teacher_day_buildings[teacher_key])
        eligible = rooms_for(self.snapshot, assignment, period)
        allowed_rooms = []
        for room in available_rooms(
            self.snapshot, assignment, period, eligible_rooms=eligible
        ):
            if any(
                period.start_utc < row.end_utc and row.start_utc < period.end_utc
                for row in self.busy[("room", room, school_date)]
            ):
                continue
            trial = [
                *teacher_day,
                (period, option_building(self.snapshot, assignment, room, period)),
            ]
            if travel_violation_for_placements(self.snapshot, trial) is not None:
                continue
            if not teacher_day_lunch_complies(
                self.snapshot, assignment.teacher_id, school_date, trial
            ):
                continue
            if self.class_travel and not classes_may_attend(
                self.snapshot, assignment, period, room, self.teacher_day_buildings
            ):
                continue
            allowed_rooms.append(room)
        preferred = self.patterns.get(
            (assignment.assignment_id, school_date.weekday(), period.start_local)
        )
        return (
            tuple(sorted(allowed_rooms, key=lambda room: (room != preferred, room))),
            eligible,
        )

    def retain(self, assignment: Assignment, period: Period, room: int) -> _Booking:
        identity = assignment.assignment_id
        credit = min(self.remaining[identity], period.duration_minutes)
        self.selections[identity].append((period, room, credit))
        self.remaining[identity] -= credit
        previous_turns = tuple(
            (class_id, self.class_last_placed.get(class_id, 0)) for class_id in assignment.class_ids
        )
        self._place_turn += 1
        for class_id in assignment.class_ids:
            self.class_remaining[class_id] -= credit
            self.class_last_placed[class_id] = self._place_turn
        current_end = self.last_end.get(identity)
        if current_end is None or period.end_utc > current_end:
            self.last_end[identity] = period.end_utc
        self.occupy(assignment, period, room, assignment.teacher_id)
        return _Booking(assignment, period, room, credit, previous_turns)

    def refresh_last_end(self, identity: int) -> None:
        ends = [period.end_utc for period, _room, _credit in self.selections[identity]]
        if identity in self.protected_end:
            ends.append(self.protected_end[identity])
        if ends:
            self.last_end[identity] = max(ends)
        else:
            self.last_end.pop(identity, None)

    def undo(self, booking: _Booking) -> None:
        """Reverse one retain exactly, so the booking leaves no trace in the pass."""
        assignment, period, room, credit, previous_turns = booking
        identity = assignment.assignment_id
        self.selections[identity].remove((period, room, credit))
        self.remaining[identity] += credit
        for class_id in assignment.class_ids:
            self.class_remaining[class_id] += credit
        for class_id, turn in previous_turns:
            self.class_last_placed[class_id] = turn
        self.release(assignment, period, room, assignment.teacher_id)
        self.refresh_last_end(identity)

    def complies(
        self,
        teacher_id: int,
        school_date: date,
        extra: Sequence[tuple[Period, int | None]] = (),
    ) -> bool:
        """True when the teacher's day, with the extra placements, meets the presence rule."""
        key = ("teacher", teacher_id, school_date)
        placements = [*self.teacher_day_buildings[key], *extra]
        return _presence_day_complies(
            (*self.occupancy[key], *(_local_interval(period) for period, _building in extra)),
            self.protected_intervals[key],
            self.minimum_teachers[teacher_id],
            self.snapshot.lunch_rule,
            self.slots_by_day.get(school_date.weekday(), ()),
            self.snapshot.teacher_lunch_intervals(teacher_id, school_date),
            extra_occupied_options=travel_options_for_placements(self.snapshot, placements),
        )

    def release_broken_days(self, retained: Sequence[_Booking]) -> None:
        """Undo the retained lessons of a day that breaks travel, lunch or presence.

        The main loop books them again, so a broken retained day cannot block a valid one.
        """
        days = {(booking.assignment.teacher_id, booking.period.school_date) for booking in retained}
        broken: set[tuple[int, date]] = set()
        for teacher_id, school_date in days:
            key = ("teacher", teacher_id, school_date)
            placements = self.teacher_day_buildings[key]
            if travel_violation_for_placements(self.snapshot, placements) is not None:
                broken.add((teacher_id, school_date))
            elif not teacher_day_lunch_complies(self.snapshot, teacher_id, school_date, placements):
                broken.add((teacher_id, school_date))
            elif teacher_id in self.minimum_teachers and not self.complies(teacher_id, school_date):
                broken.add((teacher_id, school_date))
        for booking in reversed(retained):
            if (booking.assignment.teacher_id, booking.period.school_date) in broken:
                self.undo(booking)

    def minutes_left(self, teacher_id: int) -> int:
        return sum(
            self.remaining[row.assignment_id] for row in self.assignments_by_teacher[teacher_id]
        )

    def left_fits(self, teacher_id: int, left: int) -> bool:
        """Minutes left must still split into valid presences, unless the teacher is in deficit."""
        return teacher_id in self.deficit_teachers or _presence_left_fits(
            left, self.minimum_teachers[teacher_id], self.longest_presence[teacher_id]
        )

    def next_presence_lesson(
        self, teacher_id: int, later: Period, booked: Sequence[_Booking]
    ) -> tuple[Assignment, int] | None:
        """The teacher's next assignment that can teach the later period, with its room."""
        previous = booked[-1].assignment.assignment_id
        candidates = sorted(
            (
                row
                for row in self.assignments_by_teacher[teacher_id]
                if self.remaining[row.assignment_id] > 0
                and later in self.eligible[row.assignment_id]
            ),
            key=lambda row: (
                row.assignment_id != previous,
                -self.remaining[row.assignment_id],
                row.assignment_id,
            ),
        )
        planned = [(booking.assignment, booking.credit) for booking in booked]
        for row in candidates:
            if not self.ready(row.assignment_id, later):
                continue
            if not self.admits_class_days(row, later):
                continue
            rooms = self.free_rooms(row, later)
            if rooms and self.allows(row, later, planned):
                return row, rooms[0]
        return None

    def plan_presence_run(
        self, assignment: Assignment, period: Period, room: int
    ) -> list[_Booking]:
        """Retain the later lessons that complete the teacher's day, or undo them all.

        Returns the retained run starting with the given lesson, or an empty list when the
        rest of the date cannot reach the presence minimum.
        """
        teacher_id = assignment.teacher_id
        booked = [self.retain(assignment, period, room)]
        for later in self.periods_by_date[period.school_date]:
            if later.start_utc <= period.start_utc:
                continue
            choice = self.next_presence_lesson(teacher_id, later, booked)
            if choice is None:
                continue
            booked.append(self.retain(choice[0], later, choice[1]))
            left = self.minutes_left(teacher_id)
            if self.complies(teacher_id, period.school_date) and self.left_fits(teacher_id, left):
                return booked
        for booking in reversed(booked):
            self.undo(booking)
        return []

    def book_block(
        self, assignment: Assignment, period: Period, room: int, length: int
    ) -> list[_Booking]:
        """Retain a whole block and what its teacher's day still needs, or nothing."""
        teacher_id = assignment.teacher_id
        booked = [self.retain(assignment, period, room)]
        for later in self.periods_by_date[period.school_date]:
            if later.start_utc <= period.start_utc:
                continue
            if len(booked) < length:
                if later not in self.eligible[assignment.assignment_id]:
                    continue
                if not self.block_gate.follows(assignment, booked[-1].period, later):
                    break
                rooms = self.free_rooms(assignment, later)
                if not rooms or not self.continues_block(assignment, later, booked):
                    break
                booked.append(self.retain(assignment, later, rooms[0]))
            else:
                choice = self.next_presence_lesson(teacher_id, later, booked)
                if choice is None:
                    continue
                booked.append(self.retain(choice[0], later, choice[1]))
            if len(booked) >= length and (
                teacher_id not in self.minimum_teachers
                or (
                    self.complies(teacher_id, period.school_date)
                    and self.left_fits(teacher_id, self.minutes_left(teacher_id))
                )
            ):
                return booked
        for booking in reversed(booked):
            self.undo(booking)
        return []

    def continues_block(
        self, assignment: Assignment, later: Period, booked: Sequence[_Booking]
    ) -> bool:
        """The Evitar rules a single lesson passes apply to each one of a block.

        The class gap rule needs no second look: a lesson that touches an admitted one
        adds a class gap only by taking the class lunch, which ``free_rooms`` refuses.
        """
        planned = [(booking.assignment, booking.credit) for booking in booked]
        return self.allows(assignment, later, planned)

    def book(self, assignment: Assignment, period: Period, room: int) -> list[_Booking]:
        """Retain a selected lesson, or the presence run that completes its teacher's day.

        Returns the lessons to commit, or an empty list when the lesson must wait.
        """
        if self.subject_gate is not None and self.subject_gate.refuses(assignment, period):
            self.held_back.add(assignment.assignment_id)
            return []
        teacher_id = assignment.teacher_id
        if self.block_gate and self.block_gate.asks_whole_blocks(assignment.assignment_id):
            length = self.block_gate.length(
                assignment, period, self.remaining[assignment.assignment_id]
            )
            if length is None:
                self.held_back.add(assignment.assignment_id)
                return []
            if length > 1:
                booked = self.book_block(assignment, period, room, length)
                if not booked:
                    self.held_back.add(assignment.assignment_id)
                return booked
        if teacher_id not in self.minimum_teachers:
            return [self.retain(assignment, period, room)]
        placement = (period, option_building(self.snapshot, assignment, room, period))
        if not self.complies(teacher_id, period.school_date, (placement,)):
            return self.plan_presence_run(assignment, period, room)
        # Extending a compliant presence must not strand minutes that no split into
        # valid presences could ever teach.
        credit = min(self.remaining[assignment.assignment_id], period.duration_minutes)
        left = self.minutes_left(teacher_id) - credit
        if not self.left_fits(teacher_id, left):
            return []
        return [self.retain(assignment, period, room)]

    def run(self) -> tuple[CandidateSchedule | None, int]:
        if not self.prepare_eligible():
            return None, 0
        stages = self.block_gate.stages() if self.block_gate else ((False, False),)
        self.last_eligible = {
            identity: max(row.start_utc for row in rows)
            for identity, rows in self.eligible.items()
            if rows
        }
        # Before the published lessons, so that one in the way of a pin moves.
        if self.book_ahead:
            book_pins(self.snapshot, self)
        if not self.retain_baseline():
            return None, 0
        self.initialize_options()
        self.settle_pins()
        ahead = self.classes_ahead()
        # Hours that exceed the capacity of the whole calendar fit in no later walk.
        hopeless = bool(self.canonical) and self._ledger.cannot_finish(self.canonical[0])
        for stage, (strict_blocks, self.hold_order) in enumerate(stages):
            periods = self.canonical
            if stage:
                pending = walk_again(self.held_back, self.remaining, self.snapshot.precedences)
                if not pending:
                    break
                # Only a presence run books hours that no block held back in a later walk.
                if (
                    not self.allow_partial
                    and not self.minimum_teachers
                    and any(left and i not in pending for i, left in self.remaining.items())
                ):
                    break
                self.index_options(pending)
                periods = [row for row in self.canonical if row in self.options_by_period]
            if self.block_gate:
                self.block_gate.start_walk(strict_blocks, last=stage == len(stages) - 1)
            for period, served in walk_steps(periods, ahead):
                # Capacity is read forwards only, not on the way back.
                may_give_up = (
                    served is None
                    and not self.allow_partial
                    and (hopeless or stage == len(stages) - 1)
                )
                if self.interrupted() or (
                    may_give_up and _gives_up(self._ledger, period, strict=self.strict)
                ):
                    if stage and self.keep_partial and self.out_of_time():
                        break
                    return None, self._ledger.refused
                options, scores = self.period_options(period, served)
                self.book_period(period, options, scores)
                if not any(self.remaining.values()):
                    break
            if not any(self.remaining.values()):
                break
        self.hold_order = False
        # The walks so far are a plan: a late deadline returns it rather than nothing.
        late = stage > 0 and self.keep_partial and self.out_of_time()
        self.allow_partial = self.allow_partial or late
        return self.finish(late=late)

    def finish(self, *, late: bool = False):
        has_remaining = any(self.remaining.values())
        if (not late and self.interrupted()) or (not self.allow_partial and has_remaining):
            return None, self._ledger.refused
        self.normalize_selections()
        if self.allow_partial:
            candidate = _build_partial_candidate(self.snapshot, self.selections)
            if not candidate.lessons and (has_remaining or candidate.unplaced):
                return None, self._ledger.refused
        elif has_inactive_residual(self.snapshot):
            return None, self._ledger.refused
        else:
            candidate = _build_candidate(self.snapshot, self.selections)
        candidate = repair_class_days(
            self.snapshot,
            self.periods,
            candidate,
            deadline=self.deadline,
            should_cancel=self.should_cancel,
            weights=self.weights,
            strict=self.strict,
            fill=self.fill,
            may_leave_unplaced=self.may_leave_unplaced,
        )
        if candidate.unplaced and not self.allow_partial:
            return None, self._ledger.refused
        valid = validate_candidate(self.snapshot, candidate).valid
        return (candidate if valid else None), self._ledger.refused

    @property
    def may_leave_unplaced(self) -> bool:
        return self.allow_partial or self.keep_partial

    @property
    def enforces_class_days(self) -> bool:
        """Whether the pass refuses a lesson that gives a class a second gap hour."""
        return self.weights is not None and (self.may_leave_unplaced or not self.fill)

    def admits_class_days(self, assignment, period) -> bool:
        """Owner rule: no weighted lesson adds a second gap hour to a class day.

        A necessary lesson is admitted regardless of value, so the rule must hold before
        that check. The fill pass keeps its exception only when the pass may not leave
        hours unplaced, and the unweighted route keeps its rules.
        """
        if not self.enforces_class_days:
            return True
        return not class_day_gap_refused(
            self.occupancy,
            assignment,
            period,
            self.slots_by_day.get(period.school_date.weekday(), ()),
            self.snapshot.lunch_rule,
        )

    def period_options(self, period, served=None):
        options = []
        eligible_by_assignment: dict[int, frozenset[int]] = {}
        for row in self.options_by_period[period]:
            if self.remaining[row.assignment_id] <= 0:
                continue
            if served is not None and served.isdisjoint(row.class_ids):
                continue
            if not self.ready(row.assignment_id, period):
                continue
            rooms = self.free_rooms(row, period)
            if not rooms:
                continue
            if not self.admits_class_days(row, period):
                continue
            if not self.allows(row, period):
                continue
            if self.weights is not None:
                eligible_by_assignment[row.assignment_id] = self._eligible_rooms_for_option(
                    row, period
                )
            options.append((row, rooms))
        scores = {} if self.weights is not None else None
        if self.weights is None:
            self.sort_unweighted_options(options, period)
        else:
            options = self.weighted_options(
                options, period, scores, eligible_by_assignment
            )
        if self.teacher_weeks is not None or pins_at(self.snapshot, period):
            options.sort(key=lambda item: not self.wants(item[0], period))
        options = give_way_to_later_lessons(
            self.snapshot,
            self.class_turns,
            options,
            period,
            scores=scores,
            wants=self.wants,
            day_periods=self.periods_by_date[period.school_date],
            eligible_at=lambda later: self.options_by_period.get(later, ()),
            rooms_at=self.later_rooms,
            left=self.remaining,
            day_buildings=self.teacher_day_buildings,
        )
        return options, scores

    def later_rooms(self, assignment: Assignment, period: Period) -> tuple[int, ...]:
        """Rooms where the pass would teach a later period now, leaving no trace in it."""
        if self.remaining[assignment.assignment_id] <= 0 or not self.ready(
            assignment.assignment_id, period
        ):
            return ()
        with leaving_no_trace(self):
            rooms = self.free_rooms(assignment, period)
            if rooms and not (
                self.admits_class_days(assignment, period)
                and (
                    not self.strict
                    or self._ledger.allows(assignment, period, evitar_kinds=self.evitar_kinds)
                )
            ):
                rooms = ()
            if rooms and self.weights is not None:
                option = self.weighted_option(
                    assignment,
                    rooms,
                    period,
                    {},
                    eligible_rooms=self._eligible_rooms_for_option(assignment, period),
                )
                rooms = option[1][1] if option is not None else ()
            if rooms and not self.would_book(assignment, period, rooms[0]):
                rooms = ()
        return rooms

    def would_book(self, assignment: Assignment, period: Period, room: int) -> bool:
        """Whether ``book`` accepts the lesson now; whatever it retains is undone."""
        # A scratch history: ``undo`` would also drop a published reference of the slot.
        history, self.weekly_history = self.weekly_history, WeeklyHistory(self.snapshot)
        booked = self.book(assignment, period, room)
        for row in reversed(booked):
            self.undo(row)
        self.weekly_history = history
        return bool(booked)

    def weighted_options(self, options, period, scores, eligible_by_assignment=None):
        weighted = []
        for assignment, rooms in options:
            eligible_rooms = (
                None
                if eligible_by_assignment is None
                else eligible_by_assignment.get(assignment.assignment_id)
            )
            option = self.weighted_option(
                assignment, rooms, period, scores, eligible_rooms=eligible_rooms
            )
            if option is not None:
                key, item = option
                if self.allow_partial:
                    key = (
                        *_fairness_key(
                            assignment,
                            self.class_remaining,
                            self.class_initial,
                            self.class_last_placed,
                        ),
                        *key,
                    )
                weighted.append((key, item))
        return [item for _key, item in sorted(weighted, key=lambda row: row[0])]

    def book_period(self, period, options, scores):
        # Legacy passes keep the exact legacy call; only partial passes add fairness,
        # and only a school with activities in shared rooms names them.
        extras = (
            {"fairness": _fairness_ratios(options, self.class_remaining, self.class_initial)}
            if self.allow_partial
            else {}
        )
        if self.snapshot.shared_room_ids:
            extras["shared"] = self.snapshot.shared_room_ids
        for assignment, room in _select_period_in_order(
            options,
            period,
            self.class_turns,
            wants=self.wants,
            deadline=self.deadline,
            scores=scores,
            fill_admitted=scores is not None and not self.strict,
            **extras,
        ):
            for booking in self.book(assignment, period, room):
                self._ledger.place(booking.assignment, booking.credit)

    def wants(self, assignment, period) -> bool:
        """A pin or a teacher week minimum goes first, as an order only (W11)."""
        return self.pin_wanted(assignment, period) or (
            self.teacher_weeks is not None
            and self.teacher_weeks.wants(
                assignment.teacher_id, assignment.class_ids, period.school_date
            )
        )

    def sort_unweighted_options(self, options, period):
        if self.allow_partial:
            options.sort(
                key=lambda item: (
                    self._ledger.priority(item[0], period),
                    self._ledger.unfavorable(item[0], period),
                    *_fairness_key(
                        item[0], self.class_remaining, self.class_initial, self.class_last_placed
                    ),
                    not _continues_open_presence(
                        self.slots_by_day,
                        self.occupancy,
                        item[0].teacher_id,
                        period,
                        self.minimum_teachers,
                    ),
                    item[0].assignment_id,
                )
            )
            return
        options.sort(
            key=lambda item: (
                self._ledger.priority(item[0], period),
                self._ledger.unfavorable(item[0], period),
                -Fraction(
                    self.remaining[item[0].assignment_id],
                    sum(module.required_minutes for module in item[0].modules),
                ),
                not _continues_open_presence(
                    self.slots_by_day,
                    self.occupancy,
                    item[0].teacher_id,
                    period,
                    self.minimum_teachers,
                ),
                item[0].assignment_id,
            )
        )

    def weighted_option(self, assignment, rooms, period, scores, eligible_rooms=None):
        """Keep recovery's value-first room and assignment ordering explicit."""
        identity = assignment.assignment_id
        necessary = self.wants(assignment, period) or self._ledger.is_necessary(
            assignment, period, evitar_kinds=self.evitar_kinds
        )
        urgency = self._ledger.urgency(assignment, period)
        credit = min(self.remaining[identity], period.duration_minutes)
        measures = _option_measures(
            self.snapshot,
            assignment,
            period,
            credit=credit,
            needed_evitar=self._ledger.needed_evitar(
                assignment, period, evitar_kinds=self.evitar_kinds
            ),
            occupancy=self.occupancy,
            day_slots=self.slots_by_day.get(period.school_date.weekday(), ()),
            counts_teacher_single_lessons=assignment.teacher_id not in self.minimum_teachers,
            weekly_references=tuple(
                self.weekly_history.reference(
                    class_id, period.school_date, period.start_local, period.end_local
                )
                for class_id in assignment.class_ids
            ),
            pace_lag=_pace_lag(identity, self.pace_peers[identity], self.required, self.remaining),
            assignment_intervals=self.assignment_occupancy.get((identity, period.school_date), ()),
            measures_subject_together=self.weights.subject_together > 0,
        )
        allowed_rooms = []
        scarcity = _scarcity(self._ledger, assignment, period, credit)
        base_value = option_value(self.weights, measures) + class_day_excess_option_value(
            self.occupancy,
            assignment,
            period,
            self.slots_by_day.get(period.school_date.weekday(), ()),
            self.snapshot.lunch_rule,
        )
        same_room_value = option_value(self.weights, {"class_same_room": -credit})
        preference_value = _preference_value(self.weights, measures)
        option_rooms = (
            rooms_for(self.snapshot, assignment, period)
            if eligible_rooms is None
            else eligible_rooms
        )
        for room in rooms:
            value = _room_value(
                base_value,
                same_room_value,
                assignment,
                room,
                self.home_rooms,
                eligible_room_ids=option_rooms,
            )
            if necessary or _fills_hour(
                value + scarcity, preference_value, strict=self.strict, fill=self.fill
            ):
                allowed_rooms.append((room, value))
                scores[(identity, room)] = (necessary, value, urgency)
        if not allowed_rooms:
            return None
        allowed_rooms.sort(key=lambda pair: (-pair[1], pair[0]))
        return (
            (not necessary, urgency if necessary else 0, -allowed_rooms[0][1], identity),
            (assignment, tuple(room for room, _value in allowed_rooms)),
        )

    def normalize_selections(self):
        for identity, rows in self.selections.items():
            residual = residual_minutes(self.snapshot, identity)
            normalized = []
            for period, room, _credit in sorted(rows, key=lambda row: row[0].start_utc):
                if residual <= 0:
                    break
                credit = min(residual, period.duration_minutes)
                normalized.append((period, room, credit))
                residual -= credit
            self.selections[identity] = normalized


def _construct_recovery(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    *,
    deadline: float,
    should_cancel: Callable[[], bool] | None,
    weights: PriorityWeights | None,
    strict: bool,
    fill: bool = False,
    allow_partial: bool = False,
    keep_partial: bool = False,
    released: frozenset[int] = frozenset(),
    book_ahead: bool = True,
) -> tuple[CandidateSchedule | None, int]:
    """One recovery pass. Strict refuses Evitar options (T08) and counts the refusals."""
    recovery = _RecoveryPass(
        snapshot,
        periods,
        deadline=deadline,
        should_cancel=should_cancel,
        weights=weights,
        strict=strict,
        fill=fill,
        allow_partial=allow_partial,
    )
    recovery.keep_partial = keep_partial
    recovery.released = released
    recovery.book_ahead = book_ahead
    return recovery.run()
