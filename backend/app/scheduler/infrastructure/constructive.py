"""Chronological construction with parallel curricular progress.

Teachers and classes with less availability take priority while on pace, then
lessons outside Evitar blocks, then subjects with less progress (D32, D33).
Repeating the weekly pattern may compensate for one lesson of progress.
Free resource combinations remain eligible even when other subjects must wait.
Construction failure is inconclusive; every returned plan is independently valid.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import replace
from datetime import date, datetime
from fractions import Fraction
from time import monotonic

from ortools.graph.python import min_cost_flow
from ortools.sat.python import cp_model

from app.scheduler.domain.availability_priority import (
    AvailabilityLedger,
    PaceWatch,
)
from app.scheduler.domain.block_gate import BlockGate
from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    PlanningSnapshot,
    ScheduledLesson,
    TeacherPresenceRule,
    UnavailableResource,
    allocate_lesson_identity,
    continuous_break_minutes,
)
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.capacity import (
    aggregate_capacity_check,
    available_rooms,
    canonical_periods,
    eligible_periods,
    residual_minutes,
    rooms_for,
)
from app.scheduler.domain.class_order import ClassTurns
from app.scheduler.domain.pins import open_pins, pin_wants, pins_at
from app.scheduler.domain.priorities import PriorityWeights
from app.scheduler.domain.priority_value import (
    WeeklyHistory,
    option_value,
)
from app.scheduler.domain.priority_value import (
    _fills_hour as _fills_hour,
)
from app.scheduler.domain.priority_value import (
    _gap_minutes as _gap_minutes,
)
from app.scheduler.domain.priority_value import (
    _gap_option_measure as _gap_option_measure,
)
from app.scheduler.domain.priority_value import (
    _joined_day_gain as _joined_day_gain,
)
from app.scheduler.domain.priority_value import (
    _local_interval as _local_interval,
)
from app.scheduler.domain.priority_value import (
    _option_measures as _option_measures,
)
from app.scheduler.domain.priority_value import (
    _pace_lag as _pace_lag,
)
from app.scheduler.domain.priority_value import (
    _pace_peers as _pace_peers,
)
from app.scheduler.domain.priority_value import (
    _preference_value as _preference_value,
)
from app.scheduler.domain.priority_value import (
    _room_value as _room_value,
)
from app.scheduler.domain.projection import (
    FutureLesson,
    ModuleSlice,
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
    _continues_open_presence as _continues_open_presence,
)
from app.scheduler.infrastructure.construction_support import (
    _evitar_kinds as _evitar_kinds,
)
from app.scheduler.infrastructure.construction_support import (
    _gives_up as _gives_up,
)
from app.scheduler.infrastructure.construction_support import (
    _longest_presences as _longest_presences,
)
from app.scheduler.infrastructure.construction_support import (
    _minimum_presence_teachers as _minimum_presence_teachers,
)
from app.scheduler.infrastructure.construction_support import (
    _next_module as _next_module,
)
from app.scheduler.infrastructure.construction_support import (
    _predecessors_ready,
    classes_may_attend,
    complete_chains,
    give_way_to_later_lessons,
    keep_every_hour,
    leaving_no_trace,
    walk_again,
)
from app.scheduler.infrastructure.construction_support import (
    _presence_day_complies as _presence_day_complies,
)
from app.scheduler.infrastructure.construction_support import (
    _presence_left_fits as _presence_left_fits,
)
from app.scheduler.infrastructure.construction_support import (
    _resource_keys as _resource_keys,
)
from app.scheduler.infrastructure.construction_support import (
    _scarcity as _scarcity,
)
from app.scheduler.infrastructure.construction_support import (
    _slots_by_day as _slots_by_day,
)
from app.scheduler.infrastructure.construction_support import (
    class_day_excess_option_value as class_day_excess_option_value,
)
from app.scheduler.infrastructure.construction_support import (
    class_day_gap_refused as class_day_gap_refused,
)
from app.scheduler.infrastructure.pin_booking import book_pins, walk_steps
from app.scheduler.infrastructure.placement_model import _module_completed


def _flow_selection(
    options: list[tuple[Assignment, tuple[int, ...]]],
    shared: AbstractSet[int] = frozenset(),
) -> list[tuple[Assignment, int]] | None:
    """Match resources; validate each selected subject's actual room domain.

    The flow model assumes a unit occupies one class. A joint unit falls back to
    the small CP-SAT repair in :func:`_select_period` (WBS 3.3.1).
    """
    if any(len(row.class_ids) != 1 for row, _rooms in options):
        return None
    rooms_by_class: dict[int, tuple[int, ...]] = {}
    rooms_by_assignment = {row.assignment_id: rooms for row, rooms in options}
    for assignment, rooms in options:
        class_id = assignment.class_ids[0]
        rooms_by_class[class_id] = tuple(dict.fromkeys((*rooms_by_class.get(class_id, ()), *rooms)))
    flow = min_cost_flow.SimpleMinCostFlow()
    nodes: dict[tuple, int] = {}

    def node(kind: str, identity: int = 0) -> int:
        return nodes.setdefault((kind, identity), len(nodes))

    source, sink = node("source"), node("sink")
    teachers = sorted({row.teacher_id for row, _rooms in options})
    rooms = sorted({room for _row, values in options for room in values})
    for teacher in teachers:
        flow.add_arc_with_capacity_and_unit_cost(source, node("teacher", teacher), 1, 0)
    for class_id in sorted(rooms_by_class):
        flow.add_arc_with_capacity_and_unit_cost(
            node("class", class_id), node("class_out", class_id), 1, 0
        )
    for room in rooms:
        capacity = len(rooms_by_class) if room in shared else 1
        flow.add_arc_with_capacity_and_unit_cost(node("room", room), sink, capacity, 0)
    assignment_arcs = []
    for rank, (assignment, _rooms) in enumerate(options):
        arc = flow.add_arc_with_capacity_and_unit_cost(
            node("teacher", assignment.teacher_id),
            node("class", assignment.class_ids[0]),
            1,
            rank,
        )
        assignment_arcs.append((assignment, arc))
    room_arcs = {
        (class_id, room): flow.add_arc_with_capacity_and_unit_cost(
            node("class_out", class_id), node("room", room), 1, 0
        )
        for class_id, values in sorted(rooms_by_class.items())
        for room in values
    }
    upper = min(len(teachers), len(rooms_by_class), _room_places(rooms, shared, len(options)))
    flow.set_node_supply(source, upper)
    flow.set_node_supply(sink, -upper)
    status = flow.solve_max_flow_with_min_cost()
    if status != flow.OPTIMAL:
        raise RuntimeError(f"Period resource matching failed: {status}.")
    selected = [
        (
            assignment,
            next(
                room
                for room in rooms_by_class[assignment.class_ids[0]]
                if flow.flow(room_arcs[(assignment.class_ids[0], room)])
            ),
        )
        for assignment, arc in assignment_arcs
        if flow.flow(arc)
    ]
    if any(room not in rooms_by_assignment[row.assignment_id] for row, room in selected):
        # Selected classes are unique. A second flow assigns their actual rooms.
        refined = _flow_selection(
            [(row, rooms_by_assignment[row.assignment_id]) for row, _room in selected], shared
        )
        return refined if refined is not None and len(refined) == len(selected) else None
    return selected


# ponytail: deterministic-time budget for one period repair. A repair that reaches it keeps
# the greedy fill's feasible choices. Raise it only with a measured period that needs more.
PERIOD_REPAIR_DETERMINISTIC_TIME = 0.02


def _room_places(rooms: Iterable[int], shared: AbstractSet[int], lessons: int) -> int:
    """Lessons the rooms can hold in one period: a shared room takes any number."""
    return sum(lessons if room in shared else 1 for room in rooms)


def _greedy_period_selection(
    options: list[tuple[Assignment, tuple[int, ...]]],
    shared: AbstractSet[int] = frozenset(),
) -> list[tuple[Assignment, int]]:
    """Choose the first available resource combination in option order."""
    selected = []
    classes: set[int] = set()
    teachers: set[int] = set()
    rooms: set[int] = set()
    for assignment, available in options:
        room = next((value for value in available if value in shared or value not in rooms), None)
        if classes & set(assignment.class_ids) or assignment.teacher_id in teachers or room is None:
            continue
        selected.append((assignment, room))
        classes.update(assignment.class_ids)
        teachers.add(assignment.teacher_id)
        rooms.add(room)
    return selected


def _deficit_teachers(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    rules: Mapping[int, TeacherPresenceRule],
    longest: Mapping[int, int],
    teacher_minutes: Mapping[int, int],
) -> frozenset[int]:
    """Presence-rule teachers whose minutes cannot all be placed (W02).

    Either a proven capacity shortage touches the teacher, one of its units or
    one of its classes, or its minutes cannot split into valid presences. Only
    these teachers may end a day with minutes that no valid presence can teach.
    """
    check = aggregate_capacity_check(snapshot, periods)
    short = set(check.teacher_deficits) | {
        assignment.teacher_id
        for assignment in snapshot.assignments
        if assignment.assignment_id in check.deficits
        or any(class_id in check.class_deficits for class_id in assignment.class_ids)
    }
    return frozenset(
        teacher
        for teacher, rule in rules.items()
        if teacher in short
        or not _presence_left_fits(teacher_minutes.get(teacher, 0), rule, longest[teacher])
    )


def _period_resource_upper_bound(
    options: list[tuple[Assignment, tuple[int, ...]]], shared: AbstractSet[int] = frozenset()
) -> int:
    return min(
        len({class_id for row, _ in options for class_id in row.class_ids}),
        len({row.teacher_id for row, _ in options}),
        _room_places(
            {room for _, available in options for room in available}, shared, len(options)
        ),
    )


def _fairness_ratio(
    assignment: Assignment, class_remaining: Mapping[int, int], class_initial: Mapping[int, int]
) -> Fraction:
    """Share of the initial balance a unit's neediest class still has to place."""
    return max(
        (
            Fraction(class_remaining[class_id], class_initial[class_id])
            for class_id in assignment.class_ids
            if class_initial.get(class_id, 0) > 0
        ),
        default=Fraction(0),
    )


def _fairness_key(
    assignment: Assignment,
    class_remaining: Mapping[int, int],
    class_initial: Mapping[int, int],
    class_last_placed: Mapping[int, int],
) -> tuple[Fraction, int]:
    """Prioritize classes with the highest remaining/initial ratio, alternating on ties."""
    last_turn = min(
        (class_last_placed.get(class_id, 0) for class_id in assignment.class_ids), default=0
    )
    return (-_fairness_ratio(assignment, class_remaining, class_initial), last_turn)


def _fairness_ratios(
    options: Sequence[tuple[Assignment, tuple[int, ...]]],
    class_remaining: Mapping[int, int],
    class_initial: Mapping[int, int],
) -> dict[int, Fraction]:
    return {
        assignment.assignment_id: _fairness_ratio(assignment, class_remaining, class_initial)
        for assignment, _rooms in options
    }


def _fairness_levels(fairness: Mapping[int, Fraction]) -> dict[int, int]:
    """Dense rank of the distinct ratios: equal ratios share a level, the neediest is highest."""
    levels = {ratio: level for level, ratio in enumerate(sorted(set(fairness.values())), 1)}
    return {identity: levels[ratio] for identity, ratio in fairness.items()}


# CP-SAT needs the objective to stay inside int64; a period that would not fit loses fairness.
_OBJECTIVE_LIMIT = 2**62


def _period_objective_weights(
    options: list[tuple[Assignment, tuple[int, ...]]],
    scores: Mapping[tuple[int, int], tuple[bool, int, int]] | None,
    fill_admitted: bool,
    fair_levels: Mapping[int, int] | None = None,
    shared: AbstractSet[int] = frozenset(),
) -> tuple[dict[int, int], int, int, int, int]:
    """Keep count, urgency, fill, fairness and school values in their integer scale.

    Each tier outweighs everything below it: necessity and count, urgency, lesson
    fill, fairness level, school value. Without ``fair_levels`` the scale is the
    legacy one.
    """
    total_value = (
        sum(
            abs(value)
            for assignment, available in options
            for room in available
            for _necessary, value, _priority in (
                scores.get((assignment.assignment_id, room), (False, 0, 0)),
            )
        )
        if scores is not None
        else 0
    )
    # Urgency enters the objective as a rank, so school-sized capacities in minutes
    # cannot push the coefficient sum past int64 and invalidate the model.
    urgencies = (
        sorted(
            {
                priority
                for assignment, available in options
                for room in available
                for necessary, _value, priority in (
                    scores.get((assignment.assignment_id, room), (False, 0, 0)),
                )
                if necessary
            }
        )
        if scores is not None
        else []
    )
    urgency_rank = {priority: len(urgencies) - index for index, priority in enumerate(urgencies)}
    max_rank = len(urgencies)
    chosen = _period_resource_upper_bound(options, shared)
    fair_tiers = (
        ((2 * total_value + 1, max(fair_levels.values())),)
        if fair_levels and scores is not None
        else ()
    )
    for fair_weight, max_level in (*fair_tiers, (0, 0)):
        fair_span = chosen * max_level * fair_weight
        fill_weight = (fair_span + 2 * total_value + 1) if fill_admitted else 0
        priority_weight = len(options) * fill_weight + fair_span + 2 * total_value + 1
        priority_bound = (
            len(options) * max_rank * priority_weight + len(options) * fill_weight + fair_span
        )
        count_weight = (
            priority_bound + 2 * total_value + 1 if scores is not None else len(options) ** 2 + 1
        )
        largest_choice = (
            count_weight
            + max_rank * priority_weight
            + fill_weight
            + max_level * fair_weight
            + total_value
        )
        if chosen * largest_choice < _OBJECTIVE_LIMIT:
            break
    return urgency_rank, fair_weight, fill_weight, priority_weight, count_weight


def _period_repair_model(
    options: list[tuple[Assignment, tuple[int, ...]]],
    selected: list[tuple[Assignment, int]],
    scores: Mapping[tuple[int, int], tuple[bool, int, int]] | None,
    fill_admitted: bool,
    fairness: Mapping[int, Fraction] | None = None,
    shared: AbstractSet[int] = frozenset(),
) -> tuple[cp_model.CpModel, dict[tuple, tuple[Assignment, cp_model.IntVar]]]:
    """Build the period model in its original variable and constraint order."""
    model = cp_model.CpModel()
    choices: dict[tuple, tuple[Assignment, cp_model.IntVar]] = {}
    resource_choices: dict[tuple[str, int], list] = defaultdict(list)
    preferred = {(row.assignment_id, room) for row, room in selected}
    choice_variables: list[cp_model.IntVar] = []
    coefficients: list[int] = []
    fair_levels = _fairness_levels(fairness) if fairness else {}
    urgency_rank, fair_weight, fill_weight, priority_weight, count_weight = (
        _period_objective_weights(options, scores, fill_admitted, fair_levels, shared)
    )
    for rank, (assignment, available) in enumerate(options):
        for room in available:
            key = (assignment.class_ids, assignment.teacher_id, room)
            # Identical resource choices retain the highest-priority subject.
            if key in choices:
                continue
            variable = model.new_bool_var(f"choice_{assignment.assignment_id}_{room}")
            choices[key] = (assignment, variable)
            identities = [
                ("teacher", assignment.teacher_id),
                *((("room", room),) if room not in shared else ()),
                *(("class", class_id) for class_id in assignment.class_ids),
            ]
            for kind, identity in identities:
                resource_choices[(kind, identity)].append(variable)
            if scores is None:
                coefficient = count_weight + len(options) - rank
            else:
                necessary, value, priority = scores.get(
                    (assignment.assignment_id, room), (False, 0, 0)
                )
                coefficient = (
                    int(necessary) * count_weight
                    + urgency_rank.get(priority, 0) * priority_weight * int(necessary)
                    + fill_weight
                    + fair_levels.get(assignment.assignment_id, 0) * fair_weight
                    + value
                )
            choice_variables.append(variable)
            coefficients.append(coefficient)
            model.add_hint(variable, int((assignment.assignment_id, room) in preferred))
    for variables in resource_choices.values():
        model.add_at_most_one(variables)
    # An empty period keeps the constant objective it always had.
    objective = (
        cp_model.LinearExpr.weighted_sum(choice_variables, coefficients) if choice_variables else 0
    )
    model.maximize(objective)
    return model, choices


def _solve_period_repair(
    model: cp_model.CpModel,
    choices: dict[tuple, tuple[Assignment, cp_model.IntVar]],
    selected: list[tuple[Assignment, int]],
    *,
    deadline: float | None,
    scores: Mapping[tuple[int, int], tuple[bool, int, int]] | None,
) -> list[tuple[Assignment, int]]:
    """Use the original budgets and preserve greedy fallback and choice order."""
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 1
    if scores is None:
        # ponytail: each period gets a short repair; unresolved choices keep the
        # feasible greedy selection and final coverage still needs validation.
        solver.parameters.max_time_in_seconds = 0.1
        if deadline is not None:
            solver.parameters.max_time_in_seconds = min(0.1, max(0.0, deadline - monotonic()))
    else:
        # Weighted repairs stop in deterministic solver time, so a loaded machine cannot
        # change the schedule (I03). A global deadline still bounds wall time.
        solver.parameters.max_deterministic_time = PERIOD_REPAIR_DETERMINISTIC_TIME
        if deadline is not None:
            solver.parameters.max_time_in_seconds = max(0.0, deadline - monotonic())
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return selected
    return [
        (assignment, key[2])
        for key, (assignment, variable) in choices.items()
        if solver.Value(variable)
    ]


def _select_period(
    options: list[tuple[Assignment, tuple[int, ...]]],
    *,
    deadline: float | None,
    scores: Mapping[tuple[int, int], tuple[bool, int, int]] | None = None,
    fill_admitted: bool = False,
    fairness: Mapping[int, Fraction] | None = None,
    shared: AbstractSet[int] = frozenset(),
) -> list[tuple[Assignment, int]]:
    """Fill a period; repair greedy resource choices with a small native model.

    With ``fill_admitted`` (relaxed and fill passes) every option the pass admitted
    counts for filling the hour before its value: an admitted option with a negative
    value is still taught rather than left out (T07, T11).
    ``fairness`` (partial passes) maps each option to the share of its classes' balance
    still unplaced. It orders only solutions with the same lessons, and the flow matching,
    which ignores that order, is skipped.
    """
    selected = _greedy_period_selection(options, shared)
    upper = _period_resource_upper_bound(options, shared)
    if scores is None and len(selected) == upper:
        return selected

    if scores is None and fairness is None:
        matched = _flow_selection(options, shared)
        if matched is not None:
            return matched

    # ponytail: resolve only this period, without annual placement variables.
    # A construction dead end still falls back to the existing complete search.
    model, choices = _period_repair_model(
        options, selected, scores, fill_admitted, fairness, shared
    )
    return _solve_period_repair(model, choices, selected, deadline=deadline, scores=scores)


def _select_period_in_order(
    options: list[tuple[Assignment, tuple[int, ...]]],
    period: Period,
    turns: ClassTurns | None,
    *,
    wants: Callable[[Assignment, Period], bool],
    scores: Mapping[tuple[int, int], tuple[bool, int, int]] | None = None,
    **arguments,
) -> list[tuple[Assignment, int]]:
    """:func:`_select_period`, then the class order of each teacher (W20).

    A teacher's classes are swapped only when the period keeps as many lessons and
    as many necessary ones, so the order never leaves an hour out of the period.
    A lesson that a weekly minimum wants only gives way to another one it wants.
    """
    selected = _select_period(options, scores=scores, **arguments)
    if turns is None:
        return selected

    def necessary(rows: list[tuple[Assignment, int]]) -> int:
        if scores is None:
            return 0
        return sum(scores.get((row.assignment_id, room), (False, 0, 0))[0] for row, room in rows)

    day, minutes = period.school_date, period.duration_minutes
    for teacher in sorted({row.teacher_id for row, _room in selected}):
        if not turns.in_force(teacher, day):
            continue
        ranks = {
            row.assignment_id: turns.rank(teacher, row.class_ids, day, minutes)
            for row, _rooms in options
            if row.teacher_id == teacher
        }
        current = next((row for row, _room in selected if row.teacher_id == teacher), None)
        if current is None:
            continue
        wanted = wants(current, period)
        now = ranks[current.assignment_id]
        for rank in sorted({value for value in ranks.values() if value < now}):
            narrowed = [
                (row, rooms)
                for row, rooms in options
                if row.teacher_id != teacher
                or (ranks[row.assignment_id] == rank and (not wanted or wants(row, period)))
            ]
            retried = _select_period(narrowed, scores=scores, **arguments)
            if (
                len(retried) >= len(selected)
                and necessary(retried) >= necessary(selected)
                and any(row.teacher_id == teacher for row, _room in retried)
            ):
                selected, options = retried, narrowed
                break
    return selected


def _interrupted(deadline: float | None, should_cancel: Callable[[], bool] | None) -> bool:
    return (should_cancel is not None and should_cancel()) or (
        deadline is not None and monotonic() >= deadline
    )


def strict_window_periods(
    snapshot: PlanningSnapshot, periods: tuple[Period, ...], weights: PriorityWeights | None
) -> tuple[Period, ...]:
    """T09: a weighted strict pass places no lesson after the preferred end date.

    Without weights the strict pass keeps every period (I02). The relaxed and fill
    passes always keep every period. A period asked by a pin stays: it was asked for.
    """
    if weights is None:
        return periods
    return tuple(
        row
        for row in periods
        if row.school_date <= snapshot.preferred_end_date or pins_at(snapshot, row)
    )


def construct_schedule(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    *,
    deadline: float | None = None,
    should_cancel: Callable[[], bool] | None = None,
    weekly_reference: CandidateSchedule | None = None,
    weights: PriorityWeights | None = None,
    allow_partial: bool = False,
) -> CandidateSchedule | None:
    """Construct one complete plan, preserving hard rules and protected credit.

    The strict pass skips an Evitar block that a teacher or class needs for its
    own hours (tech spec T08). If that filter refused an option and the pass
    failed, one relaxed pass repeats the construction without it (T09).
    With ``allow_partial=True``, a pass that cannot complete still returns a
    valid partial plan with ``unplaced`` modules unless interrupted or empty.
    A chain of concentrated assignments that lacks hours gets a second attempt without
    whole blocks (``complete_chains``).
    """

    def interrupted() -> bool:
        return _interrupted(deadline, should_cancel)

    return keep_every_hour(
        snapshot,
        periods,
        lambda ordered, book_ahead: complete_chains(
            ordered,
            lambda target, _released: _construct_passes(
                target,
                periods,
                deadline=deadline,
                should_cancel=should_cancel,
                weekly_reference=weekly_reference,
                weights=weights,
                allow_partial=allow_partial,
                book_ahead=book_ahead,
            ),
            interrupted,
        ),
        interrupted,
    )


def _construct_passes(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    *,
    deadline: float | None,
    should_cancel: Callable[[], bool] | None,
    weekly_reference: CandidateSchedule | None,
    weights: PriorityWeights | None,
    allow_partial: bool,
    book_ahead: bool,
) -> CandidateSchedule | None:
    """The strict, relaxed, fill and partial passes, in turn, until one gives a plan."""
    strict_periods = strict_window_periods(snapshot, periods, weights)
    candidate, refused, paced_out = _construct_pass(
        snapshot,
        strict_periods,
        book_ahead=book_ahead,
        deadline=deadline,
        should_cancel=should_cancel,
        weekly_reference=weekly_reference,
        weights=weights,
        strict=weights is None or bool(weights.teacher_preferences or weights.class_preferences),
        keep_partial=allow_partial,
    )
    if (
        candidate is None
        and (refused or paced_out or strict_periods != periods)
        and not _interrupted(deadline, should_cancel)
    ):
        candidate, _refused, _paced_out = _construct_pass(
            snapshot,
            periods,
            book_ahead=book_ahead,
            deadline=deadline,
            should_cancel=should_cancel,
            weekly_reference=weekly_reference,
            weights=weights,
            strict=False,
            keep_partial=allow_partial,
        )
    if candidate is None and weights is not None and not _interrupted(deadline, should_cancel):
        candidate, _refused, _paced_out = _construct_pass(
            snapshot,
            periods,
            book_ahead=book_ahead,
            deadline=deadline,
            should_cancel=should_cancel,
            weekly_reference=weekly_reference,
            weights=weights,
            strict=False,
            fill=True,
            keep_partial=allow_partial,
        )
    if candidate is None and allow_partial and not _interrupted(deadline, should_cancel):
        candidate, _refused, _paced_out = _construct_pass(
            snapshot,
            periods,
            book_ahead=book_ahead,
            deadline=deadline,
            should_cancel=should_cancel,
            weekly_reference=weekly_reference,
            weights=weights,
            strict=False,
            fill=weights is not None,
            allow_partial=True,
        )
    return candidate


class _ConstructionPass:
    """One generation pass owns committed resources and tentative presence previews."""

    def __init__(
        self,
        snapshot: PlanningSnapshot,
        periods: tuple[Period, ...],
        *,
        deadline: float | None,
        should_cancel: Callable[[], bool] | None,
        weekly_reference: CandidateSchedule | None,
        weights: PriorityWeights | None,
        strict: bool,
        fill: bool,
        allow_partial: bool = False,
    ) -> None:
        self.snapshot = snapshot
        self.periods = periods
        self.deadline = deadline
        self.should_cancel = should_cancel
        self.weekly_reference = weekly_reference
        self.weights = weights
        self.strict = strict
        self.fill = fill
        self.allow_partial = allow_partial
        self.initialize_calendar()
        self.initialize_progress()
        self.initialize_weekly_reference()
        self.initialize_identities()
        self.class_gate = ClassHourGate.of(snapshot)
        self.subject_gate = SubjectGate.of(snapshot)
        self.teacher_weeks = TeacherWeeks.of(snapshot.school_rules)
        self.class_turns = ClassTurns.of(
            snapshot.school_rules, snapshot.assignments, self.remaining
        )
        self.block_gate = BlockGate.of(snapshot)
        self.hold_order = False
        # Only these can gain from a later walk, which saves walking for everyone again.
        self.held_back: set[int] = set()
        self.keep_partial = False
        self.last_eligible: dict[int, datetime] = {}
        # Pins go first: booked ahead of the walk, or else only offered first.
        self.book_ahead = True
        self.ahead: defaultdict[date, set[int]] = defaultdict(set)
        self.pin_slots: dict[int, dict[tuple, Period]] = {}
        self.initialize_protected()
        self.initialize_precedence()

    def initialize_calendar(self):
        self.canonical = canonical_periods(self.periods)
        slots = sorted(
            self.snapshot.grid_slots,
            key=lambda slot: (slot.day_of_week, slot.start_local, slot.end_local),
        )
        by_building: dict[int | None, list] = {}
        for slot in slots:
            by_building.setdefault(slot.building_id, []).append(slot)
        # The neighbour of a slot is the previous one of its own building.
        self.several_buildings = len(by_building) > 1
        self.preceding_ends = {
            (
                right.building_id if self.several_buildings else None,
                right.day_of_week,
                right.start_local,
                right.end_local,
            ): left.end_local.hour * 60 + left.end_local.minute
            for rows in by_building.values()
            for left, right in zip(rows, rows[1:], strict=False)
            if left.day_of_week == right.day_of_week and left.end_local <= right.start_local
        }

    def preceding_end(self, period: Period) -> int | None:
        # Periods of a one-building school carry no building.
        building_id = period.building_id if self.several_buildings else None
        return self.preceding_ends.get(
            (building_id, period.school_date.weekday(), period.start_local, period.end_local)
        )

    def initialize_progress(self):
        self.assignments = {row.assignment_id: row for row in self.snapshot.assignments}
        self.home_rooms = {row.class_id: row.room_id for row in self.snapshot.home_rooms}
        schedulable = {
            identity: row
            for identity, row in self.assignments.items()
            if not self.snapshot.teacher_is_inactive(row.teacher_id)
        }
        self.pace_peers = _pace_peers(schedulable) if self.weights is not None else {}
        self.evitar_kinds = _evitar_kinds(self.weights)
        self.required = {
            identity: sum(module.required_minutes for module in row.modules)
            for identity, row in self.assignments.items()
        }
        self.remaining = {
            identity: (
                0
                if self.snapshot.teacher_is_inactive(row.teacher_id)
                else residual_minutes(self.snapshot, identity)
            )
            for identity, row in self.assignments.items()
        }
        self.initial_remaining = dict(self.remaining)
        self.class_last_placed: dict[int, int] = defaultdict(int)
        self._place_turn = 0
        self.cursor = {
            identity: {
                module.module_id: self.snapshot.executed_minutes.get(identity, {}).get(
                    module.module_id, 0
                )
                for module in row.modules
            }
            for identity, row in self.assignments.items()
        }

    def initialize_weekly_reference(self):
        self.busy: dict[tuple, list[Period]] = defaultdict(list)
        self.occupancy: dict[tuple, list[tuple[int, int]]] = defaultdict(list)
        self.assignment_occupancy: dict[tuple[int, date], list[tuple[int, int]]] = defaultdict(list)
        self.teacher_day_buildings: dict[tuple, list[tuple[Period, int | None]]] = defaultdict(list)
        self._teacher_week_minutes: dict[tuple[int, tuple[int, int]], int] = defaultdict(int)
        self._weekly_cap_cache: dict[tuple[int, tuple[int, int]], int | None] = {}
        self.class_travel = class_travel_applies(self.snapshot)
        self.preview_buildings: list[tuple[Period, int | None]] = []
        self.weekly_pattern: dict[tuple, tuple[int, int]] = {}
        # Weighted weekly stability compares with the previous teaching day, as the metric
        # does; the unweighted ordering keeps its first-week pattern (I02).
        self.weekly_history = WeeklyHistory(self.snapshot)
        if self.weekly_reference is not None:
            for row in self.weekly_reference.lessons:
                assignment = self.assignments.get(row.assignment_id)
                if assignment is not None:
                    for class_id in assignment.class_ids:
                        self.weekly_pattern.setdefault(
                            (
                                class_id,
                                row.period.school_date.weekday(),
                                row.period.start_local,
                                row.period.end_local,
                            ),
                            (row.assignment_id, row.room_id),
                        )
                        if self.weights is not None:
                            self.weekly_history.record(
                                class_id,
                                row.period.school_date,
                                row.period.start_local,
                                row.period.end_local,
                                row.assignment_id,
                            )

    def initialize_identities(self):
        self.used_ids = {row.lesson_id for row in self.snapshot.protected_lessons} | set(
            self.snapshot.reserved_lesson_ids
        )
        self.started_classes = {
            class_id
            for identity, row in self.assignments.items()
            if not self.snapshot.teacher_is_inactive(row.teacher_id)
            and self.remaining[identity] < self.required[identity]
            for class_id in row.class_ids
        }

    def initialize_protected(self):
        self.protected_intervals: dict[tuple, set[tuple[int, int]]] = defaultdict(set)
        for lesson in self.snapshot.protected_lessons:
            assignment = self.assignments[lesson.assignment_id]
            teacher = lesson.teacher_id or assignment.teacher_id
            self.occupy(assignment, lesson.period, lesson.room_id, teacher, fact=True)
            self.protected_intervals[("teacher", teacher, lesson.period.school_date)].add(
                _local_interval(lesson.period)
            )
            for module_slice in lesson.slices:
                self.cursor[lesson.assignment_id][module_slice.module_id] += (
                    module_slice.credit_minutes
                )

    def initialize_precedence(self):
        self.predecessors: dict[int, list[int]] = defaultdict(list)
        for source, target in self.snapshot.precedences:
            self.predecessors[target].append(source)
        self.last_end: dict[int, datetime] = {}
        for lesson in self.snapshot.protected_lessons:
            current = self.last_end.get(lesson.assignment_id)
            if current is None or lesson.period.end_utc > current:
                self.last_end[lesson.assignment_id] = lesson.period.end_utc

    def prepare_options(self):
        self.options_by_period: dict[Period, list[Assignment]] = defaultdict(list)
        self.eligible_by_assignment: dict[int, tuple[Period, ...]] = {}
        self.room_domain: dict[int, frozenset[int]] = {}
        self.room_pressure: dict[int, Fraction] = defaultdict(Fraction)
        self.class_remaining: dict[int, int] = defaultdict(int)
        self.teacher_remaining: dict[int, int] = defaultdict(int)
        for identity, assignment in self.assignments.items():
            if _interrupted(self.deadline, self.should_cancel):
                return False
            if self.remaining[identity] <= 0:
                continue
            eligible = eligible_periods(self.snapshot, assignment, self.canonical)
            self.eligible_by_assignment[identity] = eligible
            if eligible:
                self.last_eligible[identity] = eligible[-1].start_utc
            for period in eligible:
                self.options_by_period[period].append(assignment)
            for class_id in assignment.class_ids:
                self.class_remaining[class_id] += self.remaining[identity]
            self.teacher_remaining[assignment.teacher_id] += self.remaining[identity]
            domain = frozenset().union(
                *(rooms_for(self.snapshot, assignment, period) for period in eligible)
            )
            self.room_domain[identity] = domain
            # A shared room is never scarce.
            for room in domain - self.snapshot.shared_room_ids:
                self.room_pressure[room] += Fraction(self.remaining[identity], len(domain))
        self.class_initial: dict[int, int] = dict(self.class_remaining)
        return True

    def initialize_presence(self):
        self._ledger = AvailabilityLedger.build(
            self.snapshot, self.eligible_by_assignment, self.remaining
        )
        self.ranks: dict[int, int] = defaultdict(int)
        self.lessons: list[ScheduledLesson] = []
        self.dispensed_teachers = self.snapshot.lunch_dispensed_teacher_ids
        self.presence_rules = _minimum_presence_teachers(self.snapshot)
        self.slots_by_day = _slots_by_day(self.snapshot)
        self.longest_presence = _longest_presences(
            self.snapshot, self.presence_rules, self.slots_by_day
        )
        self.deficit_teachers = (
            _deficit_teachers(
                self.snapshot,
                self.periods,
                self.presence_rules,
                self.longest_presence,
                self.teacher_remaining,
            )
            if self.allow_partial and self.presence_rules
            else frozenset()
        )
        self.periods_by_date: dict[date, list[Period]] = defaultdict(list)
        for day_period in self.canonical:
            self.periods_by_date[day_period.school_date].append(day_period)
        self.assignments_by_teacher: dict[int, list[Assignment]] = defaultdict(list)
        for row in self.snapshot.assignments:
            self.assignments_by_teacher[row.teacher_id].append(row)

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
        for class_id in assignment.class_ids:
            slot_key = (
                class_id,
                period.school_date.weekday(),
                period.start_local,
                period.end_local,
            )
            self.weekly_pattern.setdefault(slot_key, (assignment.assignment_id, room))
            if self.weights is not None:
                self.weekly_history.record(
                    class_id,
                    period.school_date,
                    period.start_local,
                    period.end_local,
                    assignment.assignment_id,
                )
        if self.class_gate is not None:
            self.class_gate.add(assignment.class_ids, period)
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

    def teaching_cap(self, teacher_id: int, period: Period) -> int | None:
        week = iso_week_of(period.school_date)
        key = (teacher_id, week)
        if key not in self._weekly_cap_cache:
            self._weekly_cap_cache[key] = self.snapshot.weekly_teaching_cap(teacher_id, *week)
        return self._weekly_cap_cache[key]

    def ready(self, identity: int, period: Period) -> bool:
        """All predecessor units are finished before the period (WBS 3.3.2)."""
        return _predecessors_ready(
            self.predecessors, self.remaining, self.last_end, identity, period
        )

    def place(self, assignment: Assignment, period: Period, room: int) -> bool:
        """Book one lesson and its module slices; False when no module credit is left."""
        identity = assignment.assignment_id
        credit = min(self.remaining[identity], period.duration_minutes)
        self.ranks[identity] += 1
        lesson_id = allocate_lesson_identity(identity, self.ranks[identity], self.used_ids)
        slices = []
        unallocated = credit
        while unallocated > 0:
            module_index = _next_module(assignment.modules, self.cursor[identity])
            if module_index is None:
                return False
            module = assignment.modules[module_index]
            offset = self.cursor[identity][module.module_id]
            take = min(unallocated, module.required_minutes - offset)
            slices.append(ModuleSlice(lesson_id, module.module_id, offset, take))
            self.cursor[identity][module.module_id] += take
            unallocated -= take
        self.lessons.append(
            ScheduledLesson(lesson_id, identity, period, room, credit, tuple(slices))
        )
        self.remaining[identity] -= credit
        self._ledger.place(assignment, credit)
        self._place_turn += 1
        for class_id in assignment.class_ids:
            self.class_remaining[class_id] -= credit
            self.class_last_placed[class_id] = self._place_turn
            self.started_classes.add(class_id)
        self.teacher_remaining[assignment.teacher_id] -= credit
        current_end = self.last_end.get(identity)
        if current_end is None or period.end_utc > current_end:
            self.last_end[identity] = period.end_utc
        self.occupy(assignment, period, room, assignment.teacher_id)
        return True

    def presence_complies(
        self,
        teacher_id: int,
        school_date: date,
        booked: Sequence[tuple[Period, int | None]],
    ) -> bool:
        """True when the teacher's day, with the booked placements, meets the presence rule."""
        key = ("teacher", teacher_id, school_date)
        placements = [*self.teacher_day_buildings[key], *booked]
        return _presence_day_complies(
            (*self.occupancy[key], *(_local_interval(period) for period, _building in booked)),
            self.protected_intervals[key],
            self.presence_rules[teacher_id],
            self.snapshot.lunch_rule,
            self.slots_by_day.get(school_date.weekday(), ()),
            self.snapshot.teacher_lunch_intervals(teacher_id, school_date),
            extra_occupied_options=travel_options_for_placements(self.snapshot, placements),
        )

    def open_rooms(
        self,
        assignment: Assignment,
        period: Period,
        pending: Mapping[tuple, list[Period]],
        planned: Sequence[tuple[Assignment, int]] = (),
        eligible_rooms: Iterable[int] | None = None,
    ) -> tuple[int, ...]:
        """Rooms where the assignment may teach the period, empty when a rule blocks it.

        ``pending`` and ``planned`` describe lessons tentatively booked by a presence
        run; the main loop passes none. Every hard check runs here, so both paths share it.
        """
        school_date = period.school_date
        if self.block_gate is not None and self.blocks_refuse(assignment, period, bool(pending)):
            self.held_back.add(assignment.assignment_id)
            return ()
        if self.subject_gate is not None:
            preview = [
                row
                for other, row, _room in (self.preview_booked if pending else ())
                if other.assignment_id == assignment.assignment_id
            ]
            if self.subject_gate.refuses(assignment, period, preview):
                self.held_back.add(assignment.assignment_id)
                return ()

        def booked(key: tuple) -> list[Period]:
            return [*self.busy[key], *pending.get(key, ())]

        teacher_key = ("teacher", assignment.teacher_id, school_date)
        class_keys = tuple(("class", class_id, school_date) for class_id in assignment.class_ids)
        if any(
            period.overlaps(occupied)
            for key in (teacher_key, *class_keys)
            for occupied in booked(key)
        ):
            return ()
        cap = self.teaching_cap(assignment.teacher_id, period)
        if cap is not None:
            week = iso_week_of(school_date)
            used = self._teacher_week_minutes[(assignment.teacher_id, week)]
            for key, rows in pending.items():
                if (
                    key[0] == "teacher"
                    and key[1] == assignment.teacher_id
                    and iso_week_of(key[2]) == week
                ):
                    used += sum(row.duration_minutes for row in rows)
            if used + period.duration_minutes > cap:
                return ()
        if self.teacher_weeks is not None and self.teacher_weeks.refusing(
            assignment.teacher_id,
            assignment.class_ids,
            school_date,
            period.duration_minutes,
            [
                (row.class_ids, later.school_date, later.duration_minutes)
                for row, later, _ in (self.preview_booked if pending else ())
            ],
        ):
            return ()
        gate = self.class_gate
        lunch_keys = class_keys
        if gate is not None:
            for class_id, key in zip(assignment.class_ids, class_keys, strict=True):
                if gate.refuses(
                    class_id,
                    period,
                    [_local_interval(occupied) for occupied in booked(key)],
                    _pending_week_minutes(pending, class_id, school_date),
                ):
                    return ()
            lunch_keys = tuple(key for key in class_keys if not gate.has_turns(key[1], school_date))
        lunch_rule = self.snapshot.lunch_rule
        if lunch_rule is not None and any(
            continuous_break_minutes(
                [*(_local_interval(occupied) for occupied in booked(key)), _local_interval(period)],
                lunch_rule,
            )
            < lunch_rule.minimum_minutes
            for key in lunch_keys
        ):
            return ()
        rooms = tuple(
            room
            for room in available_rooms(
                self.snapshot, assignment, period, eligible_rooms=eligible_rooms
            )
            if not any(
                period.overlaps(occupied) for occupied in booked(("room", room, school_date))
            )
        )
        if rooms:
            teacher_day = [*self.teacher_day_buildings[teacher_key]]
            if pending:
                teacher_day.extend(self.preview_buildings)
            allowed = []
            for room in rooms:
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
                allowed.append(room)
            rooms = tuple(allowed)
        if self.class_travel:
            rooms = tuple(
                room
                for room in rooms
                if classes_may_attend(
                    self.snapshot,
                    assignment,
                    period,
                    room,
                    self.teacher_day_buildings,
                    self.preview_booked if pending else (),
                )
            )
        preference_avoided = (
            self.weights is None
            or (
                self.weights.teacher_preferences > 0
                and any(
                    row.overlaps(period)
                    for row in self.snapshot.soft_unavailable_on(
                        UnavailableResource.TEACHER, assignment.teacher_id, period.school_date
                    )
                )
            )
            or (
                self.weights is not None
                and self.weights.class_preferences > 0
                and any(
                    row.overlaps(period)
                    for class_id in assignment.class_ids
                    for row in self.snapshot.soft_unavailable_on(
                        UnavailableResource.CLASS, class_id, period.school_date
                    )
                )
            )
        )
        if not rooms or (
            self.strict
            and preference_avoided
            and not self.pin_wanted(assignment, period)
            and not self._ledger.allows(assignment, period, planned, evitar_kinds=self.evitar_kinds)
        ):
            return ()
        return rooms

    def blocks_refuse(self, assignment: Assignment, period: Period, previewing: bool) -> bool:
        identity = assignment.assignment_id
        if self.hold_order and self.block_gate.waits(
            identity, period, self.remaining, self.last_eligible
        ):
            return True
        pending = [
            row
            for other, row, _ in (self.preview_booked if previewing else ())
            if other.assignment_id == identity
        ]
        return self.block_gate.refuses(assignment, period, pending)

    def plan_presence_run(self, assignment: Assignment, period: Period, room: int, length: int = 1):
        """Preview later lessons without committing resources or curricular credit."""
        teacher_id = assignment.teacher_id
        school_date = period.school_date
        self.start_preview()
        self.add_preview((assignment, period, room), teacher_id)
        for later in self.periods_by_date[school_date]:
            if later.start_utc <= period.start_utc:
                continue
            if len(self.preview_booked) < length:
                if later not in self.eligible_by_assignment[assignment.assignment_id]:
                    continue
                if not self.block_gate.follows(assignment, self.preview_booked[-1][1], later):
                    return None
                rooms = self.open_rooms(
                    assignment, later, self.preview_pending, self.preview_planned
                )
                if not rooms:
                    return None
                self.add_preview((assignment, later, rooms[0]), teacher_id)
            else:
                choice = self.next_presence_lesson(teacher_id, later)
                if choice is None:
                    continue
                self.add_preview((choice[0], later, choice[1]), teacher_id)
            if len(self.preview_booked) >= length and (
                teacher_id not in self.presence_rules
                or self.preview_complete(teacher_id, school_date)
            ):
                return self.preview_booked
        return None

    def start_preview(self) -> None:
        self.preview_booked = []
        self.preview_pending = defaultdict(list)
        self.preview_planned = []
        self.preview_buildings = []
        self.preview_credited = defaultdict(int)

    # The pin desk (``pin_booking``): pins are previewed, then placed.

    def start_pins(self) -> None:
        self.start_preview()

    def holds_pin(self, assignment_id: int, period: Period) -> bool:
        interval = _local_interval(period)
        day = period.school_date
        return interval in self.assignment_occupancy.get((assignment_id, day), ()) or any(
            row.assignment_id == assignment_id
            and booked.school_date == day
            and _local_interval(booked) == interval
            for row, booked, _room in self.preview_booked
        )

    def try_pin(self, assignment_id: int, period: Period) -> bool:
        assignment = self.assignments[assignment_id]
        if self.remaining[assignment_id] - self.preview_credited[assignment_id] <= 0:
            return False
        target = self.pin_slot(assignment_id, period)
        if (
            target is None
            or not self.ready(assignment_id, target)
            or (
                self.block_gate is not None
                and any(
                    self.remaining[row] for row in self.block_gate.earlier.get(assignment_id, ())
                )
            )
            or not self.admits_class_days(assignment, target, self.preview_pending)
        ):
            return False
        rooms = self.open_rooms(assignment, target, self.preview_pending, self.preview_planned)
        if not rooms:
            return False
        home = {self.home_rooms.get(class_id) for class_id in assignment.class_ids}
        room = min(rooms, key=lambda row: (row not in home, self.room_pressure[row], row))
        self.add_preview((assignment, target, room), assignment.teacher_id)
        return True

    def pin_slot(self, assignment_id: int, period: Period) -> Period | None:
        """The eligible period of the assignment at the time the pin asks for."""
        slots = self.pin_slots.get(assignment_id)
        if slots is None:
            slots = self.pin_slots[assignment_id] = {
                (row.school_date, row.start_local, row.end_local): row
                for row in self.eligible_by_assignment.get(assignment_id, ())
            }
        return slots.get((period.school_date, period.start_local, period.end_local))

    def undo_pins(self, count: int) -> None:
        if not count:
            return
        rows = self.preview_booked[:-count]
        self.start_preview()
        for row in rows:
            self.add_preview(row, row[0].teacher_id)

    def keep_pins(self, teacher_id: int, day: date) -> None:
        if self.preview_booked and (
            teacher_id not in self.presence_rules or self.preview_complete(teacher_id, day)
        ):
            for row in sorted(self.preview_booked, key=lambda item: item[1].start_utc):
                self.place(*row)
        self.start_preview()

    def book_pins_ahead(self) -> None:
        """The pins go first; the ledger then counts their periods as taken."""
        if not self.book_ahead or not open_pins(self.snapshot):
            return
        self.start_preview()
        book_pins(self.snapshot, self)
        for row in self.lessons:
            self.ahead[row.period.school_date].update(self.assignments[row.assignment_id].class_ids)
        if self.lessons:
            self._ledger = AvailabilityLedger.build(
                self.snapshot,
                self.eligible_by_assignment,
                self.remaining,
                occupied=(
                    (self.assignments[row.assignment_id], row.period) for row in self.lessons
                ),
            )

    def pin_wanted(self, assignment: Assignment, period: Period) -> bool:
        return pin_wants(self.snapshot, self.assignment_occupancy, assignment.assignment_id, period)

    def add_preview(self, row, teacher_id):
        self.preview_booked.append(row)
        assignment, period, room = row
        identity = assignment.assignment_id
        credit = min(
            self.remaining[identity] - self.preview_credited[identity], period.duration_minutes
        )
        self.preview_credited[identity] += credit
        self.preview_planned.append((assignment, credit))
        self.preview_buildings.append(
            (period, option_building(self.snapshot, assignment, room, period))
        )
        for key in _resource_keys(
            assignment, room, teacher_id, period.school_date, self.snapshot.shared_room_ids
        ):
            self.preview_pending[key].append(period)

    def preview_complete(self, teacher_id, school_date):
        left = self.teacher_remaining[teacher_id] - sum(self.preview_credited.values())
        booked = [
            (period, option_building(self.snapshot, assignment, room, period))
            for assignment, period, room in self.preview_booked
        ]
        return self.presence_complies(teacher_id, school_date, booked) and self.left_fits(
            teacher_id, left
        )

    def left_fits(self, teacher_id: int, left: int) -> bool:
        """Minutes left must still split into valid presences, unless the teacher is in deficit."""
        return teacher_id in self.deficit_teachers or _presence_left_fits(
            left, self.presence_rules[teacher_id], self.longest_presence[teacher_id]
        )

    def next_presence_lesson(self, teacher_id, later):
        previous = self.preview_booked[-1][0].assignment_id
        candidates = sorted(
            (
                row
                for row in self.assignments_by_teacher[teacher_id]
                if self.remaining[row.assignment_id] - self.preview_credited[row.assignment_id] > 0
                and later in self.eligible_by_assignment.get(row.assignment_id, ())
            ),
            key=lambda row: (
                row.assignment_id != previous,
                -(self.remaining[row.assignment_id] - self.preview_credited[row.assignment_id]),
                row.assignment_id,
            ),
        )
        for row in candidates:
            if not self.ready(row.assignment_id, later):
                continue
            if not self.admits_class_days(row, later, self.preview_pending):
                continue
            rooms = self.open_rooms(row, later, self.preview_pending, self.preview_planned)
            if rooms:
                return row, min(rooms, key=lambda room: (self.room_pressure[room], room))
        return None

    @property
    def may_leave_unplaced(self) -> bool:
        return self.allow_partial or self.keep_partial

    @property
    def enforces_class_days(self) -> bool:
        """Whether the pass refuses a lesson that gives a class a second gap hour.

        Only the fill pass of a caller that wants a complete year puts the hours first.
        """
        return self.weights is not None and (self.may_leave_unplaced or not self.fill)

    def admits_class_days(
        self,
        assignment: Assignment,
        period: Period,
        pending: Mapping[tuple, Sequence[Period]] | None = None,
    ) -> bool:
        """Owner rule: no weighted lesson adds a second gap hour to a class day."""
        if not self.enforces_class_days:
            return True
        occupancy = self.occupancy
        if pending:
            occupancy = defaultdict(list, self.occupancy)
            for key, rows in pending.items():
                if key[0] == "class":
                    occupancy[key] = [
                        *occupancy[key],
                        *(_local_interval(row) for row in rows),
                    ]
        return not class_day_gap_refused(
            occupancy,
            assignment,
            period,
            self.slots_by_day.get(period.school_date.weekday(), ()),
            self.snapshot.lunch_rule,
        )

    def presence_run(
        self, assignment: Assignment, period: Period, room: int
    ) -> list[tuple[Assignment, Period, int]] | None:
        """The lessons that book this option, or None when a presence rule forbids it.

        A lesson that leaves its day short of the presence minimum is booked only with
        the later run that completes it. Extending a compliant presence must not strand
        minutes that no split into valid presences could ever teach.
        """
        teacher_id = assignment.teacher_id
        if self.block_gate and self.block_gate.asks_whole_blocks(assignment.assignment_id):
            length = self.block_gate.length(
                assignment, period, self.remaining[assignment.assignment_id]
            )
            if length is None:
                self.held_back.add(assignment.assignment_id)
                return None
            if length > 1:
                run = self.plan_presence_run(assignment, period, room, length)
                if run is None:
                    self.held_back.add(assignment.assignment_id)
                return run
        if teacher_id not in self.presence_rules:
            return [(assignment, period, room)]
        building = option_building(self.snapshot, assignment, room, period)
        if not self.presence_complies(teacher_id, period.school_date, [(period, building)]):
            return self.plan_presence_run(assignment, period, room)
        credit = min(self.remaining[assignment.assignment_id], period.duration_minutes)
        left = self.teacher_remaining[teacher_id] - credit
        if not self.left_fits(teacher_id, left):
            return None
        return [(assignment, period, room)]

    def run(self) -> tuple[CandidateSchedule | None, int, bool]:
        if not self.prepare_options():
            return None, 0, False
        self.initialize_presence()
        self.book_pins_ahead()
        self.pace_watch = PaceWatch() if self.weights is not None and self.strict else None
        stages = self.block_gate.stages() if self.block_gate else ((False, False),)
        self.walk_options = self.options_by_period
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
                    and not self.presence_rules
                    and any(left and i not in pending for i, left in self.remaining.items())
                ):
                    break
                self.walk_options = self.options_of(pending)
                periods = [row for row in self.canonical if row in self.walk_options]
            if self.block_gate:
                self.block_gate.start_walk(strict_blocks, last=stage == len(stages) - 1)
            for period, served in walk_steps(periods, self.ahead):
                # An earlier walk leaves hours for the next one, which starts over.
                # Capacity and pace are read forwards only, not on the way back.
                stop, paced_out = (
                    self.stop_before_period(period, hopeless or stage == len(stages) - 1)
                    if served is None
                    else (_interrupted(self.deadline, self.should_cancel), False)
                )
                if stop and stage and self.keep_partial and self.out_of_time():
                    break
                if stop:
                    return None, self._ledger.refused, paced_out
                options = self.period_options(period, served)
                if options is None:
                    continue
                if not self.place_period(period, *options):
                    return None, self._ledger.refused, False
                if not any(self.remaining.values()):
                    break
            if not any(self.remaining.values()):
                break
        self.hold_order = False
        # The walks so far are a plan: a late deadline returns it rather than nothing.
        late = stage > 0 and self.keep_partial and self.out_of_time()
        self.allow_partial = self.allow_partial or late
        return self.build_candidate(late=late)

    def options_of(self, pending: set[int]) -> dict[Period, list[Assignment]]:
        options: dict[Period, list[Assignment]] = defaultdict(list)
        for identity, assignment in self.assignments.items():
            if identity in pending:
                for period in self.eligible_by_assignment[identity]:
                    options[period].append(assignment)
        return options

    def out_of_time(self) -> bool:
        """The deadline passed; a cancelled run keeps nothing."""
        cancelled = self.should_cancel is not None and self.should_cancel()
        return not cancelled and _interrupted(self.deadline, self.should_cancel)

    def stop_before_period(self, period, may_give_up: bool = True):
        if _interrupted(self.deadline, self.should_cancel):
            return True, False
        if self.allow_partial or not may_give_up:
            return False, False
        if _gives_up(self._ledger, period, strict=self.strict):
            return True, False
        if self.pace_watch is not None and self.pace_watch.gives_up(self._ledger, period):
            return True, True
        return False, False

    def build_unplaced(self) -> tuple[UnplacedModule, ...]:
        entries = []
        for assignment in self.snapshot.assignments:
            identity = assignment.assignment_id
            for module in sorted(assignment.modules, key=lambda row: (row.sequence, row.module_id)):
                left = module.required_minutes - self.cursor[identity][module.module_id]
                if left > 0:
                    entries.append(UnplacedModule(identity, module.module_id, left))
        return tuple(entries)

    def build_candidate(self, *, late: bool = False):
        has_remaining = any(self.remaining.values())
        if self.allow_partial and not late and _interrupted(self.deadline, self.should_cancel):
            return None, self._ledger.refused, False
        if has_remaining and not self.allow_partial:
            return None, self._ledger.refused, False
        if self.block_gate or self.ahead:
            self.restore_module_order()
        lessons = (*self.snapshot.protected_lessons, *self.lessons)
        candidate = repair_class_days(
            self.snapshot,
            self.periods,
            CandidateSchedule(lessons, unplaced=self.build_unplaced()),
            deadline=self.deadline,
            should_cancel=self.should_cancel,
            weights=self.weights,
            strict=self.strict,
            fill=self.fill,
            may_leave_unplaced=self.may_leave_unplaced,
        )
        if candidate.unplaced and not self.allow_partial:
            return None, self._ledger.refused, False
        if candidate.unplaced and not candidate.lessons:
            return None, self._ledger.refused, False
        valid = validate_candidate(self.snapshot, candidate).valid
        return (candidate if valid else None), self._ledger.refused, False

    def restore_module_order(self) -> None:
        """Pins and later block walks book out of date order: the modules follow the dates."""
        booked: dict[int, list[ScheduledLesson]] = defaultdict(list)
        for lesson in self.lessons:
            booked[lesson.assignment_id].append(lesson)
        slices: dict[int, list[ModuleSlice]] = defaultdict(list)
        for identity, lessons in booked.items():
            for row in project_module_slices(
                self.assignments[identity].modules,
                completed_minutes=_module_completed(self.snapshot, identity),
                lessons=tuple(
                    FutureLesson(
                        lesson.lesson_id,
                        lesson.period.school_date,
                        lesson.period.start_local.hour * 60 + lesson.period.start_local.minute,
                        lesson.period.duration_minutes,
                        lesson.credit_minutes,
                    )
                    for lesson in lessons
                ),
                require_complete=False,
            ):
                slices[row.lesson_id].append(row)
        self.lessons = [
            replace(lesson, slices=tuple(slices[lesson.lesson_id])) for lesson in self.lessons
        ]

    def wants(self, assignment, period) -> bool:
        """A pin or a teacher week minimum goes first, as an order only (W11)."""
        return self.pin_wanted(assignment, period) or (
            self.teacher_weeks is not None
            and self.teacher_weeks.wants(
                assignment.teacher_id, assignment.class_ids, period.school_date
            )
        )

    def rooms_for_option(self, assignment, period, signature, eligible_rooms=None):
        preferred = self.weekly_preferred(assignment, signature)
        preferred_room = (
            preferred[1]
            if preferred is not None and preferred[0] == assignment.assignment_id
            else None
        )
        return tuple(
            sorted(
                self.open_rooms(assignment, period, {}, (), eligible_rooms),
                key=lambda room: (room != preferred_room, self.room_pressure[room], room),
            )
        )

    def period_options(self, period, served=None):
        active = [
            row
            for row in self.walk_options[period]
            if self.remaining[row.assignment_id] > 0
            and self.ready(row.assignment_id, period)
            and (served is None or not served.isdisjoint(row.class_ids))
        ]
        if not active:
            return None
        preceding_end = self.preceding_end(period)
        signature = (period.school_date.weekday(), period.start_local, period.end_local)
        options = []
        scores = {} if self.weights is not None else None
        for assignment in sorted(
            active, key=lambda row: self.priority(row, period, preceding_end, signature)
        ):
            if not self.admits_class_days(assignment, period):
                continue
            eligible = rooms_for(self.snapshot, assignment, period)
            rooms = self.rooms_for_option(assignment, period, signature, eligible)
            if not rooms or self.presence_run(assignment, period, rooms[0]) is None:
                continue
            if self.weights is None:
                options.append((assignment, rooms))
                continue
            admitted = self.weighted_rooms(
                assignment, period, rooms, scores, eligible_rooms=eligible
            )
            if admitted:
                options.append((assignment, admitted))
        if scores is not None:
            self.sort_weighted_options(options, scores)
        if self.teacher_weeks is not None or pins_at(self.snapshot, period):
            options.sort(key=lambda row: not self.wants(row[0], period))
        options = give_way_to_later_lessons(
            self.snapshot,
            self.class_turns,
            options,
            period,
            scores=scores,
            wants=self.wants,
            day_periods=self.periods_by_date[period.school_date],
            eligible_at=lambda later: self.walk_options.get(later, ()),
            rooms_at=self.later_rooms,
            left=self.remaining,
            day_buildings=self.teacher_day_buildings,
        )
        return options, scores

    def later_rooms(self, assignment: Assignment, period: Period) -> tuple[int, ...]:
        """Rooms where the pass would teach a later period now, leaving no trace in it."""
        if (
            self.remaining[assignment.assignment_id] <= 0
            or not self.ready(assignment.assignment_id, period)
            or not self.admits_class_days(assignment, period)
        ):
            return ()
        with leaving_no_trace(self):
            eligible = rooms_for(self.snapshot, assignment, period)
            rooms = self.rooms_for_option(
                assignment,
                period,
                (period.school_date.weekday(), period.start_local, period.end_local),
                eligible,
            )
            if rooms and self.presence_run(assignment, period, rooms[0]) is None:
                rooms = ()
            if rooms and self.weights is not None:
                rooms = self.weighted_rooms(
                    assignment, period, rooms, {}, eligible_rooms=eligible
                )
        return rooms

    def place_period(self, period, options, scores):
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
            if self.subject_gate is not None and self.subject_gate.refuses(assignment, period):
                self.held_back.add(assignment.assignment_id)
                continue
            run = self.presence_run(assignment, period, room)
            if run is None:
                continue
            for run_assignment, run_period, run_room in run:
                if not self.place(run_assignment, run_period, run_room):
                    return False
        return True

    def weekly_preferred(self, assignment: Assignment, current_signature: tuple):
        for class_id in assignment.class_ids:
            preferred = self.weekly_pattern.get((class_id, *current_signature))
            if preferred is not None:
                return preferred
        return None

    def priority(self, assignment, current_period, previous_end, current_signature):
        identity = assignment.assignment_id
        preferred = self.weekly_preferred(assignment, current_signature)
        repeats = preferred is not None and preferred[0] == identity
        continues = _continues_open_presence(
            self.slots_by_day,
            self.occupancy,
            assignment.teacher_id,
            current_period,
            self.presence_rules,
        )
        adjacent = sum(
            any(
                end == previous_end
                for _start, end in self.occupancy[(kind, resource, current_period.school_date)]
            )
            for kind, resource in (
                *(("class", class_id) for class_id in assignment.class_ids),
                ("teacher", assignment.teacher_id),
            )
        )
        if self.allow_partial:
            return (
                self._ledger.priority(assignment, current_period),
                self._ledger.unfavorable(
                    assignment, current_period, evitar_kinds=self.evitar_kinds
                ),
                *_fairness_key(
                    assignment, self.class_remaining, self.class_initial, self.class_last_placed
                ),
                not continues,
                -adjacent,
                -self.teacher_remaining[assignment.teacher_id],
                -sum(self.class_remaining[class_id] for class_id in assignment.class_ids),
                len(self.room_domain.get(identity, assignment.eligible_room_ids)),
                identity,
            )
        return (
            self._ledger.priority(assignment, current_period),
            self._ledger.unfavorable(assignment, current_period, evitar_kinds=self.evitar_kinds),
            any(class_id in self.started_classes for class_id in assignment.class_ids),
            self.initial_remaining[identity] != self.remaining[identity],
            Fraction(
                self.required[identity]
                - self.remaining[identity]
                - (
                    min(self.remaining[identity], current_period.duration_minutes) if repeats else 0
                ),
                self.required[identity],
            ),
            not continues,
            -adjacent,
            preferred is None,
            not repeats,
            -self.teacher_remaining[assignment.teacher_id],
            -sum(self.class_remaining[class_id] for class_id in assignment.class_ids),
            len(self.room_domain.get(identity, assignment.eligible_room_ids)),
            identity,
        )

    def weighted_rooms(self, assignment, period, rooms, scores, eligible_rooms=None):
        """Admit rooms using necessity, scarcity, school values and pass policy."""
        identity = assignment.assignment_id
        necessary = self.wants(assignment, period) or self._ledger.is_necessary(
            assignment, period, evitar_kinds=self.evitar_kinds
        )
        urgency = self._ledger.urgency(assignment, period)
        allowed_rooms = []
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
            counts_teacher_single_lessons=assignment.teacher_id not in self.presence_rules,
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
                allowed_rooms.append(room)
                scores[(identity, room)] = (necessary, value, urgency)
        return tuple(allowed_rooms)

    def sort_weighted_options(self, options, scores):
        def _weighted_key(row):
            best = max(
                (
                    int(scores[(row[0].assignment_id, room)][0]),
                    -scores[(row[0].assignment_id, room)][2]
                    if scores[(row[0].assignment_id, room)][0]
                    else 0,
                    scores[(row[0].assignment_id, room)][1],
                )
                for room in row[1]
            )
            return tuple(-value for value in best)

        if self.allow_partial:
            options.sort(
                key=lambda row: (
                    *_fairness_key(
                        row[0], self.class_remaining, self.class_initial, self.class_last_placed
                    ),
                    *_weighted_key(row),
                )
            )
            return
        options.sort(key=_weighted_key)


def _pending_week_minutes(
    pending: Mapping[tuple, list[Period]], class_id: int, school_date: date
) -> int:
    """The class minutes of a tentative presence run in the ISO week of ``school_date``."""
    if not pending:
        return 0
    week = iso_week_of(school_date)
    return sum(
        period.duration_minutes
        for key, rows in pending.items()
        if key[0] == "class" and key[1] == class_id and iso_week_of(key[2]) == week
        for period in rows
    )


def _construct_pass(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    *,
    deadline: float | None,
    should_cancel: Callable[[], bool] | None,
    weekly_reference: CandidateSchedule | None,
    weights: PriorityWeights | None,
    strict: bool,
    fill: bool = False,
    allow_partial: bool = False,
    keep_partial: bool = False,
    book_ahead: bool = True,
) -> tuple[CandidateSchedule | None, int, bool]:
    """One construction pass.

    Returns the plan, the options the Evitar filter refused, and whether the weekly pace
    check stopped the pass (SCHEDULE_PRIORITIES T07).
    """
    construction = _ConstructionPass(
        snapshot,
        periods,
        deadline=deadline,
        should_cancel=should_cancel,
        weekly_reference=weekly_reference,
        weights=weights,
        strict=strict,
        fill=fill,
        allow_partial=allow_partial,
    )
    construction.keep_partial = keep_partial
    construction.book_ahead = book_ahead
    return construction.run()
