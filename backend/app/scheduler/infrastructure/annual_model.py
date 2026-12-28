"""Annual quota relaxation for CompleteGeneration (tech spec 8.3).

The model distributes each assignment residual over school weeks and concrete
period durations. It is a relaxation of the detailed placement: it proves
aggregate deficits and supplies candidate distributions. Exact credit,
partial-credit waste and the final week of each assignment are modelled.

A distribution is a complete description of one subproblem: the positive period
counts, the final ``(week, duration)`` group that carries the partial lesson and
the waste minutes. Absent groups mean zero periods. The detailed placement must
materialize exactly that description.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from itertools import pairwise
from time import monotonic
from types import MappingProxyType
from typing import Any

from ortools.sat.python import cp_model

from app.scheduler.domain.block_shape import most_lessons
from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import PlanningSnapshot
from app.scheduler.domain.candidate_validation import (
    block_day,
    concentration_pairs,
    local_interval,
)
from app.scheduler.domain.capacity import eligible_periods, residual_minutes, rooms_for
from app.scheduler.domain.class_order import ClassTurns
from app.scheduler.domain.pins import open_pins
from app.scheduler.domain.projection import residual_module_ranges
from app.scheduler.domain.role_capacity import iso_week_of, union_minutes
from app.scheduler.domain.subject_gate import given_on
from app.scheduler.domain.teacher_limits import TeacherWeeks
from app.scheduler.infrastructure import diagnostics
from app.scheduler.infrastructure.class_hour_model import (
    add_week_caps,
    add_week_part_caps,
    add_window_day_caps,
    max_week_minutes,
)
from app.scheduler.infrastructure.solver_cancellation import solve_with_cancellation

STATUS_FEASIBLE = "FEASIBLE"
STATUS_INFEASIBLE = "INFEASIBLE"
STATUS_INCONCLUSIVE = "INCONCLUSIVE"
STATUS_CANCELLED = "CANCELLED"
PROVEN_SCOPE = "ANNUAL_QUOTA_RELAXATION"

QuotaKey = tuple[int, int, int]
FinalGroup = tuple[int, int]


def week_index(origin: date, period: Period) -> int:
    if type(origin) is not date:
        raise ValueError("The scheduling origin must be a date.")
    return (period.school_date - origin).days // 7


@dataclass(frozen=True)
class QuotaDistribution:
    """Physical period counts and the final partial group per assignment."""

    counts: Mapping[QuotaKey, int]
    final_groups: Mapping[int, FinalGroup]
    # Planned minutes per (class, ISO week, window), only with a class week cap.
    class_iso_minutes: Mapping[tuple[int, tuple[int, int], int], int] = field(
        default_factory=dict, compare=False
    )

    def __post_init__(self) -> None:
        frozen = {}
        for key, value in self.counts.items():
            if (
                type(key) is not tuple
                or len(key) != 3
                or any(type(part) is not int for part in key)
            ):
                raise ValueError("Quota keys are assignment, week and duration integers.")
            if type(value) is not int or value <= 0:
                raise ValueError("Quota counts must be positive integers.")
            frozen[key] = value
        finals: dict[int, FinalGroup] = {}
        for assignment_id, group in self.final_groups.items():
            if (
                type(assignment_id) is not int
                or type(group) is not tuple
                or len(group) != 2
                or any(type(part) is not int for part in group)
            ):
                raise ValueError("Final groups are assignment to (week, duration) values.")
            if frozen.get((assignment_id, group[0], group[1]), 0) <= 0:
                raise ValueError("A final group needs a positive quota.")
            finals[assignment_id] = group
        object.__setattr__(self, "counts", MappingProxyType(frozen))
        object.__setattr__(self, "final_groups", MappingProxyType(finals))
        object.__setattr__(
            self, "class_iso_minutes", MappingProxyType(dict(self.class_iso_minutes))
        )

    def key(self) -> tuple[tuple[Any, ...], ...]:
        rows = [
            (assignment_id, week, duration, count, None)
            for (assignment_id, week, duration), count in sorted(self.counts.items())
        ]
        for assignment_id, (week, duration) in sorted(self.final_groups.items()):
            rows.append((assignment_id, week, duration, None, "final"))
        return tuple(rows)

    def total_physical_minutes(self) -> int:
        return sum(duration * count for (_, _, duration), count in self.counts.items())


@dataclass(frozen=True)
class AnnualPlan:
    status: str
    distribution: QuotaDistribution | None
    latest_week: int | None
    latest_week_bound: int | None
    waste_minutes: int
    latest_week_proven: bool
    wall_time_seconds: float
    statistics: Mapping[str, int]
    proven_scope: str = PROVEN_SCOPE


def _availability_minutes(
    snapshot: PlanningSnapshot,
    demands,
) -> tuple[
    dict[tuple[str, int, int], int],
    dict[tuple[int, int], int],
]:
    """Union of eligible period minutes per class/teacher, room and week.

    Reuses the periods already computed for the demand groups instead of
    recomputing the joint eligibility intersection a second time. Every eligible
    room of every period contributes (W17), so a shared room set has a physical
    capacity bound instead of being treated as unlimited.
    """
    available: dict[tuple[str, int, int], set[tuple]] = defaultdict(set)
    room_available: dict[tuple[int, int], set[tuple]] = defaultdict(set)
    for assignment, _remaining, groups in demands:
        for (week, _duration), rows in groups.items():
            for period in rows:
                row = (period.start_utc, period.end_utc, period.duration_minutes)
                for class_id in assignment.class_ids:
                    available[("class", class_id, week)].add(row)
                available[("teacher", assignment.teacher_id, week)].add(row)
                for room_id in rooms_for(snapshot, assignment, period):
                    room_available[(room_id, week)].add(row)
    return (
        {key: sum(row[2] for row in rows) for key, rows in sorted(available.items())},
        {key: sum(row[2] for row in rows) for key, rows in sorted(room_available.items())},
    )


def _counts(q: Mapping[QuotaKey, Any], solver: cp_model.CpSolver) -> dict[QuotaKey, int]:
    return {
        key: solver.Value(variable) for key, variable in q.items() if solver.Value(variable) > 0
    }


def _shares(terms: Mapping, solver: cp_model.CpSolver) -> dict:
    return {
        key: sum(duration * solver.Value(variable) for duration, variable in rows)
        for key, rows in terms.items()
    }


@dataclass
class _HintCapacity:
    available: Mapping[tuple[str, int, int], int]
    room_minutes: Mapping[tuple[int, int], int]
    used: dict[tuple[str, int, int], int]
    used_room: dict[tuple[int, int], int]

    def headroom(self, assignment, week: int, duration: int, rooms: frozenset[int]) -> bool:
        for class_id in assignment.class_ids:
            if self.used[("class", class_id, week)] + duration > self.available.get(
                ("class", class_id, week), 0
            ):
                return False
        if self.used[("teacher", assignment.teacher_id, week)] + duration > self.available.get(
            ("teacher", assignment.teacher_id, week), 0
        ):
            return False
        if len(rooms) == 1:
            room_id = next(iter(rooms))
            if self.used_room[(room_id, week)] + duration > self.room_minutes.get(
                (room_id, week), 0
            ):
                return False
        return True

    def reserve(
        self, assignment, week: int, duration: int, times: int, rooms: frozenset[int]
    ) -> None:
        minutes = duration * times
        for class_id in assignment.class_ids:
            self.used[("class", class_id, week)] += minutes
        self.used[("teacher", assignment.teacher_id, week)] += minutes
        if len(rooms) == 1:
            room_id = next(iter(rooms))
            self.used_room[(room_id, week)] += minutes


def _group_rooms(
    snapshot: PlanningSnapshot | None, assignment, rows: Iterable[Period]
) -> frozenset[int]:
    """Rooms that bound the group, none when a shared room of a place serves it."""
    if snapshot is None:
        return assignment.eligible_room_ids
    rooms = frozenset().union(*(rooms_for(snapshot, assignment, period) for period in rows))
    return frozenset() if rooms & snapshot.shared_room_ids else rooms


def _partial_assignment_hint(
    snapshot, assignment, need, groups, chosen, final_group, capacity, waste
):
    if need > 0:
        for (week, duration), rows in sorted(groups.items()):
            if final_group is not None and week < final_group[0]:
                continue
            if chosen.get((week, duration), 0) >= len(rows):
                continue
            rooms = _group_rooms(snapshot, assignment, rows)
            if not capacity.headroom(assignment, week, duration, rooms):
                continue
            chosen[(week, duration)] = chosen.get((week, duration), 0) + 1
            capacity.reserve(assignment, week, duration, 1, rooms)
            waste[(assignment.assignment_id, week, duration)] = duration - need
            need = 0
            final_group = (week, duration)
            break
    return need, final_group


def _assignment_hint(snapshot, assignment, remaining, groups, capacity):
    waste: dict[QuotaKey, int] = {}
    need = remaining
    chosen: dict[tuple[int, int], int] = {}
    final_group: tuple[int, int] | None = None
    for (week, duration), rows in sorted(groups.items()):
        slot_count = len(rows)
        rooms = _group_rooms(snapshot, assignment, rows)
        while chosen.get((week, duration), 0) < slot_count and need >= duration:
            if not capacity.headroom(assignment, week, duration, rooms):
                break
            chosen[(week, duration)] = chosen.get((week, duration), 0) + 1
            capacity.reserve(assignment, week, duration, 1, rooms)
            need -= duration
            final_group = (week, duration)
    need, final_group = _partial_assignment_hint(
        snapshot, assignment, need, groups, chosen, final_group, capacity, waste
    )
    return need, chosen, final_group, waste


def _greedy_hint(
    snapshot: PlanningSnapshot,
    demands: list,
    available: Mapping[tuple[str, int, int], int],
    room_minutes: Mapping[tuple[int, int], int],
) -> tuple[dict[QuotaKey, int], dict[QuotaKey, int], dict[QuotaKey, int], dict[int, int]] | None:
    """Earliest-week feasible starting point so the relaxation does not stall."""
    capacity = _HintCapacity(available, room_minutes, defaultdict(int), defaultdict(int))

    q: dict[QuotaKey, int] = {}
    final: dict[QuotaKey, int] = {}
    waste: dict[QuotaKey, int] = {}
    last_weeks: dict[int, int] = {}
    for assignment, remaining, groups in demands:
        need, chosen, final_group, assignment_waste = _assignment_hint(
            snapshot, assignment, remaining, groups, capacity
        )
        waste.update(assignment_waste)
        if need > 0 or final_group is None:
            return None
        for (week, duration), count in chosen.items():
            q[(assignment.assignment_id, week, duration)] = count
        final[(assignment.assignment_id, final_group[0], final_group[1])] = 1
        last_weeks[assignment.assignment_id] = final_group[0]
    return q, final, waste, last_weeks


def _impose_room_set_capacity(
    model: cp_model.CpModel,
    room_set_terms: Mapping[tuple[frozenset[int], int], list[Any]],
    room_minutes: Mapping[tuple[int, int], int],
) -> int:
    """Necessary capacity bound per eligible room set and week.

    For every distinct eligible room set ``E`` (and the global set), the minutes
    any subset of ``E`` may consume in a week cannot exceed the physical minutes
    of the rooms in ``E``. This is Hall's necessary condition for matching
    assignments to rooms; an over-counted capacity only weakens the bound, so a
    viable distribution is never cut.
    """
    if not room_set_terms:
        return 0
    room_sets = {rooms for rooms, _week in room_set_terms}
    weeks = {week for _rooms, week in room_set_terms}
    global_rooms = frozenset().union(*room_sets)
    targets = set(room_sets)
    targets.add(global_rooms)
    imposed = 0
    for target in sorted(targets, key=lambda rooms: (len(rooms), sorted(rooms))):
        for week in sorted(weeks):
            terms = [
                term
                for (rooms, term_week), group in room_set_terms.items()
                if term_week == week and rooms <= target
                for term in group
            ]
            if not terms:
                continue
            capacity = sum(room_minutes.get((room_id, week), 0) for room_id in target)
            model.Add(sum(terms) <= capacity)
            imposed += 1
    return imposed


def _quota_demands(snapshot, periods, deadline, start):
    demands = []
    for assignment in snapshot.assignments:
        if monotonic() >= deadline:
            return AnnualPlan(
                STATUS_INCONCLUSIVE,
                None,
                None,
                None,
                0,
                False,
                monotonic() - start,
                {"variables": 0},
            )
        if snapshot.teacher_is_inactive(assignment.teacher_id):
            continue
        remaining = residual_minutes(snapshot, assignment.assignment_id)
        if remaining <= 0:
            continue
        eligible = eligible_periods(snapshot, assignment, periods)
        if not eligible:
            return AnnualPlan(
                STATUS_INFEASIBLE,
                None,
                None,
                None,
                0,
                True,
                monotonic() - start,
                {"variables": 0},
            )
        groups: dict[tuple[int, int], list[Period]] = defaultdict(list)
        for period in eligible:
            groups[(week_index(snapshot.origin, period), period.duration_minutes)].append(period)
        demands.append((assignment, remaining, dict(groups)))

    return demands


def _add_block_week_caps(model, snapshot, assignment, groups, q) -> None:
    """The lessons a week can hold under the hard block limits."""
    rules = snapshot.school_rules.block_rules if snapshot.school_rules else None
    if rules is None:
        return
    weeks: dict[int, dict[date, list[Period]]] = defaultdict(lambda: defaultdict(list))
    for (week, _duration), rows in groups.items():
        for period in rows:
            weeks[week][period.school_date].append(period)
    for week, days in weeks.items():
        cap, lessons = 0, 0
        for day, rows in days.items():
            most = len(rows)
            context = block_day(snapshot, assignment, day)
            if context is not None:
                limits, slots, shapes = context
                intervals = tuple(sorted({local_interval(row) for row in rows}))
                most = min(most, most_lessons(intervals, limits, slots, shapes))
            cap += most
            lessons += len(rows)
        if cap < lessons:
            model.Add(
                sum(q[(assignment.assignment_id, at, size)] for at, size in groups if at == week)
                <= cap
            )


def _add_quota_variables(model, demands, deadline, start, snapshot: PlanningSnapshot | None = None):
    q: dict[QuotaKey, Any] = {}
    final: dict[QuotaKey, Any] = {}
    waste: dict[QuotaKey, Any] = {}
    last_week_by_assignment: dict[int, Any] = {}
    load_terms: dict[tuple[str, int, int], list[Any]] = defaultdict(list)
    room_set_terms: dict[tuple[frozenset[int], int], list[Any]] = defaultdict(list)
    role_load_terms: dict[tuple[int, tuple[int, int]], list[tuple[int, Any]]] = defaultdict(list)
    has_role_cap = snapshot is not None and any(
        not role.protected for role in snapshot.teacher_roles
    )
    class_week_cap = snapshot is not None and max_week_minutes(snapshot) is not None
    teacher_weeks = None if snapshot is None else TeacherWeeks.of(snapshot.school_rules)
    ordered = None if snapshot is None else ClassTurns.of(snapshot.school_rules)
    order_terms: list[_OrderTerm] = []
    limit_terms: dict[tuple[int, tuple[int, int]], list[_LimitTerm]] = defaultdict(list)
    class_iso_terms: dict[tuple[int, tuple[int, int]], list[tuple[int, Any]]] = defaultdict(list)
    class_window_terms: dict[tuple[int, tuple[int, int], int], list[tuple[int, Any]]] = defaultdict(
        list
    )
    class_window_dates: dict[tuple[int, int], set[date]] = defaultdict(set)
    class_window_periods: dict[tuple[int, tuple[int, int], int], set[Period]] = defaultdict(set)
    max_week = max((week for _, _, groups in demands for week, _ in groups), default=0)
    for assignment, remaining, groups in demands:
        if monotonic() >= deadline:
            return AnnualPlan(
                STATUS_INCONCLUSIVE,
                None,
                None,
                None,
                0,
                False,
                monotonic() - start,
                {"variables": len(model.Proto().variables)},
            )
        for (week, duration), rows in sorted(groups.items()):
            key = (assignment.assignment_id, week, duration)
            capacity = len(rows)
            q[key] = model.NewIntVar(0, capacity, f"q_{key}")
            final[key] = model.NewBoolVar(f"f_{key}")
            waste[key] = model.NewIntVar(0, duration - 1, f"u_{key}")
            model.Add(q[key] >= final[key])
            model.Add(waste[key] <= (duration - 1) * final[key])
            load_terms[("teacher", assignment.teacher_id, week)].append(duration * q[key])
            if has_role_cap or class_week_cap or teacher_weeks is not None or ordered:
                iso_rows: dict[tuple[int, int], list[Period]] = defaultdict(list)
                for period in rows:
                    iso_rows[iso_week_of(period.school_date)].append(period)
                if len(iso_rows) == 1:
                    iso_vars = [(next(iter(iso_rows)), q[key])]
                else:
                    iso_vars = []
                    for (iso_year, iso_week), iso_periods in sorted(iso_rows.items()):
                        split_var = model.NewIntVar(
                            0,
                            len(iso_periods),
                            f"qiso_{assignment.assignment_id}_{week}_{duration}_"
                            f"{iso_year}_{iso_week}",
                        )
                        iso_vars.append(((iso_year, iso_week), split_var))
                    model.Add(q[key] == sum(variable for _, variable in iso_vars))
                for iso, variable in iso_vars:
                    if ordered is not None:
                        order_terms.append((assignment, week, iso, variable, iso_rows[iso]))
                    role_load_terms[(assignment.teacher_id, iso)].append((duration, variable))
                    limit_terms[(assignment.teacher_id, iso)].append(
                        (assignment.class_ids, duration, variable, iso_rows[iso])
                    )
                    for class_id in assignment.class_ids:
                        class_iso_terms[(class_id, iso)].append((duration, variable))
                        class_window_terms[(class_id, iso, week)].append((duration, variable))
                        class_window_periods[(class_id, iso, week)].update(iso_rows[iso])
            for class_id in assignment.class_ids:
                load_terms[("class", class_id, week)].append(duration * q[key])
                class_window_dates[(class_id, week)].update(row.school_date for row in rows)
            if group_rooms := _group_rooms(snapshot, assignment, rows):
                room_set_terms[(group_rooms, week)].append(duration * q[key])
        if snapshot is not None:
            _add_block_week_caps(model, snapshot, assignment, groups, q)
        keys = sorted((assignment.assignment_id, week, duration) for week, duration in groups)
        model.Add(sum(final[key] for key in keys) == 1)
        model.Add(sum(key[2] * q[key] - waste[key] for key in keys) == remaining)
        last_week = model.NewIntVar(0, max_week, f"last_week_{assignment.assignment_id}")
        model.Add(last_week == sum(key[1] * final[key] for key in keys))
        last_week_by_assignment[assignment.assignment_id] = last_week
        for (week, duration), rows in sorted(groups.items()):
            after = model.NewBoolVar(f"after_{assignment.assignment_id}_{week}_{duration}")
            model.Add(week >= last_week + 1).OnlyEnforceIf(after)
            model.Add(week <= last_week).OnlyEnforceIf(after.Not())
            capacity = len(rows)
            key = (assignment.assignment_id, week, duration)
            model.Add(q[key] + capacity * after <= capacity)

    _add_module_holds(model, snapshot, demands, q, waste)
    _add_simultaneous_limits(model, snapshot, demands, q)
    _add_teacher_minimum_load(model, snapshot, load_terms)
    _add_role_capacity(model, snapshot, role_load_terms)
    if teacher_weeks is not None:
        _add_teacher_maxima(model, snapshot, teacher_weeks, limit_terms)
    if snapshot is not None:
        add_week_caps(model, snapshot, class_iso_terms, {})
        add_window_day_caps(model, snapshot, load_terms, class_window_dates)
        if class_week_cap:
            add_week_part_caps(model, snapshot, class_window_terms, class_window_periods)

    return (
        q,
        final,
        waste,
        last_week_by_assignment,
        load_terms,
        room_set_terms,
        max_week,
        class_window_terms if class_week_cap else {},
        *_pin_quota_terms(model, snapshot, q),
        _class_order_cost(model, snapshot, order_terms, max_week) if ordered else [],
    )


# Alternative quotas of one week and duration, and the pinned lessons asked of them.
_PinnedQuota = tuple[tuple[QuotaKey, ...], int]


def _pin_quota_terms(model, snapshot: PlanningSnapshot | None, q) -> tuple[list, list]:
    """The pinned lessons each week quota lacks, and the quotas that are asked."""
    asked: dict[tuple[QuotaKey, ...], int] = defaultdict(int)
    for pin in open_pins(snapshot) if snapshot is not None else ():
        week = week_index(snapshot.origin, pin.periods[0])
        duration = pin.periods[0].duration_minutes
        keys = tuple(
            (assignment_id, week, duration)
            for assignment_id in pin.assignment_ids
            if (assignment_id, week, duration) in q
        )
        if keys:
            asked[keys] += pin.lessons
    short: list[Any] = []
    for keys, lessons in asked.items():
        missing = model.NewIntVar(0, lessons, f"pin_short_{len(short)}")
        model.Add(missing >= lessons - sum(q[key] for key in keys))
        short.append(missing)
    return short, list(asked.items())


def _latest_week_terms(model, q, last_weeks: Mapping[int, Any], pinned: list[_PinnedQuota]) -> list:
    """What ``latest`` is the maximum of: the lessons nobody asked for at that time.

    An assignment without pins gives its last week. One with pins gives each week
    that holds more lessons than its pins ask.
    """
    owners = {key[0] for keys, _ in pinned for key in keys}
    terms = [week for assignment_id, week in last_weeks.items() if assignment_id not in owners]
    # Pins that share a quota ask of it together.
    groups: list[tuple[set[QuotaKey], int]] = []
    for keys, lessons in pinned:
        merged = set(keys)
        for group in [row for row in groups if row[0] & merged]:
            groups.remove(group)
            merged |= group[0]
            lessons += group[1]
        groups.append((merged, lessons))
    asked = {key for keys, _ in groups for key in keys}
    groups += [({key}, 0) for key in q if key[0] in owners and key not in asked]
    for keys, lessons in groups:
        week = next(iter(keys))[1]
        if week:
            over = model.NewBoolVar(f"over_pin_{len(model.Proto().variables)}")
            model.Add(sum(q[key] for key in sorted(keys)) <= lessons).OnlyEnforceIf(over.Not())
            terms.append(week * over)
    return terms


# ponytail: deterministic-time budget for the ORDER stage, which only improves a plan
# that is already feasible; raise it if a large school keeps visibly unshared weeks.
ANNUAL_ORDER_DETERMINISTIC_TIME = 5.0

# One weekly quota: assignment, plan week, ISO week, its variable and its periods.
_OrderTerm = tuple[Any, int, tuple[int, int], Any, list[Period]]


def _on_rule_days(model, variable, periods: list[Period], days: frozenset[date]):
    """The lessons of one quota that fall on a rule's days; ``None`` when none can."""
    inside = sum(period.school_date in days for period in periods)
    if inside == len(periods):
        return variable
    if not inside:
        return None
    part = model.NewIntVar(0, inside, f"order_part_{len(model.Proto().variables)}")
    model.Add(part <= variable)
    model.Add(variable - part <= len(periods) - inside)
    return part


def _class_order_cost(
    model, snapshot: PlanningSnapshot, terms: list[_OrderTerm], max_week: int
) -> list:
    """The order cost of W20 on the quotas: nothing here limits a quota.

    A balance costs its minutes above the allowed difference in each ISO week,
    the same figure as ``domain.class_order.ClassTurns.excess``. A priority is a
    reward for the lessons of its classes on the rule's days, so they come early
    without leaving the rule's period. Both weigh an earlier plan week more: the
    total difference of unequal classes is fixed, so only its weeks can move. As
    in ``ClassTurns.rank``, one minute of balance beats every priority.
    """
    cost: list[Any] = []
    balance: list[tuple[int, Any]] = []
    most_priority = 0
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    for order in snapshot.school_rules.class_orders:
        days = frozenset(order.days)
        counted = []
        for assignment, week, iso, variable, periods in terms:
            if assignment.teacher_id != order.teacher_id:
                continue
            classes = [row for row in assignment.class_ids if row in order.class_ids]
            if not classes:
                continue
            part = _on_rule_days(model, variable, periods, days)
            if part is not None:
                duration = periods[0].duration_minutes
                counted.append((classes, week, iso, duration, part, duration * len(periods)))
        if order.max_difference_minutes is None:
            for _, week, _, duration, part, most in counted:
                cost.append(-(max_week + 1 - week) * duration * part)
                most_priority += (max_week + 1 - week) * most
            continue
        given: dict[tuple[tuple[int, int], int], int] = defaultdict(int)
        for lesson in snapshot.protected_lessons:
            assignment = assignments.get(lesson.assignment_id)
            day = lesson.period.school_date
            if assignment is None or day not in days:
                continue
            if (lesson.teacher_id or assignment.teacher_id) != order.teacher_id:
                continue
            for class_id in assignment.class_ids:
                if class_id in order.class_ids:
                    given[(iso_week_of(day), class_id)] += lesson.period.duration_minutes
        weeks = {row[2] for row in counted} | {iso for iso, _ in given}
        for iso in sorted(weeks):
            totals = []
            most = 0
            for class_id in order.class_ids:
                rows = [row for row in counted if row[2] == iso and class_id in row[0]]
                fixed = given.get((iso, class_id), 0)
                totals.append(fixed + sum(row[3] * row[4] for row in rows))
                most = max(most, fixed + sum(row[5] for row in rows))
            high = model.NewIntVar(0, most, f"order_high_{len(model.Proto().variables)}")
            low = model.NewIntVar(0, most, f"order_low_{len(model.Proto().variables)}")
            for total in totals:
                model.Add(high >= total)
                model.Add(low <= total)
            above = model.NewIntVar(0, most, f"order_above_{len(model.Proto().variables)}")
            model.Add(above >= high - low - order.max_difference_minutes)
            week = min((row[1] for row in counted if row[2] == iso), default=max_week)
            balance.append((max_week + 1 - week, above))
    return cost + [(most_priority + 1) * weight * above for weight, above in balance]


def _add_module_holds(model, snapshot, demands, q, waste) -> None:
    """Whole held weeks keep the hold's two branches on the weekly quotas."""
    if snapshot is None:
        return
    rules = snapshot.school_rules
    if rules is None or not rules.module_holds:
        return
    holds_by_assignment: dict[int, list] = defaultdict(list)
    for hold in rules.module_holds:
        holds_by_assignment[hold.assignment_id].append((hold, frozenset(hold.days)))
    for assignment, _remaining, groups in demands:
        holds = holds_by_assignment.get(assignment.assignment_id)
        if not holds:
            continue
        keys = sorted(key for key in q if key[0] == assignment.assignment_id)
        if not keys:
            continue
        ranges = {
            module_id: (start, end)
            for module_id, start, end in residual_module_ranges(
                assignment.modules, snapshot.executed_for(assignment.assignment_id)
            )
        }
        if not ranges:
            continue
        dates_by_week: dict[int, set[date]] = defaultdict(set)
        for (week, _duration), rows in groups.items():
            for period in rows:
                dates_by_week[week].add(period.school_date)
        protected_by_week: dict[int, int] = defaultdict(int)
        for lesson in snapshot.protected_lessons:
            if lesson.assignment_id == assignment.assignment_id:
                protected_by_week[week_index(snapshot.origin, lesson.period)] += (
                    lesson.credit_minutes
                )
        for hold, held_days in holds:
            module_range = ranges.get(hold.module_id)
            if module_range is None:
                continue
            low, high = module_range
            for week, dates in sorted(dates_by_week.items()):
                if not dates or not dates <= held_days:
                    continue
                week_keys = [key for key in keys if key[1] == week]
                if not week_keys:
                    continue
                before_terms = []
                through_terms = []
                for key in keys:
                    if key[1] > week:
                        break
                    term = key[2] * q[key]
                    if key in waste:
                        term = term - waste[key]
                    if key[1] < week:
                        before_terms.append(term)
                    through_terms.append(term)
                before_protected = sum(
                    minutes for at, minutes in protected_by_week.items() if at < week
                )
                through_protected = sum(
                    minutes for at, minutes in protected_by_week.items() if at <= week
                )
                finished = model.NewBoolVar(
                    f"hold_done_{assignment.assignment_id}_{hold.module_id}_{week}"
                )
                if before_terms:
                    model.Add(sum(before_terms) + through_protected >= high).OnlyEnforceIf(finished)
                elif through_protected >= high:
                    model.Add(finished == 1)
                else:
                    model.Add(finished == 0)
                clear = model.NewBoolVar(
                    f"hold_clear_{assignment.assignment_id}_{hold.module_id}_{week}"
                )
                if through_terms:
                    model.Add(sum(through_terms) + before_protected <= low).OnlyEnforceIf(clear)
                elif before_protected <= low:
                    model.Add(clear == 1)
                else:
                    model.Add(clear == 0)
                empty = model.NewBoolVar(
                    f"hold_empty_{assignment.assignment_id}_{hold.module_id}_{week}"
                )
                week_load = sum(q[key] for key in week_keys)
                model.Add(week_load == 0).OnlyEnforceIf(empty)
                model.Add(week_load >= 1).OnlyEnforceIf(empty.Not())
                model.AddBoolOr([finished, clear, empty])


def _add_simultaneous_limits(model, snapshot, demands, q) -> None:
    """A whole limit week holds at most N times the union of its eligible minutes."""
    if snapshot is None:
        return
    rules = snapshot.school_rules
    if rules is None or not rules.simultaneous_limits:
        return
    groups_by_assignment = {assignment.assignment_id: groups for assignment, _r, groups in demands}
    for limit in rules.simultaneous_limits:
        members = sorted(set(limit.assignment_ids))
        days = frozenset(limit.days)
        weeks = sorted(
            {week for member in members for week, _duration in groups_by_assignment.get(member, {})}
        )
        for week in weeks:
            rows = [
                period
                for member in members
                for (group_week, _duration), periods in groups_by_assignment.get(member, {}).items()
                if group_week == week
                for period in periods
            ]
            if not rows or any(period.school_date not in days for period in rows):
                continue
            terms = [
                duration * q[(member, week, duration)]
                for member in members
                for (group_week, duration) in groups_by_assignment.get(member, {})
                if group_week == week and (member, week, duration) in q
            ]
            if not terms:
                continue
            given = [
                period
                for day in {row.school_date for row in rows}
                for period in given_on(limit, day)
            ]
            model.Add(
                sum(terms)
                <= _lesson_minutes(_utc_minutes(rows), _utc_minutes(given), limit.maximum)
            )


def _utc_minutes(periods) -> list[tuple[int, int]]:
    return [
        (int(period.start_utc.timestamp()) // 60, int(period.end_utc.timestamp()) // 60)
        for period in periods
    ]


def _lesson_minutes(rows, given, maximum: int) -> int:
    """The most lesson minutes ``maximum`` at a time fit in ``rows``, beside ``given``."""
    edges = sorted({edge for interval in (*rows, *given) for edge in interval})
    return sum(
        (end - start) * max(0, maximum - sum(left <= start < right for left, right in given))
        for start, end in pairwise(edges)
        if any(left <= start < right for left, right in rows)
    )


def _add_teacher_minimum_load(model, snapshot, load_terms) -> None:
    """T05: a teacher's editable weekly load is 0 or at least the minimum.

    Only weeks without a protected lesson of that teacher are constrained: a
    protected presence is a fact, so its week may carry any editable remainder.
    """
    if snapshot is None:
        return
    minimums = {
        row.teacher_id: row.minimum_minutes
        for row in snapshot.teacher_presence
        if row.minimum_minutes is not None
    }
    if not minimums:
        return
    protected_weeks = _protected_teacher_weeks(snapshot)
    for (kind, resource_id, week), terms in sorted(load_terms.items()):
        if kind != "teacher" or resource_id not in minimums:
            continue
        if (resource_id, week) in protected_weeks:
            continue
        has_load = model.NewBoolVar(f"tmin_{resource_id}_{week}")
        model.Add(sum(terms) >= minimums[resource_id]).OnlyEnforceIf(has_load)
        model.Add(sum(terms) == 0).OnlyEnforceIf(has_load.Not())


_LimitTerm = tuple[tuple[int, ...], int, Any, list[Period]]


def _add_teacher_maxima(model, snapshot, weeks: TeacherWeeks, limit_terms) -> None:
    """Teacher week maxima on the quotas, as an upper bound the placement can meet.

    A day limit caps the minutes at the fullest ``max_days`` days; periods outside
    the rule's days stay free. ponytail: the exact days are the placement's job.
    """
    weeks.add_lessons(
        snapshot.protected_lessons, {row.assignment_id: row for row in snapshot.assignments}
    )
    for index, limit in enumerate(weeks.limits):
        if limit.max_minutes is None and limit.max_days is None:
            continue
        terms = [
            term
            for term in limit_terms.get((limit.teacher_id, iso_week_of(limit.days[0])), ())
            if limit.counts(term[0])
        ]
        if not terms:
            continue
        inside: dict[date, set[Period]] = defaultdict(set)
        outside: set[Period] = set()
        for _classes, _duration, _variable, periods in terms:
            for period in periods:
                if period.school_date in limit.days:
                    inside[period.school_date].add(period)
                else:
                    outside.add(period)
        budget = sum(period.duration_minutes for period in outside)
        # Two buildings may give overlapping periods: a day holds their union.
        capacity = {
            day: union_minutes(
                [
                    (
                        row.start_local.hour * 60 + row.start_local.minute,
                        row.end_local.hour * 60 + row.end_local.minute,
                    )
                    for row in periods
                ]
            )
            for day, periods in inside.items()
        }
        used = weeks.days(index)
        new = sorted((value for day, value in capacity.items() if day not in used), reverse=True)
        if limit.max_days is not None:
            new = new[: max(0, limit.max_days - len(used))]
        allowed = sum(new) + sum(value for day, value in capacity.items() if day in used)
        if limit.max_minutes is not None:
            allowed = min(allowed, max(0, limit.max_minutes - weeks.minutes(index)))
        model.Add(
            sum(duration * variable for _, duration, variable, _ in terms) <= budget + allowed
        )


def _add_role_capacity(model, snapshot, role_load_terms) -> None:
    """W22: editable minutes per ISO week fit available minutes minus the role reserve."""
    if snapshot is None or not any(not role.protected for role in snapshot.teacher_roles):
        return
    protected_by_teacher_iso: dict[tuple[int, tuple[int, int]], int] = defaultdict(int)
    for lesson in snapshot.protected_lessons:
        assignment = snapshot.assignment_for(lesson.assignment_id)
        if assignment is None:
            continue
        teacher_id = lesson.teacher_id or assignment.teacher_id
        protected_by_teacher_iso[(teacher_id, iso_week_of(lesson.period.school_date))] += (
            lesson.period.duration_minutes
        )
    for (teacher_id, iso), terms in sorted(role_load_terms.items()):
        if not terms:
            continue
        iso_year, iso_week = iso
        cap = snapshot.weekly_teaching_cap(teacher_id, iso_year, iso_week)
        if cap is None:
            continue
        protected = protected_by_teacher_iso.get((teacher_id, iso), 0)
        budget = cap - protected
        if budget <= 0:
            for _duration, variable in terms:
                model.Add(variable == 0)
        else:
            model.Add(sum(duration * variable for duration, variable in terms) <= budget)


def _protected_teacher_weeks(snapshot: PlanningSnapshot) -> set[tuple[int, int]]:
    weeks: set[tuple[int, int]] = set()
    for lesson in snapshot.protected_lessons:
        assignment = snapshot.assignment_for(lesson.assignment_id)
        if assignment is None:
            continue
        teacher_id = lesson.teacher_id or assignment.teacher_id
        weeks.add((teacher_id, week_index(snapshot.origin, lesson.period)))
    return weeks


def _add_quota_hints(
    model, snapshot, demands, available, room_minutes, q, final, waste, *, last_week_by_assignment
):
    hint = _greedy_hint(snapshot, demands, available, room_minutes)
    if hint is not None:
        hint_q, hint_final, hint_waste, hint_weeks = hint
        for key, variable in q.items():
            model.AddHint(variable, hint_q.get(key, 0))
        for key, variable in final.items():
            model.AddHint(variable, hint_final.get(key, 0))
        for key, variable in waste.items():
            model.AddHint(variable, hint_waste.get(key, 0))
        for assignment_id, variable in last_week_by_assignment.items():
            model.AddHint(variable, hint_weeks[assignment_id])


def _exclude_quota_distributions(model, q, final, excluded):
    for distribution in excluded:
        matches = []
        # Zero counts also condition the subproblem: extra short periods may
        # replace credit in the final period without changing positive counts.
        for key, variable in q.items():
            if key not in distribution.counts:
                match = model.NewBoolVar(f"cut_zero_{key}")
                model.Add(variable == 0).OnlyEnforceIf(match)
                model.Add(variable != 0).OnlyEnforceIf(match.Not())
                matches.append(match)
        for assignment_id, week, duration, count, final_marker in distribution.key():
            key = (assignment_id, week, duration)
            if key not in q:
                raise ValueError("An excluded distribution does not belong to the snapshot.")
            if final_marker == "final":
                match = model.NewBoolVar(f"cut_final_{key}")
                model.Add(final[key] == 1).OnlyEnforceIf(match)
                model.Add(final[key] == 0).OnlyEnforceIf(match.Not())
            else:
                match = model.NewBoolVar(f"cut_{key}")
                model.Add(q[key] == count).OnlyEnforceIf(match)
                model.Add(q[key] != count).OnlyEnforceIf(match.Not())
            matches.append(match)
        if matches:
            model.Add(sum(matches) <= len(matches) - 1)


def _add_precedence_quota_constraints(model, snapshot, q, last_week_by_assignment):
    """No quota of a successor before its predecessor's last week (WBS 3.5).

    The same week stays allowed: strict precedence already orders the lessons
    inside a week through the linear placement constraint.
    """
    for source, target in (*snapshot.precedences, *concentration_pairs(snapshot)):
        source_last = last_week_by_assignment.get(source)
        if source_last is None:
            continue
        for (owner, week, duration), variable in q.items():
            if owner != target:
                continue
            after = model.NewBoolVar(f"prec_{source}_{target}_{week}_{duration}")
            model.Add(week >= source_last).OnlyEnforceIf(after)
            model.Add(week <= source_last - 1).OnlyEnforceIf(after.Not())
            model.Add(variable == 0).OnlyEnforceIf(after.Not())


def plan_annual_quotas(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    *,
    excluded: Iterable[QuotaDistribution] = (),
    latest_week_limit: int | None = None,
    time_limit_seconds: float = 10.0,
    num_workers: int = 1,
    random_seed: int = 1,
    stop_at_first_complete: bool = False,
    should_cancel: Callable[[], bool] | None = None,
) -> AnnualPlan:
    """Plan a weekly quota distribution, excluding proven-infeasible ones."""
    if type(snapshot) is not PlanningSnapshot:
        raise ValueError("Annual planning needs a planning snapshot.")
    if time_limit_seconds <= 0:
        raise ValueError("The time limit must be positive.")
    if num_workers < 1:
        raise ValueError("At least one worker is required.")
    start = monotonic()
    deadline = start + time_limit_seconds

    def cancelled_plan(statistics):
        diagnostics.phase_finished("ANNUAL", started_at=start, status=STATUS_CANCELLED)
        return AnnualPlan(
            STATUS_CANCELLED, None, None, None, 0, False, monotonic() - start, statistics
        )

    if should_cancel is not None and should_cancel():
        return cancelled_plan({})

    demands = _quota_demands(snapshot, periods, deadline, start)
    if should_cancel is not None and should_cancel():
        return cancelled_plan({})
    if isinstance(demands, AnnualPlan):
        return demands
    build_start = monotonic()
    diagnostics.phase_started("ANNUAL")
    model = cp_model.CpModel()
    variables = _add_quota_variables(model, demands, deadline, start, snapshot)
    if should_cancel is not None and should_cancel():
        return cancelled_plan({})
    if isinstance(variables, AnnualPlan):
        return variables
    (
        q,
        final,
        waste,
        last_week_by_assignment,
        load_terms,
        room_set_terms,
        max_week,
        class_window_terms,
        pin_short,
        pinned,
        order_cost,
    ) = variables
    available, room_minutes = _availability_minutes(snapshot, demands)
    for key, minutes in sorted(available.items()):
        terms = load_terms.get(key)
        if terms:
            model.Add(sum(terms) <= minutes)
    _add_precedence_quota_constraints(model, snapshot, q, last_week_by_assignment)
    room_set_constraints = _impose_room_set_capacity(model, room_set_terms, room_minutes)

    _add_quota_hints(
        model,
        snapshot,
        demands,
        available,
        room_minutes,
        q,
        final,
        waste,
        last_week_by_assignment=last_week_by_assignment,
    )
    _exclude_quota_distributions(model, q, final, excluded)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = num_workers
    solver.parameters.random_seed = random_seed
    solver.parameters.stop_after_first_solution = stop_at_first_complete
    latest = model.NewIntVar(0, max_week, "latest_week")
    latest_terms = _latest_week_terms(model, q, last_week_by_assignment, pinned)
    if latest_terms:
        model.AddMaxEquality(latest, latest_terms)
    else:
        model.Add(latest == 0)
    if latest_week_limit is not None:
        if type(latest_week_limit) is not int or latest_week_limit < 0:
            raise ValueError("The latest-week limit must be a nonnegative integer.")
        model.Add(latest <= latest_week_limit)
    model.Minimize(latest)
    diagnostics.model_built("ANNUAL", model)
    statistics = {
        "variables": len(model.Proto().variables),
        "build_ms": int((monotonic() - build_start) * 1000),
        "solve_ms": 0,
        "room_set_constraints": room_set_constraints,
    }
    if should_cancel is not None and should_cancel():
        return cancelled_plan(statistics)
    model.remove_all_names()

    def run_solve():
        if should_cancel is not None and should_cancel():
            return cp_model.UNKNOWN
        return solve_with_cancellation(
            lambda: solver.Solve(model), solver.StopSearch, should_cancel
        )

    solve_start = monotonic()
    diagnostics.phase_started("ANNUAL", stage="LATEST_WEEK")
    solver.parameters.max_time_in_seconds = max(0.0, deadline - monotonic())
    status = run_solve()
    diagnostics.phase_finished(
        "ANNUAL",
        stage="LATEST_WEEK",
        started_at=solve_start,
        status=solver.StatusName(status),
    )
    statistics["solve_ms"] += int((monotonic() - solve_start) * 1000)
    if should_cancel is not None and should_cancel():
        return cancelled_plan(statistics)
    if status == cp_model.INFEASIBLE:
        diagnostics.phase_finished("ANNUAL", started_at=start, status=STATUS_INFEASIBLE)
        return AnnualPlan(
            STATUS_INFEASIBLE, None, None, None, 0, True, monotonic() - start, statistics
        )
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        diagnostics.phase_finished("ANNUAL", started_at=start, status=STATUS_INCONCLUSIVE)
        return AnnualPlan(
            STATUS_INCONCLUSIVE, None, None, None, 0, False, monotonic() - start, statistics
        )
    latest_value = int(solver.ObjectiveValue())
    latest_proven = status == cp_model.OPTIMAL
    bound_value = math.ceil(solver.BestObjectiveBound())
    counts = _counts(q, solver)
    shares = _shares(class_window_terms, solver)
    finals = {
        assignment_id: (week, duration)
        for (assignment_id, week, duration), variable in final.items()
        if solver.Value(variable)
    }
    waste_minutes = sum(solver.Value(variable) for variable in waste.values())
    model.Add(latest == latest_value)
    wasted = sum(waste.values()) if waste else 0
    if pin_short:
        # One pinned lesson weighs more than every possible wasted minute.
        wasted += (1 + sum(key[2] for key in waste)) * sum(pin_short)
    model.Minimize(wasted)
    remaining_time = deadline - monotonic()
    if remaining_time > 0 and not stop_at_first_complete:
        solve_start = monotonic()
        diagnostics.phase_started("ANNUAL", stage="WASTE")
        solver.parameters.max_time_in_seconds = remaining_time
        status = run_solve()
        diagnostics.phase_finished(
            "ANNUAL", stage="WASTE", started_at=solve_start, status=solver.StatusName(status)
        )
        statistics["solve_ms"] += int((monotonic() - solve_start) * 1000)
        if should_cancel is not None and should_cancel():
            return cancelled_plan(statistics)
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            counts = _counts(q, solver)
            shares = _shares(class_window_terms, solver)
            finals = {
                assignment_id: (week, duration)
                for (assignment_id, week, duration), variable in final.items()
                if solver.Value(variable)
            }
            unpinned = sum(solver.Value(variable) for variable in pin_short)
            waste_minutes = sum(solver.Value(variable) for variable in waste.values())
            remaining_time = deadline - monotonic()
            if order_cost and remaining_time > 0:
                # Third, and only now: latest week and waste can no longer get worse.
                model.Add(sum(waste.values()) <= waste_minutes)
                if pin_short:
                    model.Add(sum(pin_short) <= unpinned)
                model.Minimize(sum(order_cost))
                model.ClearHints()
                for variable in (*q.values(), *final.values(), *waste.values()):
                    model.AddHint(variable, solver.Value(variable))
                solve_start = monotonic()
                diagnostics.phase_started("ANNUAL", stage="ORDER")
                solver.parameters.max_time_in_seconds = remaining_time
                solver.parameters.max_deterministic_time = ANNUAL_ORDER_DETERMINISTIC_TIME
                status = run_solve()
                diagnostics.phase_finished(
                    "ANNUAL",
                    stage="ORDER",
                    started_at=solve_start,
                    status=solver.StatusName(status),
                )
                statistics["solve_ms"] += int((monotonic() - solve_start) * 1000)
                if should_cancel is not None and should_cancel():
                    return cancelled_plan(statistics)
                if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                    counts = _counts(q, solver)
                    shares = _shares(class_window_terms, solver)
                    finals = {
                        assignment_id: (week, duration)
                        for (assignment_id, week, duration), variable in final.items()
                        if solver.Value(variable)
                    }
    diagnostics.phase_finished("ANNUAL", started_at=start, status=STATUS_FEASIBLE)
    return AnnualPlan(
        STATUS_FEASIBLE,
        QuotaDistribution(counts, finals, shares),
        latest_value,
        bound_value,
        waste_minutes,
        latest_proven,
        monotonic() - start,
        statistics,
    )
