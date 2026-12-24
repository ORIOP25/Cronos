"""Shared construction heuristics; no solver state or OR-Tools imports."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta

from app.scheduler.domain.availability_priority import (
    CLASS,
    RESOURCE_KINDS,
    TEACHER,
    AvailabilityLedger,
    ResourceKey,
    resource_keys,
)
from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    DayGrid,
    GridSlot,
    LunchRule,
    PlanningSnapshot,
    TeacherPresenceRule,
    day_timeline,
)
from app.scheduler.domain.candidate_validation import concentration_chains
from app.scheduler.domain.capacity import canonical_periods, eligible_periods, residual_minutes
from app.scheduler.domain.class_day_gaps import class_day_excess_value, class_day_gap_worsened
from app.scheduler.domain.class_order import ClassTurns
from app.scheduler.domain.pins import open_pins, pin_shortfalls
from app.scheduler.domain.priorities import SCARCITY_UNIT_COST, PriorityWeights
from app.scheduler.domain.priority_value import _grid_interval, _local_interval
from app.scheduler.domain.role_capacity import union_minutes
from app.scheduler.domain.rule_primitives import AssignmentBlock
from app.scheduler.domain.teacher_presence import (
    PresenceLesson,
    longest_presence_minutes,
    presence_minutes_fit,
    teacher_day_complies,
)
from app.scheduler.domain.travel import class_may_attend, option_building


def _scarcity(
    ledger: AvailabilityLedger, assignment: Assignment, period: Period, credit: int
) -> int:
    """T07: an empty hour in a tight calendar is not free, because the lesson must still be
    taught later. The push grows with the tightness of the calendar, up to full.
    """
    return round(SCARCITY_UNIT_COST * credit * ledger.tightness(assignment, period))


def _gives_up(ledger: AvailabilityLedger, period: Period, *, strict: bool) -> bool:
    """Whether a pass stops early because it can no longer place every missing hour.

    A strict pass waits for its first refusal: only a refusal sends the
    construction on to the relaxed pass, and a later one could still come.
    """
    return (ledger.refused > 0 or not strict) and ledger.cannot_finish(period)


def walk_again(
    held_back: AbstractSet[int],
    remaining: Mapping[int, int],
    precedences: Sequence[tuple[int, int]],
) -> set[int]:
    """The assignments a later walk can still serve: those a block held back, and
    those that waited for one of them to finish."""
    pending = {identity for identity in held_back if remaining[identity] > 0}
    while waiting := {
        target
        for source, target in precedences
        if source in pending and target not in pending and remaining[target] > 0
    }:
        pending |= waiting
    return pending


def complete_chains(
    snapshot: PlanningSnapshot,
    build: Callable[[PlanningSnapshot, frozenset[int]], CandidateSchedule | None],
    interrupted: Callable[[], bool],
    *,
    keeps_published: bool = False,
) -> CandidateSchedule | None:
    """Build a plan, and once more when a chain of concentrated assignments lacks hours.

    Whole blocks and published positions are requests, and both can delay the next class
    of a chain. The second plan gives them up for those chains, and is kept only when it
    leaves fewer minutes unplaced.
    """
    plan = build(snapshot, frozenset())
    chains = concentration_chains(snapshot)
    if plan is not None and chains:
        missing = {row.assignment_id for row in plan.unplaced}
        chains = tuple(chain for chain in chains if missing.intersection(chain))
    if not chains or interrupted():
        return plan
    chained = frozenset(identity for chain in chains for identity in chain)
    rules = snapshot.school_rules
    blocks = rules.block_rules.without_minimum(chained)
    published = keeps_published and any(
        row.assignment_id in chained for row in snapshot.baseline_lessons
    )
    if blocks == rules.block_rules and not published:
        return plan
    freed = replace(snapshot, school_rules=replace(rules, block_rules=blocks))
    return _better(snapshot, plan, build(freed, chained))


def _left_out(snapshot: PlanningSnapshot, plan: CandidateSchedule) -> tuple[int, int]:
    """The score of a plan, lower is better: unplaced plus missing pin minutes, then pins."""
    missing = sum(minutes for _pin, minutes in pin_shortfalls(snapshot, plan))
    return sum(row.minutes for row in plan.unplaced) + missing, missing


def _better(
    snapshot: PlanningSnapshot,
    plan: CandidateSchedule | None,
    other: CandidateSchedule | None,
) -> CandidateSchedule | None:
    """The second attempt only when it leaves out less."""
    if plan is None or other is None:
        return plan or other
    return min((plan, other), key=lambda row: _left_out(snapshot, row))


def _minutes_to_place(snapshot: PlanningSnapshot) -> dict[int, int]:
    """The minutes left of each assignment that a plan can still teach."""
    return {
        row.assignment_id: minutes
        for row in snapshot.assignments
        if not snapshot.teacher_is_inactive(row.teacher_id)
        and (minutes := residual_minutes(snapshot, row.assignment_id)) > 0
    }


def over_capacity(
    snapshot: PlanningSnapshot, periods: tuple[Period, ...]
) -> frozenset[ResourceKey]:
    """The teachers and classes with more hours left than the whole calendar can hold."""
    canonical = canonical_periods(periods)
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    remaining = _minutes_to_place(snapshot)
    ledger = AvailabilityLedger.build(
        snapshot,
        {
            identity: eligible_periods(snapshot, assignments[identity], canonical)
            for identity in remaining
        },
        remaining,
        occupied=(
            (assignments[row.assignment_id], row.period) for row in snapshot.protected_lessons
        ),
    )
    return ledger.over_capacity()


def _reached_by_an_overload(
    snapshot: PlanningSnapshot, periods: tuple[Period, ...]
) -> frozenset[ResourceKey]:
    """The teachers and classes over capacity, and all that share lessons to place with them.

    The hours left out move along these links, so no plan places them all and a few
    hours between two plans there are chance.
    """
    reached = set(over_capacity(snapshot, periods))
    open_ids = _minutes_to_place(snapshot) if reached else {}
    waiting = [
        set(resource_keys(row)) for row in snapshot.assignments if row.assignment_id in open_ids
    ]
    while linked := [keys for keys in waiting if not reached.isdisjoint(keys)]:
        waiting = [keys for keys in waiting if reached.isdisjoint(keys)]
        reached.update(*linked)
    return frozenset(reached)


@contextmanager
def leaving_no_trace(construction) -> Iterator[None]:
    """Ask a pass about a later lesson without changing what it has noted."""
    gate = construction.block_gate
    held_back, refused = set(construction.held_back), construction._ledger.refused
    waited = None if gate is None else set(gate.waited)
    try:
        yield
    finally:
        construction.held_back, construction._ledger.refused = held_back, refused
        if gate is not None:
            gate.waited = waited


def keep_every_hour(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    build: Callable[[PlanningSnapshot, bool], CandidateSchedule | None],
    interrupted: Callable[[], bool],
) -> CandidateSchedule | None:
    """W11, W20: a class order or a pin does not cost an hour that the calendar could hold.

    An order chooses inside one period and cannot see what a class will lack later. It
    can also push out another teacher of the class. A pin booked ahead takes a place
    before the others. When hours that the calendar could hold stay out, the plan is
    built again: without the orders, then with the pins only as an order (``build``
    books nothing ahead when its second argument is False), then without either. The
    plan that leaves out less stays (``_left_out``). Hours that an overload reaches do
    not count: a second plan would only double the time there.
    """
    plan = build(snapshot, True)
    rules, pins = snapshot.school_rules, open_pins(snapshot)
    if rules is None or not (rules.class_orders or pins):
        return plan
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    full: frozenset[ResourceKey] | None = None

    def could_help() -> bool:
        """The plan leaves out an hour that the calendar could hold."""
        nonlocal full
        if interrupted() or (plan is not None and not plan.unplaced):
            return False
        if full is None:
            full = _reached_by_an_overload(snapshot, periods)
        if plan is None:
            return not full
        return any(
            not snapshot.teacher_is_inactive(row.teacher_id) and full.isdisjoint(resource_keys(row))
            for row in (assignments[one.assignment_id] for one in plan.unplaced)
        )

    attempts: list[tuple[PlanningSnapshot, bool]] = []
    if rules.class_orders:
        attempts.append((replace(snapshot, school_rules=replace(rules, class_orders=())), True))
    if pins:
        # Without its pin, a lesson at the time of an activity would get a school room.
        closed = tuple(
            AssignmentBlock(identity, period)
            for pin in pins
            if pin.room_ids
            for identity in pin.assignment_ids
            for period in pin.periods
        )
        plain = replace(
            rules, class_orders=(), pins=(), assignment_blocks=(*rules.assignment_blocks, *closed)
        )
        attempts += [(snapshot, False), (replace(snapshot, school_rules=plain), False)]
    for school, book_ahead in attempts:
        if could_help():
            plan = _better(snapshot, plan, build(school, book_ahead))
    return plan


def give_way_to_later_lessons(
    snapshot: PlanningSnapshot,
    turns: ClassTurns | None,
    options: list[tuple[Assignment, tuple[int, ...]]],
    period: Period,
    *,
    scores: Mapping[tuple[int, int], tuple[bool, int, int]] | None,
    wants: Callable[[Assignment, Period], bool],
    day_periods: Sequence[Period],
    eligible_at: Callable[[Period], Iterable[Assignment]],
    rooms_at: Callable[[Assignment, Period], Sequence[int]],
    left: Mapping[int, int],
    day_buildings: Mapping[tuple, Sequence[tuple[Period, int | None]]],
) -> list[tuple[Assignment, tuple[int, ...]]]:
    """W20 between buildings with other hours, where two classes never share a start.

    An option leaves the period when a better class of its teacher could be taught
    later that day and a lesson now would make that impossible: the two overlap, or
    the travel time does not fit between their buildings. A necessary or wanted
    option stays. ``rooms_at`` is the pass's own answer to "can this be taught".

    A teacher changes building once a day. When the lesson would have to leave the
    building the teacher already taught in that day, the other class is judged with
    all the minutes it would then get there: it cannot be undone later.
    """
    if turns is None:
        return options
    day, minutes = period.school_date, period.duration_minutes
    reach = period.end_utc + timedelta(minutes=snapshot.travel_minutes)
    # The walk goes through the periods in order. With the same hours in two buildings,
    # the other building's period at this start is still ahead of this one.
    clashing = [
        row
        for row in (day_periods[day_periods.index(period) + 1 :] if period in day_periods else ())
        if row.start_utc < reach
        and (row.start_utc > period.start_utc or row.building_id != period.building_id)
    ]

    def minutes_from(other: Assignment, first: Period) -> int:
        """Minutes ``other`` could get from ``first`` on, in the building of ``first``."""
        total = sum(
            row.duration_minutes
            for row in day_periods
            if row.start_utc >= first.start_utc
            and row.building_id == first.building_id
            and other in eligible_at(row)
        )
        return min(total, left[other.assignment_id])

    def gives_way(assignment: Assignment, rooms: tuple[int, ...]) -> bool:
        teacher = assignment.teacher_id
        if not clashing or not turns.in_force(teacher, day) or wants(assignment, period):
            return False
        if scores is not None and scores[(assignment.assignment_id, rooms[0])][0]:
            return False
        rank = turns.rank(teacher, assignment.class_ids, day, minutes)
        here = option_building(snapshot, assignment, rooms[0], period)
        taught = day_buildings.get(("teacher", teacher, day), ())
        settled = any(building == here for _period, building in taught)
        for later in clashing:
            for other in eligible_at(later):
                if (
                    other.teacher_id != teacher
                    or turns.rank(teacher, other.class_ids, day, minutes) >= rank
                ):
                    continue
                found = rooms_at(other, later)
                if not found:
                    continue
                moves = option_building(snapshot, other, found[0], later) != here
                if not (moves or period.overlaps(later)):
                    continue
                if not (moves and settled) or (
                    turns.rank(teacher, other.class_ids, day, minutes_from(other, later), minutes)
                    < rank
                ):
                    return True
        return False

    return [
        (assignment, rooms) for assignment, rooms in options if not gives_way(assignment, rooms)
    ]


def _evitar_kinds(weights: PriorityWeights | None) -> frozenset[str]:
    """The resource kinds whose Evitar blocks steer the construction (D01, I05).

    Without weights the construction keeps its availability rules for both kinds.
    """
    if weights is None:
        return RESOURCE_KINDS
    return frozenset(
        kind
        for kind, level in (
            (TEACHER, weights.teacher_preferences),
            (CLASS, weights.class_preferences),
        )
        if level > 0
    )


def _minimum_presence_teachers(snapshot: PlanningSnapshot) -> dict[int, TeacherPresenceRule]:
    """Teachers with a presence minimum, keyed by teacher id."""
    return {
        row.teacher_id: row for row in snapshot.teacher_presence if row.minimum_minutes is not None
    }


def _longest_presences(
    snapshot: PlanningSnapshot,
    rules: Mapping[int, TeacherPresenceRule],
    slots_by_day: Mapping[int, Sequence[GridSlot]],
) -> dict[int, int]:
    """The longest presence each teacher with a minimum can hold on any grid day."""
    result: dict[int, int] = {}
    for teacher_id, rule in rules.items():
        durations = [
            _longest_on(rule, slots, snapshot.lunch_rule) for slots in slots_by_day.values()
        ]
        for lunch_teacher, day in snapshot.teacher_lunch_days:
            if lunch_teacher != teacher_id:
                continue
            slots = slots_by_day.get(day.weekday(), ())
            if slots:
                own_lunch = snapshot.teacher_lunch_intervals(teacher_id, day)
                durations.append(_longest_on(rule, slots, snapshot.lunch_rule, own_lunch))
        result[teacher_id] = max(durations, default=0)
    return result


def _longest_on(
    rule: TeacherPresenceRule,
    slots: Sequence[GridSlot],
    lunch_rule: LunchRule | None,
    own_lunch: Sequence[tuple[int, int]] = (),
) -> int:
    """An upper bound of one presence on these weekday slots.

    Two buildings may add up to one presence, so their shared time counts once.
    """
    hours = [_grid_interval(slot) for slot in slots]
    if len({slot.building_id for slot in slots}) > 1:
        return union_minutes(hours)
    return longest_presence_minutes(rule, hours, lunch_rule=lunch_rule, own_lunch=own_lunch)


def _presence_left_fits(left: int, rule: TeacherPresenceRule, longest: int) -> bool:
    """Minutes left to a teacher must still split into valid presences (no stranded hours)."""
    return presence_minutes_fit(left, minimum=rule.minimum_minutes, longest=longest)


def _presence_day_complies(
    intervals: Iterable[tuple[int, int]],
    protected: AbstractSet[tuple[int, int]],
    rule: TeacherPresenceRule,
    lunch_rule: LunchRule | None,
    day_slots: Sequence[GridSlot],
    own_lunch: Sequence[tuple[int, int]] = (),
    extra_occupied: Sequence[tuple[int, int]] = (),
    extra_occupied_options: Sequence[Sequence[tuple[int, int]]] | None = None,
) -> bool:
    """True when a teacher's booked intervals on one day meet the presence rule."""
    intervals = tuple(intervals)
    lessons = [PresenceLesson(start, end, (start, end) in protected) for start, end in intervals]
    timeline = day_timeline(day_slots, intervals)
    return teacher_day_complies(
        lessons,
        rule,
        lunch_rule=lunch_rule,
        grid_slots=[slot.local_minutes for slot in timeline],
        own_lunch=own_lunch,
        extra_occupied=extra_occupied,
        extra_occupied_options=extra_occupied_options,
    )


def _resource_keys(
    assignment: Assignment,
    room: int,
    teacher: int,
    school_date: date,
    shared_room_ids: frozenset[int],
) -> tuple[tuple, ...]:
    """Busy keys of one lesson: its teacher, room and classes on the date.

    A shared room, of a place outside the school, is never busy.
    """
    return (
        ("teacher", teacher, school_date),
        *((("room", room, school_date),) if room not in shared_room_ids else ()),
        *(("class", class_id, school_date) for class_id in assignment.class_ids),
    )


def classes_may_attend(
    snapshot: PlanningSnapshot,
    assignment: Assignment,
    period: Period,
    room: int,
    day_buildings: Mapping[tuple, Sequence[tuple[Period, int | None]]],
    pending: Sequence[tuple[Assignment, Period, int]] = (),
) -> bool:
    """Every class of the lesson has its travel time from its other lessons of the day.

    ``day_buildings`` holds the booked lessons per ("class", class, date); ``pending``
    the tentative ones of a presence run.
    """
    building = option_building(snapshot, assignment, room, period)
    return all(
        class_may_attend(
            snapshot,
            class_id,
            period,
            building,
            (
                *day_buildings.get(("class", class_id, period.school_date), ()),
                *(
                    (later, option_building(snapshot, row, other, later))
                    for row, later, other in pending
                    if class_id in row.class_ids
                ),
            ),
        )
        for class_id in assignment.class_ids
    )


def class_day_excess_option_value(
    occupancy, assignment: Assignment, period: Period, slots: Sequence[GridSlot], lunch_rule
) -> int:
    """T06 excess-gap term of an option: the excess minutes its classes shed on that date."""
    return class_day_excess_value(
        (occupancy[("class", class_id, period.school_date)] for class_id in assignment.class_ids),
        _local_interval(period),
        slots,
        lunch_rule,
    )


def class_day_gap_refused(
    occupancy, assignment: Assignment, period: Period, slots: Sequence[GridSlot], lunch_rule
) -> bool:
    """Owner rule (23 Oct 2026): the option would give one of its classes a second gap hour."""
    return class_day_gap_worsened(
        (occupancy[("class", class_id, period.school_date)] for class_id in assignment.class_ids),
        _local_interval(period),
        slots,
        lunch_rule,
    )


def _slots_by_day(snapshot: PlanningSnapshot) -> dict[int, DayGrid]:
    return {day: snapshot.day_grid(day) for day in snapshot.grid_weekdays}


def _slot_position_for_interval(slots: Sequence[GridSlot], interval: tuple[int, int]) -> int | None:
    start, end = interval
    for position, slot in enumerate(slots):
        if (
            slot.start_local.hour * 60 + slot.start_local.minute == start
            and slot.end_local.hour * 60 + slot.end_local.minute == end
        ):
            return position
    return None


def _continues_open_presence(
    slots_by_day: dict[int, tuple[GridSlot, ...]],
    occupancy: dict,
    teacher_id: int,
    period: Period,
    presence_rules: dict[int, TeacherPresenceRule],
) -> bool:
    """True when the period extends an open presence of a minimum teacher.

    Adjacency is by grid position, not by wall-clock minutes, so the default
    grid's short inter-block break still counts as continuing. The exact
    minimum/gap semantics live in ``domain/teacher_presence.py`` and the
    validator; this only prefers extending an open run so a presence reaches the
    minimum instead of fragmenting the day.
    """
    if teacher_id not in presence_rules:
        return False
    interval = _local_interval(period)
    booked = occupancy[("teacher", teacher_id, period.school_date)]
    slots = day_timeline(slots_by_day.get(period.school_date.weekday(), ()), (*booked, interval))
    position = _slot_position_for_interval(slots, interval)
    if position is None:
        return False
    return any(
        (other := _slot_position_for_interval(slots, row)) is not None
        and abs(other - position) == 1
        for row in booked
    )


def _next_module(modules, cursor: dict[int, int]) -> int | None:
    for index, module in enumerate(modules):
        if cursor[module.module_id] < module.required_minutes:
            return index
    return None


def _predecessors_ready(
    predecessors: Mapping[int, Sequence[int]],
    remaining: Mapping[int, int],
    last_end: Mapping[int, datetime],
    identity: int,
    period: Period,
) -> bool:
    """All predecessor units must finish before this physical period."""
    return all(
        remaining[source] <= 0 and last_end.get(source, period.start_utc) <= period.start_utc
        for source in predecessors.get(identity, ())
    )
