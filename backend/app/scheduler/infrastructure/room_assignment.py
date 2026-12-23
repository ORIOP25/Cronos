"""Room pass by the home-room policy (T10): only ``room_id`` of editable lessons changes.

Periods are processed in chronological order. Each period is a min-cost matching
between its editable lessons and their free eligible rooms, weighted by the
lexicographic key of ``home_rooms.room_choice_costs``. Times, identities and
credits never change, so a valid candidate stays valid.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from itertools import combinations

from ortools.graph.python import min_cost_flow

from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    PlanningSnapshot,
    ScheduledLesson,
)
from app.scheduler.domain.capacity import available_rooms, rooms_for
from app.scheduler.domain.home_rooms import (
    ForeignClaims,
    RoomHabits,
    avoidable_room_changes,
    home_room_misses,
    is_justified_room_change,
    lexicographic_weights,
    room_choice_costs,
)
from app.scheduler.domain.projection import UnplacedModule
from app.scheduler.domain.recovery import RecoveryPolicy
from app.scheduler.domain.travel import rooms_in_current_building

PositionKey = tuple[int, datetime, datetime]


@dataclass(frozen=True)
class _PassContext:
    snapshot: PlanningSnapshot
    assignments: Mapping[int, Assignment]
    homes: Mapping[int, int]
    published: Mapping[PositionKey, ScheduledLesson]
    policy: RecoveryPolicy | None
    prior_changes: frozenset[int]

    def published_change(
        self, lesson: ScheduledLesson, assignment: Assignment, room_id: int
    ) -> int:
        """Cost of leaving the published room, the last priority; a justified change costs nothing (T09)."""
        key = (lesson.assignment_id, lesson.period.start_utc, lesson.period.end_utc)
        source = self.published.get(key)
        if self.policy is None or source is None or room_id == source.room_id:
            return 0
        if is_justified_room_change(self.snapshot, assignment.class_ids, source.room_id, room_id):
            return 0
        return self.policy.change_cost(
            self.policy.room_change_cost,
            self.snapshot,
            source,
            source.lesson_id in self.prior_changes,
        )


def assign_rooms_by_period(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    *,
    baseline: CandidateSchedule | None = None,
    policy: RecoveryPolicy | None = None,
    prior_changes: frozenset[int] = frozenset(),
) -> CandidateSchedule:
    """Return the candidate with rooms chosen by the home-room policy.

    ``baseline`` and ``policy`` are given only in recovery: they price leaving the
    published room, and a justified change costs nothing. Without a baseline the pass
    returns the input when its result is lexicographically worse on (home-room misses,
    avoidable changes), unless the input shares a room in one period: such an input is
    repaired, not compared. With a baseline the guard does not apply: in recovery the
    published room is the last cost, so it only breaks ties after avoidable changes (T09,
    owner decision 2026-10-18).
    """
    if (baseline is None) != (policy is None):
        raise ValueError("Published rooms need a baseline and a recovery policy together.")
    context = _PassContext(
        snapshot=snapshot,
        assignments={row.assignment_id: row for row in snapshot.assignments},
        homes={row.class_id: row.room_id for row in snapshot.home_rooms},
        published=_published_by_position(baseline),
        policy=policy,
        prior_changes=prior_changes,
    )
    protected_ids = {row.lesson_id for row in snapshot.protected_lessons}
    partly_overlapping = _partly_overlapping_dates(candidate.lessons, protected_ids)
    rooms = {row.lesson_id: row.room_id for row in candidate.lessons}
    unplaced = list(candidate.unplaced)
    unplaced_by_key = {(row.assignment_id, row.module_id): row for row in unplaced}
    released: set[int] = set()
    habits = RoomHabits()
    for (school_date, _start, _end), lessons in _periods(candidate.lessons):
        editable = []
        for row in lessons:
            if row.lesson_id in protected_ids:
                continue
            assignment = context.assignments[row.assignment_id]
            if not rooms_for(snapshot, assignment, row.period):
                _release_lesson(row, assignment, unplaced, unplaced_by_key)
                released.add(row.lesson_id)
                continue
            editable.append(row)
        if editable and school_date not in partly_overlapping:
            chosen = _choose_rooms(context, habits, editable)
            if chosen is None:
                # The period cannot give each lesson its own room, so the input is invalid
                # and the validator rejects it downstream.
                return candidate
            rooms.update(chosen)
        for row in lessons:
            if row.lesson_id in released:
                continue
            habits.record(context.assignments[row.assignment_id], school_date, rooms[row.lesson_id])
    result = CandidateSchedule(
        tuple(
            replace(row, room_id=rooms[row.lesson_id])
            for row in candidate.lessons
            if row.lesson_id not in released
        ),
        unplaced=tuple(unplaced),
    )
    guarded = (
        baseline is None
        and not _shares_a_room(candidate)
        and _editable_rooms_allowed(snapshot, candidate, protected_ids)
    )
    # ponytail: the guard returns the whole input when one period worsens, so the other
    # periods' gains are lost too; upgrade = guard each period's matching on its own.
    if guarded and _worse_room_plan(snapshot, result, candidate):
        return candidate
    return result


def _release_lesson(
    lesson: ScheduledLesson,
    assignment: Assignment,
    unplaced: list[UnplacedModule],
    unplaced_by_key: dict[tuple[int, int], UnplacedModule],
) -> None:
    """Move the credit of a lesson no room allows to the unplaced demand."""
    credits: dict[int, int] = defaultdict(int)
    for slice_ in lesson.slices:
        credits[slice_.module_id] += slice_.credit_minutes
    remaining = lesson.credit_minutes - sum(credits.values())
    if remaining > 0:
        first = min(assignment.modules, key=lambda row: (row.sequence, row.module_id))
        credits[first.module_id] += remaining
    for module_id, minutes in sorted(credits.items()):
        key = (lesson.assignment_id, module_id)
        current = unplaced_by_key.get(key)
        if current is None:
            added = UnplacedModule(lesson.assignment_id, module_id, minutes)
            unplaced.append(added)
            unplaced_by_key[key] = added
        else:
            updated = replace(current, minutes=current.minutes + minutes)
            unplaced[unplaced.index(current)] = updated
            unplaced_by_key[key] = updated


def _editable_rooms_allowed(
    snapshot: PlanningSnapshot, candidate: CandidateSchedule, protected_ids: set[int]
) -> bool:
    """A candidate in a room no rule allows is repaired, not compared."""
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    for row in candidate.lessons:
        if row.lesson_id in protected_ids:
            continue
        assignment = assignments.get(row.assignment_id)
        if assignment is not None and row.room_id not in rooms_for(
            snapshot, assignment, row.period
        ):
            return False
    return True


def _shares_a_room(candidate: CandidateSchedule) -> bool:
    """True when two lessons of one period hold the same room; the pass repairs that clash."""
    seen: set[tuple[date, datetime, datetime, int]] = set()
    for row in candidate.lessons:
        key = (row.period.school_date, row.period.start_utc, row.period.end_utc, row.room_id)
        if key in seen:
            return True
        seen.add(key)
    return False


def _worse_room_plan(
    snapshot: PlanningSnapshot, result: CandidateSchedule, reference: CandidateSchedule
) -> bool:
    """True when ``result`` has more home-room misses, or as many and more avoidable changes."""
    result_key = (home_room_misses(snapshot, result), avoidable_room_changes(snapshot, result))
    reference_key = (
        home_room_misses(snapshot, reference),
        avoidable_room_changes(snapshot, reference),
    )
    return result_key > reference_key


def _published_by_position(
    baseline: CandidateSchedule | None,
) -> dict[PositionKey, ScheduledLesson]:
    if baseline is None:
        return {}
    return {
        (row.assignment_id, row.period.start_utc, row.period.end_utc): row
        for row in baseline.lessons
    }


def _periods(
    lessons: Iterable[ScheduledLesson],
) -> list[tuple[tuple[date, datetime, datetime], list[ScheduledLesson]]]:
    grouped: dict[tuple[date, datetime, datetime], list[ScheduledLesson]] = defaultdict(list)
    for row in lessons:
        key = (row.period.school_date, row.period.start_utc, row.period.end_utc)
        grouped[key].append(row)
    return sorted(grouped.items())


def _partly_overlapping_dates(
    lessons: Sequence[ScheduledLesson], protected_ids: set[int]
) -> frozenset[date]:
    """Dates where two distinct periods overlap and one of them holds an editable lesson (T13).

    Compares the distinct periods of each day, not every pair of lessons.
    """
    periods_by_day: dict[date, dict[tuple[datetime, datetime], tuple[Period, bool]]] = defaultdict(
        dict
    )
    for row in lessons:
        day_periods = periods_by_day[row.period.school_date]
        key = (row.period.start_utc, row.period.end_utc)
        _period, editable = day_periods.get(key, (row.period, False))
        day_periods[key] = (row.period, editable or row.lesson_id not in protected_ids)
    # ponytail: a date with a partial overlap keeps its construction rooms; upgrade = interval
    # matching that reassigns rooms across the overlapping periods.
    return frozenset(
        day
        for day, day_periods in periods_by_day.items()
        if any(
            left.overlaps(right) and (left_editable or right_editable)
            for (left, left_editable), (right, right_editable) in combinations(
                day_periods.values(), 2
            )
        )
    )


def _choose_rooms(
    context: _PassContext,
    habits: RoomHabits,
    editable: Sequence[ScheduledLesson],
) -> dict[int, int] | None:
    """Best rooms for the editable lessons of one period; None when they cannot all get one."""
    domains = {}
    date_rooms = {}
    for row in editable:
        assignment = context.assignments[row.assignment_id]
        allowed = rooms_for(context.snapshot, assignment, row.period)
        date_rooms[row.lesson_id] = allowed
        domains[row.lesson_id] = sorted(
            rooms_in_current_building(
                context.snapshot,
                assignment,
                row.period,
                sorted(
                    {
                        *available_rooms(context.snapshot, assignment, row.period),
                        *(room for room in (row.room_id,) if room in allowed),
                    }
                ),
                row.room_id,
            )
        )
    if any(not rows for rows in domains.values()):
        return None
    claims = ForeignClaims.of(
        context.homes,
        [context.assignments[row.assignment_id] for row in editable],
        [date_rooms[row.lesson_id] for row in editable],
    )
    rules = context.snapshot.school_rules
    raw: dict[tuple[int, int], tuple[int, ...]] = {}
    keeps_room: dict[int, int] = {}
    current_rooms: dict[int, int] = {}
    for row in editable:
        assignment = context.assignments[row.assignment_id]
        choice = (
            rules.rooms_on(assignment.assignment_id, row.period.school_date)
            if rules is not None
            else None
        )
        # I09: a flexible lesson of classes without a home room keeps its current room on a
        # tie. This level sits just above the room_id tie-break.
        # ponytail: other lessons still take the lowest room id on a tie; upgrade = extend
        # this level to every class after the owner reviews the R19 and R20 expectations.
        keeps_room[row.lesson_id] = int(
            not assignment.needs_special_room
            and not any(class_id in context.homes for class_id in assignment.class_ids)
        )
        current_rooms[row.lesson_id] = row.room_id
        for room in domains[row.lesson_id]:
            raw[(row.lesson_id, room)] = room_choice_costs(
                context.homes,
                habits,
                assignment,
                row.period.school_date,
                room,
                foreign_claims=claims.for_lesson(assignment, room),
                published_change=context.published_change(row, assignment, room),
                eligible_room_ids=date_rooms[row.lesson_id],
                room_choice=choice,
            )
    if not raw:
        return None
    # A room preference prepends its choice rank; align the lessons of the period without one.
    width = max(len(values) for values in raw.values())
    components: dict[tuple[int, int], tuple[int, ...]] = {
        (lesson_id, room): (
            *((0,) * (width - len(values)) + values),
            int(keeps_room[lesson_id] and room != current_rooms[lesson_id]),
            room,
        )
        for (lesson_id, room), values in raw.items()
    }
    level_count = len(next(iter(components.values())))
    maxima = [max(values[level] for values in components.values()) for level in range(level_count)]
    weights = lexicographic_weights(maxima, len(editable))
    costs = {
        key: sum(weight * value for weight, value in zip(weights, values, strict=True))
        for key, values in components.items()
    }
    return _match(domains, costs)


def _match(
    domains: Mapping[int, Sequence[int]], costs: Mapping[tuple[int, int], int]
) -> dict[int, int] | None:
    """Give each lesson one room, each room to one lesson, at the lowest total cost.

    None when no such matching exists; the solver must still reach an optimal flow.
    """
    flow = min_cost_flow.SimpleMinCostFlow()
    nodes: dict[tuple[str, int], int] = {}

    def node(kind: str, identity: int) -> int:
        return nodes.setdefault((kind, identity), len(nodes))

    source = node("source", 0)
    sink = node("sink", 0)
    arcs: dict[tuple[int, int], int] = {}
    for lesson_id, rooms in domains.items():
        flow.add_arc_with_capacity_and_unit_cost(source, node("lesson", lesson_id), 1, 0)
        for room in rooms:
            arcs[(lesson_id, room)] = flow.add_arc_with_capacity_and_unit_cost(
                node("lesson", lesson_id), node("room", room), 1, costs[(lesson_id, room)]
            )
    for room in sorted({room for rooms in domains.values() for room in rooms}):
        flow.add_arc_with_capacity_and_unit_cost(node("room", room), sink, 1, 0)
    supply = len(domains)
    flow.set_node_supply(source, supply)
    flow.set_node_supply(sink, -supply)
    status = flow.solve_max_flow_with_min_cost()
    if status != flow.OPTIMAL:
        raise RuntimeError(f"Period room matching failed: {status}.")
    chosen = {lesson_id: room for (lesson_id, room), arc in arcs.items() if flow.flow(arc)}
    if len(chosen) != supply:
        return None
    return chosen
