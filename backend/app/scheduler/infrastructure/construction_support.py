"""Shared construction heuristics; no solver state or OR-Tools imports."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import replace
from datetime import date, datetime

from app.scheduler.domain.availability_priority import (
    CLASS,
    RESOURCE_KINDS,
    TEACHER,
    AvailabilityLedger,
)
from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    DayGrid,
    GridSlot,
    LunchRule,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
    day_timeline,
)
from app.scheduler.domain.candidate_validation import concentration_chains, validate_candidate
from app.scheduler.domain.capacity import available_rooms, eligible_periods
from app.scheduler.domain.class_day_gaps import class_day_excess_value, class_day_gap_worsened
from app.scheduler.domain.priorities import (
    PRIORITY_MULTIPLIERS,
    SCARCITY_UNIT_COST,
    UNIT_COSTS,
    PriorityWeights,
)
from app.scheduler.domain.priority_metrics import (
    lunch_turn_allocation,
    measure_priority_metrics,
    priority_cost,
    typical_lesson_minutes,
)
from app.scheduler.domain.priority_value import _grid_interval, _local_interval
from app.scheduler.domain.role_capacity import union_minutes
from app.scheduler.domain.teacher_presence import (
    PresenceLesson,
    longest_presence_minutes,
    presence_minutes_fit,
    teacher_day_complies,
)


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
    other = build(freed, chained)
    plans = [row for row in (plan, other) if row is not None]
    return min(plans, key=lambda row: sum(one.minutes for one in row.unplaced), default=None)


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
    assignment: Assignment, room: int, teacher: int, school_date: date
) -> tuple[tuple, ...]:
    """Busy keys of one lesson: its teacher, room and classes on the date."""
    return (
        ("teacher", teacher, school_date),
        ("room", room, school_date),
        *(("class", class_id, school_date) for class_id in assignment.class_ids),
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


def _turn_score(counts: Sequence[int]) -> int:
    return sum(count * count for count in counts)


def _minute_interval(period: Period) -> tuple[int, int]:
    return (
        period.start_local.hour * 60 + period.start_local.minute,
        period.end_local.hour * 60 + period.end_local.minute,
    )


def _free_room_for_move(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    assignment: Assignment,
    lesson: ScheduledLesson,
    period: Period,
) -> int | None:
    for room_id in sorted(
        available_rooms(snapshot, assignment, period),
        key=lambda room: room != lesson.room_id,
    ):
        if not any(
            other.lesson_id != lesson.lesson_id
            and other.room_id == room_id
            and other.period.start_utc < period.end_utc
            and period.start_utc < other.period.end_utc
            for other in candidate.lessons
        ):
            return room_id
    return None


def balance_lunch_turns(
    snapshot: PlanningSnapshot,
    periods: Sequence[Period],
    candidate: CandidateSchedule,
    weights: PriorityWeights,
) -> CandidateSchedule:
    """Move lessons to the least-used lunch turn of their building and date.

    It only accepts a move the validator allows and the weighted priority cost
    does not worsen, so the small balancing cost never overrides a priority.
    """
    rules = snapshot.school_rules.class_hours if snapshot.school_rules else None
    if rules is None or not any(len(turns) >= 2 for _key, turns in rules.lunch_turns):
        return candidate
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    class_ids = sorted({cid for row in assignments.values() for cid in row.class_ids})
    protected_ids = {row.lesson_id for row in snapshot.protected_lessons}
    eligible: dict[int, tuple[Period, ...]] = {}
    lesson_minutes = typical_lesson_minutes(snapshot.grid_slots)
    max_moves = max(1, len(class_ids) // 2)
    attempts = 0
    max_attempts = max(20, len(class_ids) * 6)
    moves = 0

    def cost_of(plan: CandidateSchedule) -> int:
        return priority_cost(
            measure_priority_metrics(snapshot, plan),
            weights,
            origin=snapshot.origin,
            lesson_minutes=lesson_minutes,
            preferred_end_date=snapshot.preferred_end_date,
        )

    while moves < max_moves and attempts < max_attempts:
        by_class_day: dict[tuple[int, date], list[ScheduledLesson]] = defaultdict(list)
        for lesson in candidate.lessons:
            assignment = assignments.get(lesson.assignment_id)
            if assignment is None:
                continue
            for class_id in assignment.class_ids:
                by_class_day[(class_id, lesson.period.school_date)].append(lesson)
        before_cost = cost_of(candidate)
        accepted = None
        for day in sorted({lesson.period.school_date for lesson in candidate.lessons}):
            buildings = sorted(
                {
                    snapshot.class_building_on(class_id, day)
                    for class_id in class_ids
                    if by_class_day.get((class_id, day))
                },
                key=lambda value: value or 0,
            )
            for building in buildings:
                turns = rules.turns_for(building)
                if len(turns) < 2:
                    continue
                peers = [
                    class_id
                    for class_id in class_ids
                    if snapshot.class_building_on(class_id, day) == building
                    and by_class_day.get((class_id, day))
                ]
                if not peers:
                    continue
                intervals = {
                    class_id: [
                        _minute_interval(row.period) for row in by_class_day[(class_id, day)]
                    ]
                    for class_id in peers
                }
                counts, choices = lunch_turn_allocation(snapshot, building, intervals)
                if not counts or max(counts) - min(counts) <= 1:
                    continue
                low = min(counts)
                over = sorted(
                    (class_id for class_id, choice in choices.items() if counts[choice] > low),
                    key=lambda class_id: (-counts[choices[class_id]], class_id),
                )
                for class_id in over:
                    for lesson in sorted(
                        by_class_day[(class_id, day)], key=lambda row: row.lesson_id
                    ):
                        if lesson.lesson_id in protected_ids:
                            continue
                        assignment = assignments[lesson.assignment_id]
                        if snapshot.teacher_is_inactive(assignment.teacher_id):
                            continue
                        if assignment.assignment_id not in eligible:
                            eligible[assignment.assignment_id] = eligible_periods(
                                snapshot, assignment, tuple(periods)
                            )
                        for target in eligible[assignment.assignment_id]:
                            if (
                                target.school_date != day
                                or target.duration_minutes != lesson.period.duration_minutes
                                or (
                                    target.start_utc == lesson.period.start_utc
                                    and target.end_utc == lesson.period.end_utc
                                )
                            ):
                                continue
                            attempts += 1
                            if attempts > max_attempts:
                                break
                            changed = {peer: list(rows) for peer, rows in intervals.items()}
                            old = _minute_interval(lesson.period)
                            if old in changed[class_id]:
                                changed[class_id].remove(old)
                            changed[class_id].append(_minute_interval(target))
                            after_counts, _choices = lunch_turn_allocation(
                                snapshot, building, changed
                            )
                            if _turn_score(after_counts) >= _turn_score(counts):
                                continue
                            room_id = _free_room_for_move(
                                snapshot, candidate, assignment, lesson, target
                            )
                            if room_id is None:
                                continue
                            moved = replace(lesson, period=target, room_id=room_id)
                            trial = CandidateSchedule(
                                tuple(
                                    moved if row.lesson_id == lesson.lesson_id else row
                                    for row in candidate.lessons
                                ),
                                unplaced=candidate.unplaced,
                            )
                            if not validate_candidate(snapshot, trial).valid:
                                continue
                            after_cost = cost_of(trial)
                            if snapshot.strategy == SchedulingStrategy.ADAPTIVE_RECOVERY:
                                after_cost += (
                                    PRIORITY_MULTIPLIERS[weights.update_stability]
                                    * UNIT_COSTS["update_stability"]
                                )
                            if after_cost > before_cost:
                                continue
                            accepted = trial
                            break
                        if accepted is not None:
                            break
                    if accepted is not None:
                        break
                if accepted is not None:
                    break
            if accepted is not None:
                break
        if accepted is None:
            break
        candidate = accepted
        moves += 1
    return candidate
