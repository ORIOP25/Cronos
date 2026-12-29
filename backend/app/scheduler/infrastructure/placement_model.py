"""CP-SAT detailed placement, room matching and initial-quality stages.

The horizon is solved one school week at a time (a single scope when no quota
distribution is supplied). Windows are independent once the distribution fixes
the per-week counts, so a window can be reopened or reused without refreezing
the whole year.

Quality is optimized in lexicographic stages. The completion vector is
minimized through its threshold counts, from the latest day to the earliest,
for every class in scope; the resulting counts are frozen before any subordinate
objective runs, so a gap, preference or room improvement can never degrade a
completion day. A stage value is fixed heuristically when the solver does not
prove it, and the evidence marks the contiguous certified prefix.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from itertools import combinations, pairwise
from time import monotonic
from typing import Any

from ortools.sat.python import cp_model

from app.scheduler.domain.block_shape import adjacent, shifts_apart
from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    DayGrid,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    UnavailableResource,
    allocate_lesson_identity,
)
from app.scheduler.domain.candidate_validation import (
    block_day,
    class_day_shape,
    concentration_pairs,
    local_interval,
    validate_candidate,
)
from app.scheduler.domain.capacity import (
    available_rooms,
    canonical_periods,
    eligible_periods,
    residual_minutes,
)
from app.scheduler.domain.pins import open_pins
from app.scheduler.domain.priorities import PRIORITY_MULTIPLIERS, UNIT_COSTS
from app.scheduler.domain.priority_metrics import _run_slots
from app.scheduler.domain.projection import (
    FutureLesson,
    project_module_slices,
    residual_module_ranges,
)
from app.scheduler.domain.quality import (
    SearchEvidence,
    StageEvidence,
    measure_initial_quality,
)
from app.scheduler.domain.role_capacity import (
    DEFAULT_ROLE_MARGIN_PERCENT,
    DEFAULT_ROLE_WEEKS_PER_YEAR,
    iso_week_of,
)
from app.scheduler.domain.rule_primitives import ModuleHold
from app.scheduler.domain.subject_gate import given_on
from app.scheduler.domain.teacher_limits import TeacherWeeks
from app.scheduler.domain.teacher_presence import break_minutes_in, lunch_options
from app.scheduler.domain.travel import (
    class_travel_applies,
    class_travel_forbids,
    lesson_building,
    option_building,
    rooms_in_current_building,
)
from app.scheduler.infrastructure import diagnostics
from app.scheduler.infrastructure.annual_model import (
    QuotaDistribution,
    week_index,
)
from app.scheduler.infrastructure.class_day_repair import repair_class_days
from app.scheduler.infrastructure.class_hour_gate import ClassHourGate
from app.scheduler.infrastructure.class_hour_model import (
    add_day_rules,
    add_week_caps,
    max_week_minutes,
)
from app.scheduler.infrastructure.solver_cancellation import solve_with_cancellation

STATUS_COMPLETE = "COMPLETE"
# Valid, but the repair of class days left hours without a place.
STATUS_PARTIAL = "PARTIAL"
STATUS_INFEASIBLE = "INFEASIBLE"
STATUS_INCONCLUSIVE = "INCONCLUSIVE"
STATUS_FAILED = "FAILED"
STATUS_CANCELLED = "CANCELLED"

STAGE_THRESHOLD = "COMPLETION_THRESHOLD"
STAGE_ROOM_DISRUPTION = "RECOVERY_ROOM_DISRUPTION"
STAGE_BLOCK_SIZE = "BLOCK_SIZE"
STAGE_TEACHER_MINIMUM = "TEACHER_MINIMUM"
STAGE_TEACHER_GAPS = "TEACHER_GAP_MINUTES"
STAGE_CLASS_GAPS = "CLASS_GAP_MINUTES"
STAGE_PREFERENCES = "PREFERENCE_COST_MINUTES"
STAGE_SUBJECT_TOGETHER = "SUBJECT_TOGETHER_PENALTY"
STAGE_ROOM_CHANGES = "ROOM_CHANGE_COST"

OBJECTIVE_SCOPE_CONDITIONAL = "CONDITIONAL_ON_QUOTA_DISTRIBUTION"
OBJECTIVE_SCOPE_UNRESTRICTED = "UNRESTRICTED_EXACT_MODEL"
PROVEN_SCOPE = OBJECTIVE_SCOPE_UNRESTRICTED

STOP_OPTIMAL = "OPTIMAL_CONDITIONAL"
STOP_FEASIBLE = "FEASIBLE"
STOP_SAFETY = "SAFETY_LIMIT"

MIN_STAGE_SECONDS = 0.05
# ponytail: production 2026-10-17 OOM-killed a 3.96 M-variable model at 8 GB. With
# the linear final-lesson rule, the 48-class typology (one search worker, 120 s)
# peaked at 3.2 GB for 0.74 M variables and 5.8 GB for 1.44 M, and
# _estimated_variables stayed within 1% of the built total. Production runs two
# search workers, so ~1 M keeps headroom. Upgrade path: measure peak memory per
# variable on the worker and derive this cap from the container memory limit.
MAX_PLACEMENT_VARIABLES = 1_000_000

_COMPONENT_ORDER = {
    STAGE_THRESHOLD: 0,
    STAGE_ROOM_DISRUPTION: 1,
    STAGE_BLOCK_SIZE: 2,
    STAGE_TEACHER_MINIMUM: 3,
    STAGE_TEACHER_GAPS: 4,
    STAGE_CLASS_GAPS: 5,
    STAGE_PREFERENCES: 6,
    STAGE_SUBJECT_TOGETHER: 7,
    STAGE_ROOM_CHANGES: 8,
}


class NoEligiblePeriodsError(RuntimeError):
    """An assignment with residual demand has no eligible placement fact."""


@dataclass(frozen=True)
class PlacementOutcome:
    status: str
    candidate: CandidateSchedule | None
    objective_days: int | None
    wall_time_seconds: float
    proven_scope: str
    statistics: Mapping[str, int]
    evidence: SearchEvidence | None = None
    message: str = ""


@dataclass(frozen=True)
class _AssignmentScope:
    assignment: Assignment
    periods: tuple[Period, ...]
    groups: tuple[tuple[int, int], ...] | None
    credit_target: int
    waste_target: int | None
    final_periods: tuple[Period, ...]
    last_window: bool
    prior_credit: int = 0


@dataclass(frozen=True)
class _WindowScope:
    week: int | None
    periods: tuple[Period, ...]
    assignments: Mapping[int, _AssignmentScope]
    completing_classes: tuple[int, ...]
    protected_days: Mapping[int, int]


@dataclass
class _ScopeState:
    model: cp_model.CpModel
    snapshot: PlanningSnapshot
    scope: _WindowScope
    x: dict[tuple[int, Period], Any] = field(default_factory=dict)
    last: dict[tuple[int, Period], Any] = field(default_factory=dict)
    waste: dict[tuple[int, Period], Any] = field(default_factory=dict)
    room_choice: dict[tuple[int, Period, int], Any] = field(default_factory=dict)
    rooms_of: dict[tuple[int, Period], tuple[int, ...]] = field(default_factory=dict)
    assignment_by_id: dict[int, Assignment] = field(default_factory=dict)
    slots_by_day: dict[int, tuple[GridSlot, ...]] = field(default_factory=dict)
    position_of: dict[Period, int] = field(default_factory=dict)
    days: dict[int, Any] = field(default_factory=dict)
    threshold_counts: dict[int, Any] = field(default_factory=dict)
    minimum_shortfalls: list[Any] = field(default_factory=list)
    # Starts of blocks shorter than the requested size.
    short_blocks: list[Any] = field(default_factory=list)


@dataclass(frozen=True)
class _StageRecord:
    stage: str
    value: int
    proven: bool
    window: int | None
    threshold: int | None = None
    reused: bool = False


@dataclass(frozen=True)
class _CachedWindow:
    selections: Mapping[int, tuple]
    records: tuple[_StageRecord, ...]
    room_continuity: bool = False


def _scope_cache_key(scope: _WindowScope, salt: str = "") -> tuple:
    """Identity of one window subproblem, including everything that conditions it.

    The salt binds the cache to the published baseline, protected facts and
    editable frontier, so a proven window is never reused under changed inputs.
    """
    assignments = tuple(
        (
            assignment_id,
            tuple((period.start_utc, period.end_utc) for period in row.periods),
            row.groups,
            row.credit_target,
            row.waste_target,
            tuple((period.start_utc, period.end_utc) for period in row.final_periods),
            row.last_window,
            row.prior_credit,
        )
        for assignment_id, row in sorted(scope.assignments.items())
    )
    return (
        salt,
        scope.week,
        assignments,
        tuple(scope.completing_classes),
        tuple(sorted(scope.protected_days.items())),
    )


def _lunch_cache_salt(snapshot: PlanningSnapshot, salt: str) -> str:
    """Bind cached windows to the lunch rule and every presence rule.

    Both constrain the same windows, so a changed rule must change the key.
    """
    result = salt
    if snapshot.school_rules is not None:
        result = f"{result}|school_rules:{snapshot.school_rules.cache_text()}"
    lunch = snapshot.lunch_rule
    if lunch is not None:
        result = (
            f"{result}|lunch:{lunch.window_start_minutes}-{lunch.window_end_minutes}"
            f":{lunch.minimum_minutes}"
        )
    if snapshot.teacher_presence:
        rules = ",".join(
            f"{row.teacher_id}:{int(row.lunch_required)}:{row.minimum_minutes}:{row.max_gap_minutes}"
            for row in snapshot.teacher_presence
        )
        result = f"{result}|presence:{rules}"
    if snapshot.teacher_lunch_days:
        days = ",".join(f"{teacher}:{day}" for teacher, day in sorted(snapshot.teacher_lunch_days))
        result = f"{result}|teacher_lunch:{days}"
    if snapshot.teacher_lunch_blocks:
        blocks = ",".join(
            f"{row.resource_id}:{row.period.school_date.isoformat()}:"
            f"{row.period.start_local.strftime('%H:%M')}-"
            f"{row.period.end_local.strftime('%H:%M')}"
            for row in sorted(
                snapshot.teacher_lunch_blocks,
                key=lambda row: (
                    row.resource_id,
                    row.period.school_date,
                    row.period.start_local,
                    row.period.end_local,
                ),
            )
        )
        result = f"{result}|teacher_lunch_blocks:{blocks}"
    if (
        snapshot.class_building_ids
        or snapshot.class_building_days
        or snapshot.room_building
        or snapshot.building_grid
    ):
        building_days = tuple(
            sorted(
                (
                    row.class_id,
                    row.weekday,
                    row.building_id,
                    row.valid_from.isoformat() if row.valid_from is not None else "",
                    row.valid_until.isoformat() if row.valid_until is not None else "",
                )
                for row in snapshot.class_building_days
            )
        )
        result = (
            f"{result}|buildings:{sorted(snapshot.class_building_ids.items())}"
            f":{sorted(snapshot.room_building.items())}:{sorted(snapshot.building_grid.items())}"
            f":{building_days}:{snapshot.travel_minutes}"
        )
    if (
        snapshot.teacher_roles
        or snapshot.protected_role_slots
        or snapshot.teacher_meetings
        or snapshot.role_weeks_per_year != DEFAULT_ROLE_WEEKS_PER_YEAR
        or snapshot.role_margin_percent != DEFAULT_ROLE_MARGIN_PERCENT
    ):
        roles = tuple(
            sorted(
                (row.teacher_id, row.role_type_id, row.annual_minutes, row.protected)
                for row in snapshot.teacher_roles
            )
        )
        slots = tuple(
            sorted(
                (
                    row.teacher_id,
                    row.weekday,
                    row.start_local.strftime("%H:%M"),
                    row.end_local.strftime("%H:%M"),
                    row.week,
                    "" if row.alternation_start is None else row.alternation_start.isoformat(),
                )
                for row in snapshot.protected_role_slots
            )
        )
        meetings = tuple(
            sorted(
                (
                    row.teacher_id,
                    row.school_date.isoformat(),
                    row.start_local.strftime("%H:%M"),
                    row.end_local.strftime("%H:%M"),
                    row.role_type_id or 0,
                )
                for row in snapshot.teacher_meetings
            )
        )
        result = (
            f"{result}|roles:{snapshot.role_weeks_per_year}:{snapshot.role_margin_percent}"
            f":{roles}:{slots}:{meetings}"
        )
    if snapshot.priority_weights is not None and snapshot.priority_weights.subject_together > 0:
        result = f"{result}|subject_together:{snapshot.priority_weights.subject_together}"
    return result


def _module_completed(snapshot: PlanningSnapshot, assignment_id: int) -> dict[int, int]:
    completed: dict[int, int] = defaultdict(int)
    for module_id, minutes in snapshot.executed_for(assignment_id).items():
        completed[module_id] += minutes
    for lesson in snapshot.protected_lessons:
        if lesson.assignment_id != assignment_id:
            continue
        for slice_ in lesson.slices:
            completed[slice_.module_id] += slice_.credit_minutes
    return completed


def _baseline_sources(snapshot: PlanningSnapshot) -> dict[tuple, int]:
    """Published lesson identity per assignment and physical interval."""
    protected_ids = {lesson.lesson_id for lesson in snapshot.protected_lessons}
    sources: dict[tuple, int] = {}
    for lesson in snapshot.baseline_lessons:
        if lesson.lesson_id in protected_ids:
            continue
        key = (lesson.assignment_id, lesson.period.start_utc, lesson.period.end_utc)
        sources.setdefault(key, lesson.lesson_id)
    return sources


def _build_candidate(
    snapshot: PlanningSnapshot,
    selections: Mapping[int, list[tuple[Period, int, int]]],
) -> CandidateSchedule:
    lessons: list[ScheduledLesson] = []
    used = {lesson.lesson_id for lesson in snapshot.protected_lessons} | set(
        snapshot.reserved_lesson_ids
    )
    sources = _baseline_sources(snapshot)
    for assignment in snapshot.assignments:
        if snapshot.teacher_is_inactive(assignment.teacher_id):
            continue
        rows = sorted(
            selections.get(assignment.assignment_id, ()),
            key=lambda row: (row[0].school_date, row[0].start_local),
        )
        if not rows:
            continue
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
            completed_minutes=_module_completed(snapshot, assignment.assignment_id),
            lessons=futures,
        )
        by_lesson: dict[int, list] = defaultdict(list)
        for slice_ in slices:
            by_lesson[slice_.lesson_id].append(slice_)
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
    combined = (*snapshot.protected_lessons, *lessons)
    combined = _pair_published_identities(snapshot, combined)
    return CandidateSchedule(
        tuple(
            sorted(
                combined,
                key=lambda lesson: (
                    lesson.period.school_date,
                    lesson.period.start_local,
                    lesson.lesson_id,
                ),
            )
        )
    )


def _lesson_order(lesson: ScheduledLesson) -> tuple:
    return (lesson.period.school_date, lesson.period.start_utc, lesson.lesson_id)


def _pair_published_identities(
    snapshot: PlanningSnapshot, lessons: tuple[ScheduledLesson, ...]
) -> tuple[ScheduledLesson, ...]:
    """Attach the published identity of a moved lesson without a source.

    Exact positions already carry their source. The remaining generated lessons
    are paired, per assignment and in chronological order, with the remaining
    published lessons, so a displacement keeps its identity and is priced as a
    movement instead of a removal plus an insertion.
    """
    protected_ids = {lesson.lesson_id for lesson in snapshot.protected_lessons}
    generated = [lesson for lesson in lessons if lesson.lesson_id not in protected_ids]
    used_sources = {
        lesson.source_lesson_id for lesson in generated if lesson.source_lesson_id is not None
    }
    base_by_assignment: dict[int, list[ScheduledLesson]] = defaultdict(list)
    for lesson in snapshot.baseline_lessons:
        if lesson.lesson_id in protected_ids or lesson.lesson_id in used_sources:
            continue
        base_by_assignment[lesson.assignment_id].append(lesson)
    new_by_assignment: dict[int, list[ScheduledLesson]] = defaultdict(list)
    for lesson in generated:
        if lesson.source_lesson_id is None:
            new_by_assignment[lesson.assignment_id].append(lesson)
    paired: dict[int, int] = {}
    for assignment_id, new_rows in sorted(new_by_assignment.items()):
        base_rows = sorted(base_by_assignment.get(assignment_id, ()), key=_lesson_order)
        for lesson, source in zip(sorted(new_rows, key=_lesson_order), base_rows, strict=False):
            paired[lesson.lesson_id] = source.lesson_id
    if not paired:
        return lessons
    return tuple(
        replace(lesson, source_lesson_id=paired.get(lesson.lesson_id, lesson.source_lesson_id))
        for lesson in lessons
    )


def _soft_overlaps(
    snapshot: PlanningSnapshot,
    resource_type: UnavailableResource,
    resource_id: int,
    period: Period,
) -> bool:
    return any(
        row.overlaps(period)
        for row in snapshot.soft_unavailable_on(resource_type, resource_id, period.school_date)
    )


def _slot_position(slots_by_day: Mapping[int, tuple[GridSlot, ...]], period: Period) -> int | None:
    for position, slot in enumerate(slots_by_day.get(period.school_date.weekday(), ())):
        if slot.matches(period):
            return position
    return None


def _slot_duration_minutes(slot: GridSlot) -> int:
    start = slot.start_local.hour * 60 + slot.start_local.minute
    end = slot.end_local.hour * 60 + slot.end_local.minute
    return end - start


def _slot_start_minutes(slot: GridSlot) -> int:
    return slot.start_local.hour * 60 + slot.start_local.minute


def _slot_end_minutes(slot: GridSlot) -> int:
    return slot.end_local.hour * 60 + slot.end_local.minute


def _or_expressions(model: cp_model.CpModel, name: str, values: list[Any]) -> Any:
    if not values:
        return 0
    if any(type(value) is int for value in values):
        if any(type(value) is int and value == 1 for value in values):
            return 1
        values = [value for value in values if type(value) is not int]
        if not values:
            return 0
    if len(values) == 1:
        return values[0]
    result = model.NewBoolVar(name)
    model.AddMaxEquality(result, values)
    return result


def _sorted_slots(snapshot: PlanningSnapshot) -> dict[int, DayGrid]:
    return {day: snapshot.day_grid(day) for day in snapshot.grid_weekdays}


def _assignment_scopes(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    distribution: QuotaDistribution,
) -> tuple[dict[int, dict[int, _AssignmentScope]], dict[int, int], dict[int, int]]:
    canonical = canonical_periods(periods)
    weeks: dict[int, dict[int, _AssignmentScope]] = defaultdict(dict)
    protected_days: dict[int, int] = defaultdict(int)
    for lesson in snapshot.protected_lessons:
        assignment = snapshot.assignment_for(lesson.assignment_id)
        if assignment is None:
            continue
        day = (lesson.period.school_date - snapshot.origin).days
        for class_id in assignment.class_ids:
            protected_days[class_id] = max(protected_days[class_id], day)
    completion_week: dict[int, int] = {}
    for assignment in snapshot.assignments:
        if snapshot.teacher_is_inactive(assignment.teacher_id):
            continue
        remaining = residual_minutes(snapshot, assignment.assignment_id)
        if remaining <= 0:
            continue
        final_group = distribution.final_groups.get(assignment.assignment_id)
        if final_group is None:
            raise ValueError("Every active assignment needs a final group.")
        grouped: dict[int, dict[int, int]] = defaultdict(dict)
        for (owner, week, duration), count in distribution.counts.items():
            if owner == assignment.assignment_id:
                grouped[week][duration] = count
        if final_group[0] not in grouped:
            raise ValueError("The final group needs a positive quota.")
        if any(week > final_group[0] for week in grouped):
            raise ValueError("No quota may follow the final week.")
        physical = sum(
            duration * count
            for durations in grouped.values()
            for duration, count in durations.items()
        )
        waste = physical - remaining
        if waste < 0:
            raise ValueError("The distribution does not cover the residual demand.")
        eligible = eligible_periods(snapshot, assignment, canonical)
        if not eligible:
            raise NoEligiblePeriodsError(
                f"Assignment {assignment.assignment_id} has no eligible period."
            )
        for class_id in assignment.class_ids:
            completion_week[class_id] = max(
                completion_week.get(class_id, 0),
                final_group[0],
                protected_days.get(class_id, 0) // 7,
            )
        prior_credit = 0
        for week, durations in sorted(grouped.items()):
            week_periods = tuple(
                period
                for period in eligible
                if week_index(snapshot.origin, period) == week
                and period.duration_minutes in durations
            )
            if not week_periods:
                raise ValueError("The distribution needs eligible periods in the window.")
            last_window = week == final_group[0]
            credit = sum(duration * count for duration, count in durations.items())
            if last_window:
                credit -= waste
            weeks[week][assignment.assignment_id] = _AssignmentScope(
                assignment=assignment,
                periods=week_periods,
                groups=tuple(sorted(durations.items())),
                credit_target=credit,
                waste_target=waste if last_window else None,
                final_periods=(
                    tuple(
                        period
                        for period in week_periods
                        if period.duration_minutes == final_group[1]
                    )
                    if last_window
                    else ()
                ),
                last_window=last_window,
                prior_credit=prior_credit,
            )
            prior_credit += credit
    return weeks, completion_week, protected_days


def _window_scopes(
    snapshot: PlanningSnapshot, periods: tuple[Period, ...], distribution: QuotaDistribution
) -> tuple[_WindowScope, ...]:
    weeks, completion_week, protected_days = _assignment_scopes(snapshot, periods, distribution)
    canonical = canonical_periods(periods)
    return tuple(
        _WindowScope(
            week=week,
            periods=tuple(
                period for period in canonical if week_index(snapshot.origin, period) == week
            ),
            assignments=assignments,
            completing_classes=tuple(
                sorted(class_id for class_id, target in completion_week.items() if target == week)
            ),
            protected_days={
                class_id: protected_days.get(class_id, 0)
                for class_id, target in completion_week.items()
                if target == week
            },
        )
        for week, assignments in sorted(weeks.items())
    )


def _unrestricted_scope(snapshot: PlanningSnapshot, periods: tuple[Period, ...]) -> _WindowScope:
    canonical = canonical_periods(periods)
    assignments: dict[int, _AssignmentScope] = {}
    protected_days: dict[int, int] = defaultdict(int)
    for lesson in snapshot.protected_lessons:
        assignment = snapshot.assignment_for(lesson.assignment_id)
        if assignment is None:
            continue
        day = (lesson.period.school_date - snapshot.origin).days
        for class_id in assignment.class_ids:
            protected_days[class_id] = max(protected_days[class_id], day)
    for assignment in snapshot.assignments:
        if snapshot.teacher_is_inactive(assignment.teacher_id):
            continue
        remaining = residual_minutes(snapshot, assignment.assignment_id)
        if remaining <= 0:
            continue
        eligible = eligible_periods(snapshot, assignment, canonical)
        if not eligible:
            raise NoEligiblePeriodsError(
                f"Assignment {assignment.assignment_id} has no eligible period."
            )
        assignments[assignment.assignment_id] = _AssignmentScope(
            assignment=assignment,
            periods=eligible,
            groups=None,
            credit_target=remaining,
            waste_target=None,
            final_periods=eligible,
            last_window=True,
        )
    completing = tuple(
        sorted({class_id for row in snapshot.assignments for class_id in row.class_ids})
    )
    return _WindowScope(
        week=None,
        periods=canonical,
        assignments=assignments,
        completing_classes=completing,
        protected_days={class_id: protected_days.get(class_id, 0) for class_id in completing},
    )


def _add_assignment_options(state, assignment_id, row):
    model = state.model
    snapshot = state.snapshot
    assignment = state.assignment_by_id[assignment_id]
    for period in row.periods:
        key = (assignment_id, period)
        state.x[key] = model.NewBoolVar(f"x_{assignment_id}_{period.start_utc.isoformat()}")
        rooms = available_rooms(snapshot, assignment, period)
        if not rooms:
            raise NoEligiblePeriodsError(f"Assignment {assignment_id} lost its eligible rooms.")
        state.rooms_of[key] = rooms
        room_variables = {}
        for room_id in rooms:
            variable = model.NewBoolVar(
                f"r_{assignment_id}_{period.start_utc.isoformat()}_{room_id}"
            )
            state.room_choice[(assignment_id, period, room_id)] = variable
            room_variables[room_id] = variable
        model.Add(sum(room_variables.values()) == state.x[key])
        if row.last_window:
            state.last[key] = model.NewBoolVar(f"l_{assignment_id}_{period.start_utc.isoformat()}")
            state.waste[key] = model.NewIntVar(
                0,
                period.duration_minutes - 1,
                f"u_{assignment_id}_{period.start_utc.isoformat()}",
            )
            model.Add(state.waste[key] <= (period.duration_minutes - 1) * state.last[key])
            model.Add(state.last[key] <= state.x[key])
        position = _slot_position(state.slots_by_day, period)
        if position is not None:
            state.position_of[period] = position


def _add_assignment_credit(state, assignment_id, row):
    model = state.model
    keys = [(assignment_id, period) for period in row.periods]
    if row.groups is not None:
        model.Add(sum(state.x[key] for key in keys) == sum(count for _, count in row.groups))
        for duration, count in row.groups:
            group_keys = [key for key in keys if key[1].duration_minutes == duration]
            if len(group_keys) < count:
                raise ValueError("A quota distribution does not fit the snapshot.")
            model.Add(sum(state.x[key] for key in group_keys) == count)
    if row.last_window:
        model.Add(sum(state.last[key] for key in keys) == 1)
        if row.final_periods:
            final_keys = [key for key in keys if key[1] in row.final_periods]
            model.Add(sum(state.last[key] for key in final_keys) == 1)
        last_position = model.NewIntVar(0, len(keys) - 1, f"lp_{assignment_id}")
        model.Add(last_position == sum(index * state.last[key] for index, key in enumerate(keys)))
        for index, key in enumerate(keys):
            model.Add(last_position >= index).OnlyEnforceIf(state.x[key])
        if row.waste_target is not None:
            model.Add(sum(state.waste[key] for key in keys) == row.waste_target)
        model.Add(
            sum(key[1].duration_minutes * state.x[key] - state.waste[key] for key in keys)
            == row.credit_target
        )
    else:
        model.Add(sum(key[1].duration_minutes * state.x[key] for key in keys) == row.credit_target)


def _period_order(period: Period) -> tuple:
    return (
        period.school_date,
        period.start_local.hour * 60 + period.start_local.minute,
        -1,
        period.start_utc,
        period.end_utc,
    )


def _protected_order(lesson) -> tuple:
    return (
        lesson.period.school_date,
        lesson.period.start_local.hour * 60 + lesson.period.start_local.minute,
        lesson.lesson_id,
    )


def _holds_by_assignment(snapshot: PlanningSnapshot) -> dict[int, tuple[ModuleHold, ...]]:
    rules = snapshot.school_rules
    if rules is None or not rules.module_holds:
        return {}
    grouped: dict[int, list[ModuleHold]] = defaultdict(list)
    for hold in rules.module_holds:
        grouped[hold.assignment_id].append(hold)
    return {key: tuple(rows) for key, rows in grouped.items()}


def _hold_window_periods(
    snapshot: PlanningSnapshot,
    assignment: Assignment,
    scope_row: _AssignmentScope,
    holds: Sequence[ModuleHold],
) -> tuple[tuple[Period, ...], tuple[tuple[int, tuple[int, int]], ...]] | None:
    if not holds:
        return None
    residual = residual_module_ranges(
        assignment.modules, snapshot.executed_for(assignment.assignment_id)
    )
    if not residual:
        return None
    ranges = {module_id: (start, end) for module_id, start, end in residual}
    hold_ranges = tuple(
        (hold, frozenset(hold.days), ranges[hold.module_id])
        for hold in holds
        if hold.module_id in ranges
    )
    if not hold_ranges:
        return None
    periods = tuple(sorted(scope_row.periods, key=_period_order))
    if not any(
        period.school_date in days for period in periods for _hold, days, _range in hold_ranges
    ):
        return None
    return periods, hold_ranges


def _estimated_variables(scope: _WindowScope, snapshot: PlanningSnapshot | None = None) -> int:
    """Upper bound on the option variables, computed from the scope without a build.

    Mirrors _add_assignment_options: one assignment bit per period, one room bit
    per eligible room, and the last and waste variables in the last window.
    """
    estimate = sum(
        len(row.periods)
        * (1 + len(row.assignment.eligible_room_ids) + (2 if row.last_window else 0))
        for row in scope.assignments.values()
    )
    if snapshot is None:
        return estimate
    holds = _holds_by_assignment(snapshot)
    if not holds:
        return estimate
    for assignment_id, row in scope.assignments.items():
        window = _hold_window_periods(snapshot, row.assignment, row, holds.get(assignment_id, ()))
        if window is None:
            continue
        periods, hold_ranges = window
        estimate += len(periods)
        estimate += sum(
            1
            for period in periods
            for _hold, days, _range in hold_ranges
            if period.school_date in days
        )
    return estimate


def _build_scope_state(
    snapshot: PlanningSnapshot,
    scope: _WindowScope,
    role_usage: Mapping[tuple[int, tuple[int, int]], int] | None = None,
    class_usage: Mapping[tuple[int, tuple[int, int]], int] | None = None,
    teacher_weeks: TeacherWeeks | None = None,
) -> _ScopeState:
    state = _ScopeState(model=cp_model.CpModel(), snapshot=snapshot, scope=scope)
    state.assignment_by_id = {row.assignment_id: row for row in snapshot.assignments}
    state.slots_by_day = _sorted_slots(snapshot)
    for assignment_id, row in sorted(scope.assignments.items()):
        _add_assignment_options(state, assignment_id, row)
        _add_assignment_credit(state, assignment_id, row)
    _add_conflicts(state)
    _add_role_capacity(state, role_usage or {})
    needs_lunch_rows = snapshot.lunch_rule is not None or (
        snapshot.school_rules is not None and snapshot.school_rules.class_hours is not None
    )
    lunch_rows = _lunch_resource_rows(state) if needs_lunch_rows else None
    _add_class_hours(state, class_usage or {}, lunch_rows)
    if teacher_weeks is not None:
        _add_teacher_limits(state, teacher_weeks)
    travel_options_by_day = _travel_building_options(state)
    lunch_options_by_resource = _add_lunch(state, travel_options_by_day, lunch_rows)
    _add_travel_constraints(state, travel_options_by_day, lunch_options_by_resource)
    _add_class_travel(state)
    _add_teacher_presence(state, lunch_options_by_resource)
    _add_completion_measure(state)
    _add_precedence_constraints(state)
    _add_blocks(state)
    _add_module_holds(state)
    _add_simultaneous_limits(state)
    _add_pins(state)
    return state


def _add_teacher_limits(state: _ScopeState, carried: TeacherWeeks) -> None:
    """Teacher week maxima as constraints and minimums as a measure (W11).

    ``carried`` holds the protected lessons and what earlier windows placed.
    """
    model = state.model
    by_teacher: dict[int, list[tuple[Assignment, Period, Any]]] = defaultdict(list)
    for (assignment_id, period), variable in state.x.items():
        assignment = state.assignment_by_id[assignment_id]
        by_teacher[assignment.teacher_id].append((assignment, period, variable))
    for index, limit in enumerate(carried.limits):
        days = frozenset(limit.days)
        terms = [
            (period, variable)
            for assignment, period, variable in by_teacher.get(limit.teacher_id, ())
            if period.school_date in days and limit.counts(assignment.class_ids)
        ]
        if not terms:
            continue
        load = sum(period.duration_minutes * variable for period, variable in terms)
        if limit.max_minutes is not None:
            model.Add(load <= max(0, limit.max_minutes - carried.minutes(index)))
        if limit.max_days is not None:
            used = carried.days(index)
            new_days: dict[date, list[Any]] = defaultdict(list)
            for period, variable in terms:
                if period.school_date not in used:
                    new_days[period.school_date].append(variable)
            taught = []
            for day, variables in sorted(new_days.items()):
                flag = model.NewBoolVar(f"tday_{index}_{day.isoformat()}")
                for variable in variables:
                    model.AddImplication(variable, flag)
                taught.append(flag)
            if taught:
                model.Add(sum(taught) <= max(0, limit.max_days - len(used)))
        if limit.min_minutes is not None:
            need = limit.min_minutes - carried.minutes(index)
            if need > 0:
                short = model.NewIntVar(0, need, f"tshort_{index}")
                model.Add(short >= need - load)
                state.minimum_shortfalls.append(short)


def _add_pins(state: _ScopeState) -> None:
    """The minutes each pin of the window misses, a measure and never a limit."""
    for index, pin in enumerate(open_pins(state.snapshot)):
        taken = []
        for period in pin.periods:
            options = [
                state.x[(assignment_id, period)]
                for assignment_id in pin.assignment_ids
                if (assignment_id, period) in state.x
            ]
            if options:
                flag = state.model.NewBoolVar(f"pin_{index}_{len(taken)}")
                state.model.Add(flag <= sum(options))
                taken.append(flag)
        if not taken:
            continue
        duration = pin.periods[0].duration_minutes
        need = duration * min(pin.lessons, len(taken))
        short = state.model.NewIntVar(0, need, f"pshort_{index}")
        state.model.Add(short >= need - duration * sum(taken))
        state.minimum_shortfalls.append(short)


def _add_role_capacity(
    state: _ScopeState, role_usage: Mapping[tuple[int, tuple[int, int]], int]
) -> None:
    """One linear weekly cap per (teacher, ISO week) with non-protected roles (W22)."""
    snapshot = state.snapshot
    if not any(not role.protected for role in snapshot.teacher_roles):
        return
    protected_minutes: dict[tuple[int, tuple[int, int]], int] = defaultdict(int)
    for lesson in snapshot.protected_lessons:
        assignment = state.assignment_by_id.get(lesson.assignment_id)
        if assignment is None:
            continue
        teacher_id = lesson.teacher_id or assignment.teacher_id
        protected_minutes[(teacher_id, iso_week_of(lesson.period.school_date))] += (
            lesson.period.duration_minutes
        )
    terms_by_teacher_week: dict[tuple[int, tuple[int, int]], list[tuple[int, Any]]] = defaultdict(
        list
    )
    for (assignment_id, period), variable in state.x.items():
        assignment = state.assignment_by_id[assignment_id]
        terms_by_teacher_week[(assignment.teacher_id, iso_week_of(period.school_date))].append(
            (period.duration_minutes, variable)
        )
    for (teacher_id, (iso_year, iso_week)), terms in sorted(terms_by_teacher_week.items()):
        cap = snapshot.weekly_teaching_cap(teacher_id, iso_year, iso_week)
        if cap is None:
            continue
        protected = protected_minutes.get((teacher_id, (iso_year, iso_week)), 0)
        used = role_usage.get((teacher_id, (iso_year, iso_week)), 0)
        budget = cap - protected - used
        if budget <= 0:
            for _duration, variable in terms:
                state.model.Add(variable == 0)
        else:
            state.model.Add(sum(duration * variable for duration, variable in terms) <= budget)


def _add_class_hours(
    state: _ScopeState,
    class_usage: Mapping[tuple[int, tuple[int, int]], int],
    lunch_rows=None,
) -> None:
    """Class day and ISO week caps and lunch turns (W08, W10)."""
    gate = ClassHourGate.of(state.snapshot)
    if gate is None:
        return
    by_resource = _lunch_resource_rows(state) if lunch_rows is None else lunch_rows
    weeks: dict[tuple[int, tuple[int, int]], list[tuple[int, Any]]] = defaultdict(list)
    for (kind, class_id, school_date), rows in sorted(by_resource.items()):
        if kind != "class":
            continue
        add_day_rules(state.model, gate, class_id, school_date, rows)
        weeks[(class_id, iso_week_of(school_date))].extend(
            (period.duration_minutes, variable)
            for period, variable in rows
            if type(variable) is not int
        )
    add_week_caps(state.model, state.snapshot, weeks, class_usage)


def _absolute_minutes(snapshot: PlanningSnapshot, period: Period) -> tuple[int, int]:
    """Local (start, end) minutes counted from the snapshot origin's school date."""
    day = (period.school_date - snapshot.origin).days
    base = day * 24 * 60
    start = base + period.start_local.hour * 60 + period.start_local.minute
    end = base + period.end_local.hour * 60 + period.end_local.minute
    return start, end


def _add_blocks(state: _ScopeState) -> None:
    """Block limits by assignment day; the requested block size is a measure."""
    snapshot = state.snapshot
    if not snapshot.school_rules or snapshot.school_rules.block_rules is None:
        return
    model = state.model
    fixed: dict[tuple[int, date], list] = defaultdict(list)
    for lesson in snapshot.protected_lessons:
        fixed[(lesson.assignment_id, lesson.period.school_date)].append(
            local_interval(lesson.period)
        )
    for identity, row in state.scope.assignments.items():
        days: dict[date, list] = defaultdict(list)
        for period in row.periods:
            days[period.school_date].append((local_interval(period), state.x[(identity, period)]))
        for day, chosen in days.items():
            context = block_day(snapshot, state.assignment_by_id[identity], day)
            if context is None:
                continue
            limits, slots, shapes = context
            facts = [
                *fixed.get((identity, day), ()),
                *snapshot.school_rules.block_rules.given_on(identity, day),
            ]
            items = sorted(
                [*chosen, *((interval, 1) for interval in facts)], key=lambda item: item[0]
            )
            if limits.day_max is not None:
                model.Add(
                    sum(variable for _, variable in chosen) <= max(0, limits.day_max - len(facts))
                )
            if limits.single_shift:
                for first, variable in chosen:
                    for second, other in items:
                        if shifts_apart(first, second, shapes):
                            model.Add(variable + other <= 1)
            _add_block_sizes(state, items, limits, slots, len(facts))


def _add_block_sizes(state: _ScopeState, items, limits, slots, fact_count) -> None:
    model = state.model
    links = [
        adjacent(left[0], right[0], slots) for left, right in zip(items, items[1:], strict=False)
    ]

    def facts(window) -> int:
        return sum(1 for _, variable in window if type(variable) is int)

    if limits.block_max is not None:
        size = limits.block_max + 1
        for start in range(len(items) - size + 1):
            window = items[start : start + size]
            if all(links[start : start + size - 1]) and facts(window) < size:
                free = [variable for _, variable in window if type(variable) is not int]
                model.Add(sum(free) <= max(0, limits.block_max - facts(window)))
    if limits.block_min is None:
        return
    for index, (_, variable) in enumerate(items):
        if type(variable) is int:
            continue
        before = items[index - 1][1] if index and links[index - 1] else 0
        short = model.NewBoolVar(f"short_block_{len(state.short_blocks)}")
        state.short_blocks.append(short)
        for offset in range(1, limits.block_min):
            after = index + offset
            if after >= len(items) or not all(links[index:after]):
                model.Add(short >= variable - before)
                break
            model.Add(short >= variable - before - items[after][1])


def _add_module_holds(state: _ScopeState) -> None:
    """A held module never takes a lesson on a held day of its assignment."""
    snapshot = state.snapshot
    holds = _holds_by_assignment(snapshot)
    if not holds:
        return
    model = state.model
    for assignment_id, scope_row in state.scope.assignments.items():
        assignment = state.assignment_by_id[assignment_id]
        window = _hold_window_periods(snapshot, assignment, scope_row, holds.get(assignment_id, ()))
        if window is None:
            continue
        periods, hold_ranges = window
        residual = residual_module_ranges(assignment.modules, snapshot.executed_for(assignment_id))
        total_capacity = residual[-1][2]
        protected = sorted(
            (
                lesson
                for lesson in snapshot.protected_lessons
                if lesson.assignment_id == assignment_id
            ),
            key=_protected_order,
        )
        protected_index = 0
        protected_before = 0
        cumulative_before: Any = 0
        for index, period in enumerate(periods):
            order = _period_order(period)
            while (
                protected_index < len(protected)
                and _protected_order(protected[protected_index]) < order
            ):
                protected_before += protected[protected_index].credit_minutes
                protected_index += 1
            key = (assignment_id, period)
            variable = state.x[key]
            credit = period.duration_minutes * variable
            if key in state.waste:
                credit = credit - state.waste[key]
            cumulative = model.NewIntVar(0, total_capacity, f"credit_{assignment_id}_{index}")
            model.Add(cumulative == cumulative_before + credit)
            before = scope_row.prior_credit + protected_before + cumulative_before
            applicable = [
                (hold, module_range)
                for hold, days, module_range in hold_ranges
                if period.school_date in days
            ]
            for hold_index, (hold, (start, end)) in enumerate(applicable):
                flag = model.NewBoolVar(
                    f"hold_before_{assignment_id}_{hold.module_id}_{hold_index}_"
                    f"{period.start_utc.isoformat()}"
                )
                model.Add(before + credit <= start).OnlyEnforceIf([variable, flag])
                if type(before) is int:
                    if before < end:
                        model.AddImplication(variable, flag)
                else:
                    model.Add(before >= end).OnlyEnforceIf([variable, flag.Not()])
            cumulative_before = cumulative


def _add_simultaneous_limits(state: _ScopeState) -> None:
    """At each start instant of a limit day, at most N lessons cover it."""
    snapshot = state.snapshot
    rules = snapshot.school_rules
    if rules is None or not rules.simultaneous_limits:
        return
    model = state.model
    by_assignment: dict[int, list[tuple[Period, Any]]] = defaultdict(list)
    for (assignment_id, period), variable in state.x.items():
        by_assignment[assignment_id].append((period, variable))
    protected_by_assignment: dict[int, list[Period]] = defaultdict(list)
    for lesson in snapshot.protected_lessons:
        protected_by_assignment[lesson.assignment_id].append(lesson.period)
    for limit in rules.simultaneous_limits:
        members = set(limit.assignment_ids)
        days = frozenset(limit.days)
        variables = [
            (period, variable)
            for assignment_id in members
            for period, variable in by_assignment.get(assignment_id, ())
            if period.school_date in days
        ]
        if not variables:
            continue
        facts = [
            period
            for assignment_id in members
            for period in protected_by_assignment.get(assignment_id, ())
            if period.school_date in days
        ]
        facts += [period for day in days for period in given_on(limit, day)]
        starts: dict[date, set[datetime]] = defaultdict(set)
        for period in [*(period for period, _variable in variables), *facts]:
            starts[period.school_date].add(period.start_utc)
        for day, instants in sorted(starts.items()):
            day_variables = [row for row in variables if row[0].school_date == day]
            day_facts = [period for period in facts if period.school_date == day]
            for instant in sorted(instants):
                covering = [
                    variable
                    for period, variable in day_variables
                    if period.start_utc <= instant < period.end_utc
                ]
                if not covering:
                    continue
                fact_count = sum(
                    1 for period in day_facts if period.start_utc <= instant < period.end_utc
                )
                bound = limit.maximum - fact_count
                if bound >= len(covering):
                    continue
                if bound <= 0:
                    for variable in covering:
                        model.Add(variable == 0)
                else:
                    model.Add(sum(covering) <= bound)


def _add_precedence_constraints(state: _ScopeState) -> None:
    """Stagger a successor after its predecessor inside one window (WBS 3.6.2).

    ``last_end[u]`` is the end of the latest selected (or protected) lesson of
    the predecessor; ``first_start[v]`` is the start of the earliest selected
    lesson of the successor. The relation is linear in the number of periods.
    Protected target lessons are facts and stay outside the constraint.
    """
    snapshot = state.snapshot
    pairs = (*snapshot.precedences, *concentration_pairs(snapshot))
    if not pairs:
        return
    model = state.model
    scope_assignments = state.scope.assignments
    horizon = 0
    for row in scope_assignments.values():
        for period in row.periods:
            horizon = max(horizon, _absolute_minutes(snapshot, period)[1])
    for lesson in snapshot.protected_lessons:
        horizon = max(horizon, _absolute_minutes(snapshot, lesson.period)[1])
    if horizon <= 0:
        return
    for source, target in pairs:
        if source not in scope_assignments or target not in scope_assignments:
            continue
        source_periods = scope_assignments[source].periods
        target_periods = scope_assignments[target].periods
        if not source_periods or not target_periods:
            continue
        last_end = model.NewIntVar(0, horizon, f"last_end_{source}_{target}")
        for period in source_periods:
            end = _absolute_minutes(snapshot, period)[1]
            model.Add(last_end >= end).OnlyEnforceIf(state.x[(source, period)])
        for lesson in snapshot.protected_lessons:
            if lesson.assignment_id != source:
                continue
            if (
                state.scope.week is not None
                and week_index(snapshot.origin, lesson.period) != state.scope.week
            ):
                continue
            model.Add(last_end >= _absolute_minutes(snapshot, lesson.period)[1])
        first_start = model.NewIntVar(0, horizon, f"first_start_{source}_{target}")
        for period in target_periods:
            start = _absolute_minutes(snapshot, period)[0]
            model.Add(first_start <= start + horizon * (1 - state.x[(target, period)]))
        model.Add(last_end <= first_start)


def _add_resource_exclusivity(model: cp_model.CpModel, rows: Sequence[tuple[Period, Any]]) -> None:
    """At most one option per resource and period, without one restriction per pair.

    Options with the same exact interval form one group. Partially overlapping
    groups share one restriction over the union of their literals. Groups that
    overlap only through transitivity are never merged, so the ends of an
    overlap chain stay available. Repeated constants stay conflicting.
    """
    groups: dict[tuple, list[Any]] = defaultdict(list)
    for period, literal in rows:
        groups[(period.start_utc, period.end_utc)].append(literal)
    ordered = sorted(groups.items())
    for _interval, literals in ordered:
        if len(literals) >= 2:
            model.AddAtMostOne(literals)
    for index in range(len(ordered)):
        _start, end = ordered[index][0]
        literals = ordered[index][1]
        other = index + 1
        while other < len(ordered) and ordered[other][0][0] < end:
            model.AddAtMostOne([*literals, *ordered[other][1]])
            other += 1


def _add_conflicts(state: _ScopeState) -> None:
    model = state.model
    by_class: dict[int, list[tuple[Period, Any]]] = defaultdict(list)
    by_teacher: dict[int, list[tuple[Period, Any]]] = defaultdict(list)
    by_room: dict[int, list[tuple[Period, Any]]] = defaultdict(list)
    for assignment_id, row in state.scope.assignments.items():
        assignment = state.assignment_by_id[assignment_id]
        for period in row.periods:
            variable = state.x[(assignment_id, period)]
            for class_id in assignment.class_ids:
                by_class[class_id].append((period, variable))
            by_teacher[assignment.teacher_id].append((period, variable))
            for room_id in state.rooms_of[(assignment_id, period)]:
                by_room[room_id].append(
                    (period, state.room_choice[(assignment_id, period, room_id)])
                )
    for rows in by_class.values():
        _add_resource_exclusivity(model, rows)
    for rows in by_teacher.values():
        _add_resource_exclusivity(model, rows)
    for room_id, rows in sorted(by_room.items()):
        if room_id not in state.snapshot.shared_room_ids:
            _add_resource_exclusivity(model, rows)


@dataclass(frozen=True)
class _BuildingOption:
    """One period option with a known building: literals (or a protected constant)."""

    period: Period
    building: int
    literals: tuple[Any, ...] = ()
    always: bool = False


def _building_literals(
    state: _ScopeState, assignment_id: int, period: Period
) -> list[tuple[Any, int]]:
    """Building-presence literals of one decision: one x, or per-room literals when rooms split."""
    assignment = state.assignment_by_id[assignment_id]
    groups: dict[int, list[Any]] = defaultdict(list)
    for room_id in state.rooms_of[(assignment_id, period)]:
        building = option_building(state.snapshot, assignment, room_id, period)
        if building is not None:
            groups[building].append(state.room_choice[(assignment_id, period, room_id)])
    if not groups:
        return []
    if len(groups) == 1:
        return [(state.x[(assignment_id, period)], next(iter(groups)))]
    return [(literal, building) for building, literals in groups.items() for literal in literals]


def _travel_building_options(
    state: _ScopeState,
) -> dict[tuple[int, date], list[_BuildingOption]]:
    """Building options per teacher-day for the teacher-day decisions of one scope."""
    snapshot = state.snapshot
    if not (
        snapshot.class_building_ids
        or snapshot.class_building_days
        or snapshot.room_building
        or snapshot.building_grid
    ):
        return {}
    dates = {period.school_date for _assignment_id, period in state.x}
    if not dates:
        return {}
    options_by_day: dict[tuple[int, date], list[_BuildingOption]] = defaultdict(list)
    for (assignment_id, period), _variable in state.x.items():
        assignment = state.assignment_by_id[assignment_id]
        for literal, building in _building_literals(state, assignment_id, period):
            options_by_day[(assignment.teacher_id, period.school_date)].append(
                _BuildingOption(period, building, (literal,))
            )
    for lesson in snapshot.protected_lessons:
        if lesson.period.school_date not in dates:
            continue
        assignment = state.assignment_by_id.get(lesson.assignment_id)
        if assignment is None:
            continue
        building = lesson_building(snapshot, lesson)
        if building is None:
            continue
        teacher_id = lesson.teacher_id or assignment.teacher_id
        options_by_day[(teacher_id, lesson.period.school_date)].append(
            _BuildingOption(lesson.period, building, (), always=True)
        )
    return options_by_day


def _forbid_combination(
    model: cp_model.CpModel,
    literals: Sequence[Any],
    options_count: int,
    constants: int = 0,
) -> None:
    """Forbid choosing all ``options_count`` options at once (constants are always chosen)."""
    bound = options_count - 1 - constants
    if bound < 0:
        model.AddBoolOr([])
        return
    if literals:
        model.Add(sum(literals) <= bound)


def _forbid_at_once(model: cp_model.CpModel, options: Sequence[_BuildingOption]) -> None:
    literals = [literal for option in options for literal in option.literals]
    constants = sum(1 for option in options if option.always)
    _forbid_combination(model, literals, len(options), constants)


def _overlaps(first: tuple[int, int], second: tuple[int, int]) -> bool:
    return first[0] < second[1] and second[0] < first[1]


def _travel_window(earlier: _BuildingOption, following: _BuildingOption, travel: int):
    start = _period_minutes(earlier.period)[1]
    end = _period_minutes(following.period)[0]
    return (start, start + travel), (end - travel, end)


def _add_travel_constraints(
    state: _ScopeState,
    options_by_day: Mapping[tuple[int, date], list[_BuildingOption]],
    lunch_options_by_resource: Mapping[tuple[str, int, date], list[tuple[Any, int, int]]],
) -> None:
    """Forbid overlapping or too-close cross-building pairs and two building switches.

    Only teacher-days with options in two or more known buildings get constraints, so a
    single-building or legacy snapshot builds exactly the same model as before (F3-I08).
    Teacher lunch options are tied to cross-building pairs so travel can never occupy
    the chosen break, and own-lunch days forbid any pair whose travel always overlaps
    every chosen lunch interval (F3-R03).
    """
    snapshot = state.snapshot
    if not options_by_day:
        return
    travel = snapshot.travel_minutes
    travel_seconds = travel * 60
    rule = snapshot.lunch_rule
    model = state.model
    for (teacher_id, school_date), options in sorted(
        options_by_day.items(), key=lambda item: (item[0][0], item[0][1])
    ):
        if len({option.building for option in options}) <= 1:
            continue
        ordered = sorted(
            options,
            key=lambda option: (
                option.period.start_utc,
                option.period.end_utc,
                option.building,
            ),
        )
        dispensed = teacher_id in snapshot.lunch_dispensed_teacher_ids
        own_day = (teacher_id, school_date) in snapshot.teacher_lunch_days
        own_intervals = (
            snapshot.teacher_lunch_intervals(teacher_id, school_date)
            if rule is not None and not dispensed and own_day
            else ()
        )
        tie_standard = rule is not None and not dispensed and not own_day
        teacher_lunch_flags = lunch_options_by_resource.get(
            ("teacher", teacher_id, school_date), ()
        )
        for index, earlier in enumerate(ordered):
            for following in ordered[index + 1 :]:
                if earlier.period == following.period:
                    continue
                if earlier.building == following.building:
                    continue
                gap_seconds = (following.period.start_utc - earlier.period.end_utc).total_seconds()
                if gap_seconds < travel_seconds:
                    _forbid_at_once(model, (earlier, following))
                    continue
                early_travel, late_travel = _travel_window(earlier, following, travel)
                if own_intervals and all(
                    _overlaps(early_travel, own) and _overlaps(late_travel, own)
                    for own in own_intervals
                ):
                    _forbid_at_once(model, (earlier, following))
                if tie_standard:
                    for flag, option_start, option_end in teacher_lunch_flags:
                        option = (option_start, option_end)
                        if _overlaps(early_travel, option) and _overlaps(late_travel, option):
                            _forbid_combination(
                                model,
                                [flag, *earlier.literals, *following.literals],
                                3,
                                int(earlier.always) + int(following.always),
                            )
        for index, middle in enumerate(ordered):
            earlier = [
                option
                for option in ordered[:index]
                if option.building != middle.building and option.period != middle.period
            ]
            later = [
                option
                for option in ordered[index + 1 :]
                if option.building != middle.building and option.period != middle.period
            ]
            for first in earlier:
                for last in later:
                    if first.period == last.period:
                        continue
                    _forbid_at_once(model, (first, middle, last))


def _add_class_travel(state: _ScopeState) -> None:
    """A class that leaves its building keeps the travel time (S20), class by class."""
    snapshot = state.snapshot
    if not class_travel_applies(snapshot):
        return
    dates = {period.school_date for _assignment_id, period in state.x}
    options_by_day: dict[tuple[int, date], list[_BuildingOption]] = defaultdict(list)
    for assignment_id, period in state.x:
        for literal, building in _building_literals(state, assignment_id, period):
            for class_id in state.assignment_by_id[assignment_id].class_ids:
                options_by_day[(class_id, period.school_date)].append(
                    _BuildingOption(period, building, (literal,))
                )
    for lesson in snapshot.protected_lessons:
        assignment = state.assignment_by_id.get(lesson.assignment_id)
        if assignment is None or lesson.period.school_date not in dates:
            continue
        building = lesson_building(snapshot, lesson)
        if building is None:
            continue
        for class_id in assignment.class_ids:
            options_by_day[(class_id, lesson.period.school_date)].append(
                _BuildingOption(lesson.period, building, (), always=True)
            )
    for (class_id, _school_date), options in sorted(options_by_day.items()):
        if len({option.building for option in options}) <= 1:
            continue
        for first, second in combinations(options, 2):
            # Two facts that already clash are for the validator, not for the model.
            if first.always and second.always:
                continue
            if class_travel_forbids(
                snapshot,
                class_id,
                (first.period, first.building),
                (second.period, second.building),
            ):
                _forbid_at_once(state.model, (first, second))


def _period_minutes(period: Period) -> tuple[int, int]:
    return (
        period.start_local.hour * 60 + period.start_local.minute,
        period.end_local.hour * 60 + period.end_local.minute,
    )


def _lunch_resource_rows(state):
    by_resource: dict[tuple[str, int, date], list[tuple[Period, Any]]] = defaultdict(list)
    for (assignment_id, period), variable in state.x.items():
        assignment = state.assignment_by_id[assignment_id]
        for class_id in assignment.class_ids:
            by_resource[("class", class_id, period.school_date)].append((period, variable))
        by_resource[("teacher", assignment.teacher_id, period.school_date)].append(
            (period, variable)
        )
    for lesson in state.snapshot.protected_lessons:
        assignment = state.assignment_by_id.get(lesson.assignment_id)
        if assignment is None:
            continue
        if (
            state.scope.week is not None
            and week_index(state.snapshot.origin, lesson.period) != state.scope.week
        ):
            continue
        teacher_id = lesson.teacher_id if lesson.teacher_id is not None else assignment.teacher_id
        for class_id in assignment.class_ids:
            by_resource[("class", class_id, lesson.period.school_date)].append((lesson.period, 1))
        by_resource[("teacher", teacher_id, lesson.period.school_date)].append((lesson.period, 1))
    return by_resource


def _lunch_overlap_terms(rows, option_start, option_end):
    terms = []
    blocked = False
    for period, variable in rows:
        period_start, period_end = _period_minutes(period)
        if period_start < option_end and option_start < period_end:
            if type(variable) is int:
                blocked = True
                break
            terms.append(variable)
    return terms, blocked


def _teacher_travel_boundaries(
    snapshot: PlanningSnapshot, options: Sequence[_BuildingOption]
) -> tuple[int, ...]:
    """Travel-interval endpoints inside the lunch window for one multi-building day."""
    if len({option.building for option in options}) <= 1:
        return ()
    rule = snapshot.lunch_rule
    if rule is None:
        return ()
    window_start = rule.window_start_minutes
    window_end = rule.window_end_minutes
    travel = snapshot.travel_minutes
    ordered = sorted(
        options,
        key=lambda option: (option.period.start_utc, option.period.end_utc, option.building),
    )
    values: set[int] = set()
    for index, earlier in enumerate(ordered):
        for following in ordered[index + 1 :]:
            if earlier.period == following.period or earlier.building == following.building:
                continue
            if earlier.period.end_utc > following.period.start_utc:
                continue
            if (following.period.start_utc - earlier.period.end_utc).total_seconds() < travel * 60:
                continue
            end = _period_minutes(earlier.period)[1]
            start = _period_minutes(following.period)[0]
            for value in (end, end + travel, start - travel, start):
                if window_start < value < window_end:
                    values.add(value)
    return tuple(sorted(values))


def _add_resource_lunch(
    state, resource, rows, *, required=True, extra_boundaries=()
) -> list[tuple[Any, int, int]]:
    """Add one free-option per resource and return ``(flag, start, end)`` options.

    The presence minimum reuses these options to designate one free lunch choice
    that splits the day; a required resource with no free option is infeasible.
    A resource that is not required (a teacher on a day with their own lunch) only
    exposes the options to the presence minimum. ``extra_boundaries`` adds travel
    endpoints so lunch can sit before or after the trip (F3-R03).
    """
    model = state.model
    rule = state.snapshot.lunch_rule
    window_start = rule.window_start_minutes
    window_end = rule.window_end_minutes
    kind, resource_id, school_date = resource
    boundaries = {window_start, window_end}
    for value in extra_boundaries:
        if window_start < value < window_end:
            boundaries.add(value)
    for period, _variable in rows:
        period_start, period_end = _period_minutes(period)
        if window_start < period_start < window_end:
            boundaries.add(period_start)
        if window_start < period_end < window_end:
            boundaries.add(period_end)
    options: list[tuple[Any, int, int]] = []
    for option_start, option_end in lunch_options(
        sorted(boundaries), window_end, rule.minimum_minutes
    ):
        terms, blocked = _lunch_overlap_terms(rows, option_start, option_end)
        if blocked:
            continue
        flag = model.NewBoolVar(
            f"lunch_{kind}_{resource_id}_{school_date.isoformat()}_{option_start}"
        )
        for term in terms:
            model.Add(flag + term <= 1)
        options.append((flag, option_start, option_end))
    if not required:
        return options
    if options:
        model.Add(sum(flag for flag, _start, _end in options) >= 1)
    else:
        model.AddBoolOr([])
    return options


def _add_lunch(
    state: _ScopeState,
    options_by_day: Mapping[tuple[int, date], list[_BuildingOption]],
    by_resource=None,
) -> dict[tuple[str, int, date], list[tuple[Any, int, int]]]:
    """Require one continuous lunch window per class and teacher on active days.

    Each option is a boolean "this interval is free". It is forced off whenever
    a lesson overlapping it is placed, so at least one option must remain free.
    Protected lessons can block an option permanently; a resource with no free
    option makes the window infeasible instead of silently ignoring the rule.
    A teacher dispensed from lunch is skipped; a teacher with their own lunch that
    day keeps no school-window requirement; classes always keep the rule.
    """
    snapshot = state.snapshot
    rule = snapshot.lunch_rule
    if rule is None:
        return {}
    dispensed = snapshot.lunch_dispensed_teacher_ids
    if by_resource is None:
        by_resource = _lunch_resource_rows(state)
    lunch_options_by_resource: dict[tuple[str, int, date], list[tuple[Any, int, int]]] = {}
    gate = ClassHourGate.of(snapshot)
    for (kind, resource_id, school_date), rows in sorted(by_resource.items()):
        if kind == "teacher" and resource_id in dispensed:
            continue
        if kind == "class" and gate is not None and gate.has_turns(resource_id, school_date):
            continue
        own_lunch = kind == "teacher" and (resource_id, school_date) in snapshot.teacher_lunch_days
        extra_boundaries = (
            _teacher_travel_boundaries(snapshot, options_by_day.get((resource_id, school_date), ()))
            if kind == "teacher"
            else ()
        )
        lunch_options_by_resource[(kind, resource_id, school_date)] = _add_resource_lunch(
            state,
            (kind, resource_id, school_date),
            rows,
            required=not own_lunch,
            extra_boundaries=extra_boundaries,
        )
    return lunch_options_by_resource


def _teacher_presence_occupancy(state: _ScopeState):
    """Split a teacher's day into editable variables and protected positions.

    Protected lessons stay constants, so a presence made only of protected
    lessons is exempt from the minimum; a presence with any editable lesson
    counts both. A substitute lesson uses its own teacher id, never the unit's.
    """
    editable: dict[tuple[int, date], dict[int, list[Any]]] = defaultdict(lambda: defaultdict(list))
    protected: dict[tuple[int, date], set[int]] = defaultdict(set)
    for (assignment_id, period), variable in state.x.items():
        assignment = state.assignment_by_id[assignment_id]
        position = state.position_of.get(period)
        if position is not None:
            editable[(assignment.teacher_id, period.school_date)][position].append(variable)
    for lesson in state.snapshot.protected_lessons:
        assignment = state.assignment_by_id.get(lesson.assignment_id)
        if assignment is None:
            continue
        if (
            state.scope.week is not None
            and week_index(state.snapshot.origin, lesson.period) != state.scope.week
        ):
            continue
        position = _slot_position(state.slots_by_day, lesson.period)
        if position is not None:
            protected[(lesson.teacher_id or assignment.teacher_id, lesson.period.school_date)].add(
                position
            )
    return editable, protected


@dataclass(frozen=True)
class _GapSegment:
    """A stretch of a weekday that one or more hours teach, as slot positions."""

    minutes: tuple[int, int]
    before: tuple[int, ...]
    filling: tuple[int, ...]
    after: tuple[int, ...]


def _overlapping(hours: Sequence[tuple[int, int]], start: int, end: int) -> tuple[int, ...]:
    return tuple(p for p, row in enumerate(hours) if row[0] < end and start < row[1])


def _gap_segments(hours: Sequence[tuple[int, int]]) -> list[_GapSegment]:
    """The stretches that can be a gap: taught, with slots before and after.

    Inside one building they are its slots.
    """
    segments = []
    for start, end in pairwise(sorted({minute for row in hours for minute in row})):
        filling = _overlapping(hours, start, end)
        before = tuple(p for p, row in enumerate(hours) if row[1] <= start)
        after = tuple(p for p, row in enumerate(hours) if row[0] >= end)
        if filling and before and after:
            segments.append(_GapSegment((start, end), before, filling, after))
    return segments


def _free_hour(
    model: Any,
    name: str,
    slots: DayGrid,
    position: int,
    day: Mapping[int, Any],
) -> Any:
    """One when the hour at ``position`` is a hole of the day, as ``day_timeline`` rules.

    No lesson overlaps it and, on a ``day`` of several buildings, one is in its building.
    """
    start, end = slots[position].local_minutes
    hours = [slot.local_minutes for slot in slots]
    clash = _or_expressions(
        model, f"{name}_fill", [day[p] for p in _overlapping(hours, start, end) if p in day]
    )
    if slots.hours is None:
        return 1 - clash
    building = slots[position].building_id
    uses = _or_expressions(
        model, f"{name}_uses", [v for p, v in day.items() if slots[p].building_id == building]
    )
    free = model.NewBoolVar(f"{name}_free")
    model.Add(free <= uses)
    model.Add(free + clash <= 1)
    model.Add(free >= uses - clash)
    return free


def _add_gap_terms(
    model: Any,
    slots: DayGrid,
    occupied: Mapping[int, Any],
    day: Mapping[int, Any],
    lunch: Sequence[tuple[int, int]],
    *,
    prefix: str,
) -> list[Any]:
    """The gap minutes of the ``occupied`` positions, one presence of the whole ``day``."""
    terms: list[Any] = []
    for segment in _gap_segments([slot.local_minutes for slot in slots]):
        label = f"{prefix}_{segment.filling[0]}"
        earlier = [occupied[p] for p in segment.before if p in occupied]
        later = [occupied[p] for p in segment.after if p in occupied]
        if not earlier or not later:
            continue
        before = _or_expressions(model, f"{label}_before", earlier)
        after = _or_expressions(model, f"{label}_after", later)
        if (type(before) is int and before == 0) or (type(after) is int and after == 0):
            continue
        start, end = segment.minutes
        gap_minutes = end - start - break_minutes_in((segment.minutes,), lunch)
        if gap_minutes <= 0:
            continue
        free = [_free_hour(model, f"{label}_{p}", slots, p, day) for p in segment.filling]
        gap = model.NewBoolVar(f"{label}_gap")
        model.Add(gap <= before)
        model.Add(gap <= after)
        model.Add(gap <= sum(free))
        for hour in free:
            model.Add(gap >= before + after + hour - 2)
        terms.append(gap_minutes * gap)
    return terms


def _add_presence_segment(
    state: _ScopeState,
    rule: Any,
    slots: Sequence[GridSlot],
    positions: Sequence[int],
    editable: Mapping[int, list[Any]],
    protected: set[int],
    *,
    tag: str,
    enforce: Any | None,
    lunch: Sequence[tuple[int, int]] = (),
) -> None:
    """Enforce the minimum minutes and grid-block gap of one presence segment.

    The segment is a contiguous slot range. ``enforce`` is the designated lunch
    choice when the day is split, or ``None`` for the whole day. A segment with
    no editable lesson is a protected-only (or empty) presence and is exempt.
    """
    model = state.model
    protected_minutes = 0
    editable_minutes: list[Any] = []
    editable_literals: list[Any] = []
    occupied: dict[int, Any] = {}
    for position in positions:
        variables = editable.get(position, ())
        is_protected = position in protected
        occupied[position] = _or_expressions(
            model, f"occ_{tag}_{position}", [*variables, *([1] if is_protected else [])]
        )
        if variables:
            editable_literals.extend(variables)
            editable_minutes.append(
                _slot_duration_minutes(slots[position])
                * _or_expressions(model, f"edt_{tag}_{position}", list(variables))
            )
        if is_protected:
            protected_minutes += _slot_duration_minutes(slots[position])
    if not editable_literals and protected_minutes == 0:
        return
    has_editable = model.NewBoolVar(f"has_{tag}")
    if editable_literals:
        model.AddMaxEquality(has_editable, editable_literals)
    else:
        model.Add(has_editable == 0)
    active = [enforce, has_editable] if enforce is not None else [has_editable]
    model.Add(protected_minutes + sum(editable_minutes) >= rule.minimum_minutes).OnlyEnforceIf(
        active
    )
    day = occupied
    if slots.hours is not None:
        # The other presence of the day also decides which hours are holes.
        day = {
            position: _or_expressions(
                model,
                f"day_{tag}_{position}",
                [*editable.get(position, ()), *([1] if position in protected else [])],
            )
            for position in sorted({*editable, *protected})
        }
    gap_terms = _add_gap_terms(model, slots, occupied, day, lunch, prefix=f"gap_{tag}")
    if gap_terms:
        model.Add(sum(gap_terms) <= rule.max_gap_minutes).OnlyEnforceIf(active)


def _add_teacher_presence(
    state: _ScopeState,
    lunch_options_by_resource: Mapping[tuple[str, int, date], list[tuple[Any, int, int]]],
) -> None:
    """Apply the minimum hours and maximum gap per presence to the exact model.

    A required lunch designates exactly one free option per teacher and day; the
    designated choice splits the day into a morning and an afternoon presence.
    Without a lunch rule (or when dispensed) the whole day is one presence.
    """
    rules = {
        row.teacher_id: row
        for row in state.snapshot.teacher_presence
        if row.minimum_minutes is not None
    }
    if not rules:
        return
    editable, protected = _teacher_presence_occupancy(state)
    for teacher_id, school_date in sorted(set(editable) | set(protected)):
        rule = rules.get(teacher_id)
        if rule is None:
            continue
        slots = state.slots_by_day.get(school_date.weekday(), ())
        if not slots:
            continue
        by_position = dict(editable.get((teacher_id, school_date), {}))
        protected_positions = protected.get((teacher_id, school_date), set())
        tag = f"tp_{teacher_id}_{school_date.isoformat()}"
        own_lunch = state.snapshot.teacher_lunch_intervals(teacher_id, school_date)
        if rule.lunch_required and own_lunch:
            starts = [_slot_start_minutes(slot) for slot in slots]
            ends = [_slot_end_minutes(slot) for slot in slots]
            free_own_lunch = [
                (start, end)
                for start, end in own_lunch
                if not any(
                    starts[position] < end and start < ends[position]
                    for position in protected_positions
                )
            ]
            if not free_own_lunch:
                # A blocked own lunch is not free for teacher_presence._free; leave
                # the day to that check instead of forcing an infeasible split.
                continue
            choices = [
                (state.model.NewBoolVar(f"own_lunch_{tag}_{index}"), start, end)
                for index, (start, end) in enumerate(free_own_lunch)
            ]
            state.model.Add(sum(choice for choice, _start, _end in choices) == 1)
            for choice, option_start, option_end in choices:
                morning = [position for position, end in enumerate(ends) if end <= option_start]
                afternoon = [
                    position for position, start in enumerate(starts) if start >= option_end
                ]
                _add_presence_segment(
                    state,
                    rule,
                    slots,
                    morning,
                    by_position,
                    protected_positions,
                    tag=f"{tag}_{option_start}_own_am",
                    enforce=choice,
                    lunch=own_lunch,
                )
                _add_presence_segment(
                    state,
                    rule,
                    slots,
                    afternoon,
                    by_position,
                    protected_positions,
                    tag=f"{tag}_{option_start}_own_pm",
                    enforce=choice,
                    lunch=own_lunch,
                )
            continue
        if not rule.lunch_required or state.snapshot.lunch_rule is None:
            _add_presence_segment(
                state,
                rule,
                slots,
                range(len(slots)),
                by_position,
                protected_positions,
                tag=f"{tag}_day",
                enforce=None,
                lunch=own_lunch,
            )
            continue
        options = lunch_options_by_resource.get(("teacher", teacher_id, school_date), [])
        if not options:
            continue
        chosen = []
        for index, (flag, _start, _end) in enumerate(options):
            choice = state.model.NewBoolVar(f"choice_{tag}_{index}")
            state.model.Add(choice <= flag)
            chosen.append(choice)
        state.model.Add(sum(chosen) == 1)
        starts = [_slot_start_minutes(slot) for slot in slots]
        ends = [_slot_end_minutes(slot) for slot in slots]
        for choice, (_flag, option_start, option_end) in zip(chosen, options, strict=True):
            morning = [position for position, end in enumerate(ends) if end <= option_start]
            afternoon = [position for position, start in enumerate(starts) if start >= option_end]
            _add_presence_segment(
                state,
                rule,
                slots,
                morning,
                by_position,
                protected_positions,
                tag=f"{tag}_{option_start}_am",
                enforce=choice,
                lunch=own_lunch,
            )
            _add_presence_segment(
                state,
                rule,
                slots,
                afternoon,
                by_position,
                protected_positions,
                tag=f"{tag}_{option_start}_pm",
                enforce=choice,
                lunch=own_lunch,
            )


def _add_completion_measure(state: _ScopeState) -> None:
    model = state.model
    completing_classes = state.scope.completing_classes
    if not completing_classes:
        return
    completing = set(completing_classes)
    values: set[int] = {0, *state.scope.protected_days.values()}
    terms_by_class: dict[int, list[Any]] = {class_id: [] for class_id in completing_classes}
    for (assignment_id, period), variable in state.x.items():
        assignment = state.assignment_by_id[assignment_id]
        matched = [class_id for class_id in assignment.class_ids if class_id in completing]
        if not matched:
            continue
        day = (period.school_date - state.snapshot.origin).days
        values.add(day)
        term = day * variable
        for class_id in matched:
            terms_by_class[class_id].append(term)
    upper = max(values)
    for class_id in completing_classes:
        day_var = model.NewIntVar(0, upper, f"day_{class_id}")
        model.AddMaxEquality(
            day_var, [*terms_by_class[class_id], state.scope.protected_days.get(class_id, 0)]
        )
        state.days[class_id] = day_var
    for value in sorted(values):
        if value <= 0:
            continue
        flags = []
        for class_id, day in sorted(state.days.items()):
            flag = model.NewBoolVar(f"ge_{class_id}_{value}")
            model.Add(day >= value).OnlyEnforceIf(flag)
            model.Add(day <= value - 1).OnlyEnforceIf(flag.Not())
            flags.append(flag)
        count = model.NewIntVar(0, len(state.days), f"count_ge_{value}")
        model.Add(count == sum(flags))
        state.threshold_counts[value] = count


def _preference_terms(state: _ScopeState) -> list[Any]:
    """One dispreferred lesson counts its duration once, regardless of matches."""
    model = state.model
    terms: list[Any] = []
    for (assignment_id, period), variable in state.x.items():
        assignment = state.assignment_by_id[assignment_id]
        duration = period.duration_minutes
        if any(
            _soft_overlaps(state.snapshot, UnavailableResource.CLASS, class_id, period)
            for class_id in assignment.class_ids
        ) or _soft_overlaps(
            state.snapshot, UnavailableResource.TEACHER, assignment.teacher_id, period
        ):
            terms.append(duration * variable)
            continue
        room_flags = [
            state.room_choice[(assignment_id, period, room_id)]
            for room_id in state.rooms_of[(assignment_id, period)]
            if _soft_overlaps(state.snapshot, UnavailableResource.ROOM, room_id, period)
        ]
        if not room_flags:
            continue
        unfavourable = _or_expressions(
            model,
            f"unfavourable_{assignment_id}_{period.start_utc.isoformat()}",
            room_flags,
        )
        terms.append(duration * unfavourable)
    return terms


def _and_expressions(model: cp_model.CpModel, name: str, left: Any, right: Any) -> Any:
    if type(left) is int:
        return 0 if left == 0 else right
    if type(right) is int:
        return 0 if right == 0 else left
    result = model.NewBoolVar(name)
    model.Add(result <= left)
    model.Add(result <= right)
    model.Add(result >= left + right - 1)
    return result


def _run_start(model: cp_model.CpModel, name: str, current: Any, previous: Any) -> Any:
    if type(current) is int:
        if current == 0:
            return 0
        if type(previous) is int:
            return 1 if previous == 0 else 0
        return 1 - previous
    if type(previous) is int:
        return current if previous == 0 else 0
    result = model.NewBoolVar(name)
    model.Add(result <= current)
    model.Add(result <= 1 - previous)
    model.Add(result >= current - previous)
    return result


def _subject_together_occupancy(
    model: cp_model.CpModel,
    tag: str,
    hours: Sequence[tuple[int, int]],
    variables: Mapping[tuple[int, int], list[Any]],
    facts: frozenset[tuple[int, int]],
) -> list[Any]:
    return [
        1
        if interval in facts
        else _or_expressions(model, f"st_occ_{tag}_{position}", variables.get(interval, []))
        for position, interval in enumerate(hours)
    ]


def _subject_together_both_shifts(
    model: cp_model.CpModel,
    tag: str,
    shape: Any,
    hours: Sequence[tuple[int, int]],
    occupancy: Sequence[Any],
) -> Any:
    if shape.turns:
        turn_flags = []
        for index, (turn_start, turn_end) in enumerate(shape.turns):
            before = _or_expressions(
                model,
                f"st_before_{tag}_{index}",
                [occ for slot, occ in zip(hours, occupancy, strict=True) if slot[1] <= turn_start],
            )
            after = _or_expressions(
                model,
                f"st_after_{tag}_{index}",
                [occ for slot, occ in zip(hours, occupancy, strict=True) if slot[0] >= turn_end],
            )
            turn_flags.append(_and_expressions(model, f"st_both_{tag}_{index}", before, after))
        return _or_expressions(model, f"st_any_{tag}", turn_flags)
    if shape.lunch is not None:
        pairs = [
            _and_expressions(
                model,
                f"st_pair_{tag}_{left}_{right}",
                occupancy[left],
                occupancy[right],
            )
            for left in range(len(hours))
            for right in range(left + 1, len(hours))
            if shifts_apart(hours[left], hours[right], (shape,))
        ]
        return _or_expressions(model, f"st_both_{tag}", pairs)
    return 0


def _subject_together_day_expression(
    state: _ScopeState,
    assignment: Assignment,
    class_id: int,
    day: date,
    periods: Sequence[Period],
    facts: Sequence[tuple[int, int]],
) -> Any:
    fact_set = frozenset(facts)
    variables: dict[tuple[int, int], list[Any]] = defaultdict(list)
    for period in periods:
        variables[local_interval(period)].append(state.x[(assignment.assignment_id, period)])
    hours = sorted(fact_set | variables.keys())
    if len(hours) <= 1:
        return 0
    shape, slots = class_day_shape(state.snapshot, class_id, day)
    breakers = _run_slots(shape, slots)
    model = state.model
    tag = f"{assignment.assignment_id}_{class_id}_{day.isoformat()}"
    occupancy = _subject_together_occupancy(model, tag, hours, variables, fact_set)
    runs_expression: Any = 0
    for position, current in enumerate(occupancy):
        # Lessons never overlap, so a run starts exactly where no earlier lesson is adjacent.
        continued = _or_expressions(
            model,
            f"st_open_{tag}_{position}",
            [
                occupancy[earlier]
                for earlier in range(position)
                if adjacent(hours[earlier], hours[position], breakers)
            ],
        )
        runs_expression += _run_start(model, f"st_start_{tag}_{position}", current, continued)
    day_has_lesson = _or_expressions(model, f"st_day_{tag}", occupancy)
    extra_runs = runs_expression - day_has_lesson
    both_shifts = _subject_together_both_shifts(model, tag, shape, hours, occupancy)
    return extra_runs + both_shifts


def _subject_together_expression(state: _ScopeState) -> Any | None:
    """Priced split-subject measure for the exact model, in its configured level."""
    weights = state.snapshot.priority_weights
    if weights is None or weights.subject_together == 0:
        return None
    rules = state.snapshot.school_rules.block_rules if state.snapshot.school_rules else None
    fixed: dict[tuple[int, date], list[tuple[int, int]]] = defaultdict(list)
    for lesson in state.snapshot.protected_lessons:
        fixed[(lesson.assignment_id, lesson.period.school_date)].append(
            local_interval(lesson.period)
        )
    terms: list[Any] = []
    for assignment_id, row in sorted(state.scope.assignments.items()):
        assignment = state.assignment_by_id[assignment_id]
        by_day: dict[date, list[Period]] = defaultdict(list)
        for period in row.periods:
            by_day[period.school_date].append(period)
        for day, periods in sorted(by_day.items()):
            if rules is not None:
                limits = rules.limits_on(assignment_id, day)
                if limits is not None and limits.single_shift:
                    continue
            facts = fixed.get((assignment_id, day), ())
            for class_id in assignment.class_ids:
                measure = _subject_together_day_expression(
                    state, assignment, class_id, day, periods, facts
                )
                if type(measure) is int and measure == 0:
                    continue
                terms.append(measure)
    if not terms:
        return None
    price = PRIORITY_MULTIPLIERS[weights.subject_together] * UNIT_COSTS["subject_together"]
    return price * sum(terms)


def _room_disruption_expression(
    state: _ScopeState, room_cost: Callable[[Assignment, Period, int], int]
) -> Any | None:
    """Cost of using a room other than the published one at a published period."""
    terms: list[Any] = []
    for assignment_id, period in state.x.keys():
        assignment = state.assignment_by_id[assignment_id]
        for room_id in state.rooms_of[(assignment_id, period)]:
            cost = room_cost(assignment, period, room_id)
            if cost:
                terms.append(cost * state.room_choice[(assignment_id, period, room_id)])
    if not terms:
        return None
    return sum(terms)


def _gap_resource_rows(state, kind):
    groups: dict[tuple[int, date], dict[int, list[Any]]] = defaultdict(lambda: defaultdict(list))
    for (assignment_id, period), variable in state.x.items():
        assignment = state.assignment_by_id[assignment_id]
        resource_ids = [assignment.teacher_id] if kind == "teacher" else list(assignment.class_ids)
        position = state.position_of.get(period)
        if position is not None:
            for resource_id in resource_ids:
                groups[(resource_id, period.school_date)][position].append(variable)
    for lesson in state.snapshot.protected_lessons:
        assignment = state.assignment_by_id.get(lesson.assignment_id)
        if assignment is None:
            continue
        if (
            state.scope.week is not None
            and week_index(state.snapshot.origin, lesson.period) != state.scope.week
        ):
            continue
        resource_ids = (
            [lesson.teacher_id or assignment.teacher_id]
            if kind == "teacher"
            else list(assignment.class_ids)
        )
        position = _slot_position(state.slots_by_day, lesson.period)
        if position is not None:
            for resource_id in resource_ids:
                groups[(resource_id, lesson.period.school_date)][position].append(1)
    return groups


def _resource_gap_terms(state, kind, resource_id, school_date, by_position):
    model = state.model
    slots = state.slots_by_day.get(school_date.weekday(), ())
    if len(slots) < 3:
        return []
    occupancies = {
        position: _or_expressions(
            model,
            f"{kind}_occ_{resource_id}_{school_date.isoformat()}_{position}",
            by_position.get(position, []),
        )
        for position in range(len(slots))
    }
    own_lunch = (
        state.snapshot.teacher_lunch_intervals(resource_id, school_date)
        if kind == "teacher"
        else ()
    )
    return _add_gap_terms(
        model,
        slots,
        occupancies,
        occupancies,
        own_lunch,
        prefix=f"{kind}_{resource_id}_{school_date.isoformat()}",
    )


def _gap_expression(state: _ScopeState, kind: str) -> Any | None:
    groups = _gap_resource_rows(state, kind)
    terms = []
    for (resource_id, school_date), by_position in sorted(groups.items()):
        terms.extend(_resource_gap_terms(state, kind, resource_id, school_date, by_position))
    if not terms:
        return None
    return sum(terms)


def _evidence_order(record: _StageRecord) -> tuple:
    rank = _COMPONENT_ORDER[record.stage.split(":", 1)[0]]
    if rank == 0:
        return (rank, -(record.threshold or 0), -(record.window or 0))
    return (rank, 0, -(record.window or 0))


def _room_continuity_expression(state: _ScopeState) -> Any:
    """Exact room count while temporal choices are still free in one scope."""
    pairs: dict[tuple[int, int], dict[int, list[Any]]] = {}
    for assignment_id, row in sorted(state.scope.assignments.items()):
        assignment = state.assignment_by_id[assignment_id]
        for period in row.periods:
            for room_id in state.rooms_of[(assignment_id, period)]:
                variable = state.room_choice[(assignment_id, period, room_id)]
                for class_id in assignment.class_ids:
                    pair = (class_id, assignment.subject_id)
                    pairs.setdefault(pair, {}).setdefault(room_id, []).append(variable)
    for lesson in state.snapshot.protected_lessons:
        assignment = state.assignment_by_id.get(lesson.assignment_id)
        if assignment is not None:
            for class_id in assignment.class_ids:
                pair = (class_id, assignment.subject_id)
                pairs.setdefault(pair, {}).setdefault(lesson.room_id, []).append(1)
    return sum(
        sum(
            _or_expressions(state.model, f"used_{pair}_{room}", values)
            for room, values in rooms.items()
        )
        - 1
        for pair, rooms in pairs.items()
    )


def _assemble_evidence(
    records: list[_StageRecord], *, objective_scope: str, stop_reason: str
) -> SearchEvidence:
    ordered = sorted(records, key=_evidence_order)
    if stop_reason == STOP_SAFETY:
        # An interrupted stage may have no record. Later window/room proofs
        # cannot bridge that missing priority; conservatively certify no prefix.
        ordered = [replace(record, proven=False) for record in ordered]
    certified = 0
    for record in ordered:
        if not record.proven:
            break
        certified += 1
    stages = tuple(
        StageEvidence(
            stage=record.stage,
            value=record.value,
            proven=record.proven,
            reused=record.reused,
        )
        for record in ordered
    )
    return SearchEvidence(
        objective_scope=objective_scope,
        stages=stages,
        certified_stages=certified,
        stop_reason=stop_reason,
    )


def _extract_selections(state: _ScopeState, solver: cp_model.CpSolver) -> dict[int, list]:
    selections: dict[int, list[tuple[Period, int, int]]] = defaultdict(list)
    for (assignment_id, period), variable in state.x.items():
        if solver.Value(variable) != 1:
            continue
        room_id = next(
            room
            for room in state.rooms_of[(assignment_id, period)]
            if solver.Value(state.room_choice[(assignment_id, period, room)]) == 1
        )
        credit = (
            period.duration_minutes
            if (assignment_id, period) not in state.waste
            else period.duration_minutes - solver.Value(state.waste[(assignment_id, period)])
        )
        selections[assignment_id].append((period, room_id, credit))
    return selections


def _solve_with_cancellation(
    solver: cp_model.CpSolver,
    model: cp_model.CpModel,
    should_cancel: Callable[[], bool] | None,
) -> int:
    if should_cancel is not None and should_cancel():
        return cp_model.UNKNOWN
    return solve_with_cancellation(lambda: solver.Solve(model), solver.StopSearch, should_cancel)


def _solve_scope(
    state: _ScopeState,
    *,
    deadline: float,
    solver: cp_model.CpSolver,
    stop_at_first_complete: bool = False,
    optimize_room_continuity: bool = False,
    should_cancel: Callable[[], bool] | None = None,
    room_cost: Callable[[Assignment, Period, int], int] | None = None,
) -> tuple[str, dict[int, list] | None, list[_StageRecord], str]:
    """Solve one window: completion thresholds, freeze, then subordinate stages."""
    model = state.model
    records: list[_StageRecord] = []
    selections: dict[int, list] | None = None
    stop_reason = STOP_OPTIMAL
    window = state.scope.week
    solver.parameters.stop_after_first_solution = stop_at_first_complete

    def run_solve(stage: str):
        diagnostics.phase_started("PLACEMENT_SOLVE", window=window, stage=stage)
        started = monotonic()
        result = _solve_with_cancellation(solver, model, should_cancel)
        diagnostics.phase_finished(
            "PLACEMENT_SOLVE",
            window=window,
            stage=stage,
            started_at=started,
            status=solver.StatusName(result),
        )
        return result

    if should_cancel is not None and should_cancel():
        return STATUS_CANCELLED, None, records, "CANCELLED"
    model.remove_all_names()
    pre_solve_budget = deadline - monotonic()
    if pre_solve_budget > MIN_STAGE_SECONDS:
        model.Minimize(0)
        # Feasibility comes before the lexicographic quality stages. A window
        # that cannot find any selection is worth less than a lower-quality one,
        # so the probe gets a real share of the window instead of a fixed 2s.
        solver.parameters.max_time_in_seconds = (
            pre_solve_budget
            if stop_at_first_complete
            else min(pre_solve_budget, max(2.0, pre_solve_budget * 0.5))
        )
        pre_status = run_solve("FEASIBILITY")
        if should_cancel is not None and should_cancel():
            return STATUS_CANCELLED, None, records, "CANCELLED"
        if pre_status == cp_model.INFEASIBLE:
            return STATUS_INFEASIBLE, None, records, STOP_SAFETY
        if pre_status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            selections = _extract_selections(state, solver)

    if should_cancel is not None and should_cancel():
        return STATUS_CANCELLED, None, records, "CANCELLED"
    if stop_at_first_complete:
        if selections is None:
            return STATUS_INCONCLUSIVE, None, records, STOP_SAFETY
        return STATUS_COMPLETE, selections, records, STOP_FEASIBLE

    def run_stages(stages: list[tuple[str, Any, int | None]]) -> str:
        nonlocal selections, stop_reason
        for name, expression, threshold in stages:
            if should_cancel is not None and should_cancel():
                return "CANCELLED"
            remaining = deadline - monotonic()
            if remaining <= MIN_STAGE_SECONDS:
                stop_reason = STOP_SAFETY
                return "INTERRUPTED"
            model.Minimize(expression)
            solver.parameters.max_time_in_seconds = remaining
            status = run_solve(name)
            if should_cancel is not None and should_cancel():
                return "CANCELLED"
            if status == cp_model.INFEASIBLE and selections is None:
                return "INFEASIBLE"
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                stop_reason = STOP_SAFETY
                return "INTERRUPTED"
            value = int(round(solver.ObjectiveValue()))
            proven = status == cp_model.OPTIMAL
            records.append(
                _StageRecord(
                    stage=name,
                    value=value,
                    proven=proven,
                    window=state.scope.week,
                    threshold=threshold,
                )
            )
            if not proven and stop_reason == STOP_OPTIMAL:
                stop_reason = STOP_FEASIBLE
            selections = _extract_selections(state, solver)
            model.Add(expression == value)
        return "OK"

    if should_cancel is not None and should_cancel():
        return STATUS_CANCELLED, None, records, "CANCELLED"
    thresholds = [
        (f"{STAGE_THRESHOLD}:{value}", expression, value)
        for value, expression in sorted(state.threshold_counts.items(), reverse=True)
    ]
    if thresholds:
        threshold_status = run_stages(thresholds)
        if threshold_status == "CANCELLED":
            return STATUS_CANCELLED, None, records, "CANCELLED"
        if threshold_status == "INFEASIBLE":
            return STATUS_INFEASIBLE, None, records, STOP_SAFETY
        if threshold_status == "INTERRUPTED":
            if selections is None:
                return STATUS_INCONCLUSIVE, None, records, STOP_SAFETY
            return STATUS_COMPLETE, selections, records, stop_reason
    for expression in state.threshold_counts.values():
        model.Add(expression == solver.Value(expression))
    subordinate: list[tuple[str, Any, int | None]] = []
    if room_cost is not None:
        room_disruption = _room_disruption_expression(state, room_cost)
        if room_disruption is not None:
            subordinate.append((STAGE_ROOM_DISRUPTION, room_disruption, None))
    if state.short_blocks:
        subordinate.append((STAGE_BLOCK_SIZE, sum(state.short_blocks), None))
    if state.minimum_shortfalls:
        subordinate.append((STAGE_TEACHER_MINIMUM, sum(state.minimum_shortfalls), None))
    teacher_gaps = _gap_expression(state, "teacher")
    if teacher_gaps is not None:
        subordinate.append((STAGE_TEACHER_GAPS, teacher_gaps, None))
    class_gaps = _gap_expression(state, "class")
    if class_gaps is not None:
        subordinate.append((STAGE_CLASS_GAPS, class_gaps, None))
    if state.x:
        terms = _preference_terms(state)
        if terms:
            subordinate.append((STAGE_PREFERENCES, sum(terms), None))
    subject_together = _subject_together_expression(state)
    if subject_together is not None:
        subordinate.append((STAGE_SUBJECT_TOGETHER, subject_together, None))
    if optimize_room_continuity:
        subordinate.append((STAGE_ROOM_CHANGES, _room_continuity_expression(state), None))
    if subordinate or selections is None:
        # Subordinate expressions may have created named auxiliary variables.
        model.remove_all_names()
    if not subordinate and selections is None:
        remaining = deadline - monotonic()
        if remaining <= MIN_STAGE_SECONDS:
            return STATUS_INCONCLUSIVE, None, records, STOP_SAFETY
        model.Minimize(0)
        solver.parameters.max_time_in_seconds = remaining
        status = run_solve("FEASIBILITY")
        if should_cancel is not None and should_cancel():
            return STATUS_CANCELLED, None, records, "CANCELLED"
        if status == cp_model.INFEASIBLE:
            return STATUS_INFEASIBLE, None, records, STOP_SAFETY
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return STATUS_INCONCLUSIVE, None, records, STOP_SAFETY
        selections = _extract_selections(state, solver)
        return STATUS_COMPLETE, selections, records, stop_reason
    subordinate_status = run_stages(subordinate)
    if subordinate_status == "CANCELLED":
        return STATUS_CANCELLED, None, records, "CANCELLED"
    if subordinate_status == "INFEASIBLE" and selections is None:
        return STATUS_INFEASIBLE, None, records, STOP_SAFETY
    if selections is None:
        return STATUS_INCONCLUSIVE, None, records, STOP_SAFETY
    return STATUS_COMPLETE, selections, records, stop_reason


def _room_change_value(
    lessons: Sequence[Any],
    assignment_by_id: Mapping[int, Assignment],
    rooms: Mapping[int, int],
) -> int:
    pairs: dict[tuple[int, int], set[int]] = defaultdict(set)
    for lesson in lessons:
        assignment = assignment_by_id.get(lesson.assignment_id)
        if assignment is None:
            continue
        for class_id in assignment.class_ids:
            pairs[(class_id, assignment.subject_id)].add(rooms[lesson.lesson_id])
    return sum(max(0, len(values) - 1) for values in pairs.values())


def _optimize_rooms(
    snapshot: PlanningSnapshot,
    candidate: CandidateSchedule,
    *,
    deadline: float,
    num_workers: int,
    random_seed: int,
    should_cancel: Callable[[], bool] | None = None,
    room_cost: Callable[[Assignment, Period, int], int] | None = None,
) -> tuple[CandidateSchedule, _StageRecord]:
    room_start = monotonic()
    lessons = candidate.lessons
    lesson_by_id = {lesson.lesson_id: lesson for lesson in lessons}
    protected_ids = {lesson.lesson_id for lesson in snapshot.protected_lessons}
    assignment_by_id = {row.assignment_id: row for row in snapshot.assignments}
    fixed: dict[int, int] = {}
    variable_rooms: dict[int, tuple[int, ...]] = {}
    current_rooms = {row.lesson_id: row.room_id for row in lessons}
    for lesson in lessons:
        if lesson.lesson_id in protected_ids:
            fixed[lesson.lesson_id] = lesson.room_id
            continue
        assignment = assignment_by_id.get(lesson.assignment_id)
        rooms = available_rooms(snapshot, assignment, lesson.period) if assignment else ()
        if assignment is not None:
            rooms = rooms_in_current_building(
                snapshot, assignment, lesson.period, rooms, lesson.room_id
            )
        if lesson.room_id not in rooms:
            return candidate, _StageRecord(
                stage=STAGE_ROOM_CHANGES,
                value=_room_change_value(lessons, assignment_by_id, current_rooms),
                proven=False,
                window=None,
            )
        if len(rooms) == 1:
            fixed[lesson.lesson_id] = rooms[0]
        else:
            variable_rooms[lesson.lesson_id] = rooms
    if not variable_rooms:
        value = _room_change_value(lessons, assignment_by_id, current_rooms)
        return candidate, _StageRecord(
            stage=STAGE_ROOM_CHANGES,
            value=value,
            proven=value == 0,
            window=None,
        )
    model = cp_model.CpModel()
    diagnostics.phase_started("ROOMS")
    choice = {
        (lesson_id, room_id): model.NewBoolVar(f"room_{lesson_id}_{room_id}")
        for lesson_id, rooms in variable_rooms.items()
        for room_id in rooms
    }
    for lesson_id, rooms in variable_rooms.items():
        model.Add(sum(choice[(lesson_id, room_id)] for room_id in rooms) == 1)
    exclusive: dict[int, list[tuple[Period, Any]]] = defaultdict(list)
    for lesson in lessons:
        for room_id in (
            (current_rooms[lesson.lesson_id],)
            if lesson.lesson_id in fixed
            else variable_rooms[lesson.lesson_id]
        ):
            exclusive[room_id].append(
                (
                    lesson.period,
                    choice[(lesson.lesson_id, room_id)]
                    if lesson.lesson_id in variable_rooms
                    else 1,
                )
            )
    for room_id, rows in exclusive.items():
        if room_id not in snapshot.shared_room_ids:
            _add_resource_exclusivity(model, rows)

    room_preference = 0
    for lesson in lessons:
        assignment = assignment_by_id.get(lesson.assignment_id)
        if assignment is None:
            continue
        if any(
            _soft_overlaps(snapshot, UnavailableResource.CLASS, class_id, lesson.period)
            for class_id in assignment.class_ids
        ) or _soft_overlaps(
            snapshot,
            UnavailableResource.TEACHER,
            lesson.teacher_id or assignment.teacher_id,
            lesson.period,
        ):
            # Its cost is constant whatever room is chosen.
            continue
        rooms = (
            (current_rooms[lesson.lesson_id],)
            if lesson.lesson_id in fixed
            else variable_rooms[lesson.lesson_id]
        )
        for room_id in rooms:
            if not _soft_overlaps(snapshot, UnavailableResource.ROOM, room_id, lesson.period):
                continue
            weight = lesson.period.duration_minutes
            if lesson.lesson_id in fixed:
                room_preference += weight
            else:
                room_preference += weight * choice[(lesson.lesson_id, room_id)]

    continuity_terms: dict[tuple[tuple[int, int], int], list[Any]] = defaultdict(list)
    for lesson in lessons:
        assignment = assignment_by_id.get(lesson.assignment_id)
        if assignment is None:
            continue
        rooms = (
            (current_rooms[lesson.lesson_id],)
            if lesson.lesson_id in fixed
            else variable_rooms[lesson.lesson_id]
        )
        for room_id in rooms:
            for class_id in assignment.class_ids:
                continuity_terms[((class_id, assignment.subject_id), room_id)].append(
                    choice[(lesson.lesson_id, room_id)] if lesson.lesson_id in variable_rooms else 1
                )
    used_by_pair: dict[tuple[int, int], list[Any]] = defaultdict(list)
    for (pair_key, room_id), terms in sorted(continuity_terms.items()):
        used_by_pair[pair_key].append(
            _or_expressions(model, f"used_{pair_key[0]}_{pair_key[1]}_{room_id}", terms)
        )
    continuity_expressions = []
    for pair_key, used in sorted(used_by_pair.items()):
        if len(used) < 2:
            continue
        excess = model.NewIntVar(0, len(used), f"continuity_{pair_key[0]}_{pair_key[1]}")
        model.Add(excess >= sum(used) - 1)
        model.Add(excess >= 0)
        model.Add(excess <= len(used))
        continuity_expressions.append(excess)

    diagnostics.model_built("ROOMS", model)
    model.remove_all_names()
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = num_workers
    solver.parameters.random_seed = random_seed
    proven = True
    stages: list[Any] = []
    if room_cost is not None:
        disruption_terms: list[Any] = []
        for lesson_id, rooms in sorted(variable_rooms.items()):
            lesson = lesson_by_id[lesson_id]
            assignment = assignment_by_id.get(lesson.assignment_id)
            if assignment is None:
                continue
            for room_id in rooms:
                cost = room_cost(assignment, lesson.period, room_id)
                if cost:
                    disruption_terms.append(cost * choice[(lesson_id, room_id)])
        if disruption_terms:
            stages.append(sum(disruption_terms))
    if not (type(room_preference) is int and room_preference == 0):
        stages.append(room_preference)
    if continuity_expressions:
        stages.append(sum(continuity_expressions))
    if stages:
        incumbent = None
        for stage_index, expression in enumerate(stages):
            remaining = deadline - monotonic()
            if remaining <= MIN_STAGE_SECONDS:
                proven = False
                break
            model.Minimize(expression)
            solver.parameters.max_time_in_seconds = remaining
            diagnostics.phase_started("ROOMS", stage=f"STAGE_{stage_index}")
            solve_start = monotonic()
            status = _solve_with_cancellation(solver, model, should_cancel)
            diagnostics.phase_finished(
                "ROOMS",
                stage=f"STAGE_{stage_index}",
                started_at=solve_start,
                status=solver.StatusName(status),
            )
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                proven = False
                break
            if status != cp_model.OPTIMAL:
                proven = False
            model.Add(expression == int(round(solver.ObjectiveValue())))
            incumbent = {
                lesson_id: next(
                    room_id for room_id in rooms if solver.Value(choice[(lesson_id, room_id)]) == 1
                )
                for lesson_id, rooms in variable_rooms.items()
            }
        if incumbent is not None:
            current_rooms = {**current_rooms, **incumbent}
    candidate = replace(
        candidate,
        lessons=tuple(replace(row, room_id=current_rooms[row.lesson_id]) for row in lessons),
    )
    diagnostics.phase_finished("ROOMS", started_at=room_start, status=STAGE_ROOM_CHANGES)
    return candidate, _StageRecord(
        stage=STAGE_ROOM_CHANGES,
        value=_room_change_value(lessons, assignment_by_id, current_rooms),
        # Fixed temporal positions only prove a global room optimum at zero.
        proven=proven and _room_change_value(lessons, assignment_by_id, current_rooms) == 0,
        window=None,
    )


MAX_ROOM_REFINEMENT_MOVES = 50


def _quality_vector(snapshot: PlanningSnapshot, candidate: CandidateSchedule):
    return measure_initial_quality(snapshot, candidate).vector(
        origin=snapshot.origin, preferred_end_date=snapshot.preferred_end_date
    )


def _replace_lesson(candidate: CandidateSchedule, lesson: ScheduledLesson) -> CandidateSchedule:
    return replace(
        candidate,
        lessons=tuple(
            sorted(
                (lesson if row.lesson_id == lesson.lesson_id else row for row in candidate.lessons),
                key=lambda row: (row.period.school_date, row.period.start_local, row.lesson_id),
            )
        ),
    )


def _refine_room_positions(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    candidate: CandidateSchedule,
    *,
    deadline: float,
    quality_of: Callable[[CandidateSchedule], Any] | None = None,
) -> CandidateSchedule:
    """Reopen same-week positions that allow an avoidable room change.

    A trial is accepted only when the full quality vector improves
    lexicographically, so completion, gaps and preferences never degrade. The
    caller may supply the adaptive recovery vector so repair never trades away
    its own priorities.
    """
    vector_of = quality_of or (lambda row: _quality_vector(snapshot, row))
    assignments = {row.assignment_id: row for row in snapshot.assignments}
    eligible = {
        row.assignment_id: eligible_periods(snapshot, row, periods) for row in snapshot.assignments
    }
    protected_ids = {row.lesson_id for row in snapshot.protected_lessons}
    current = candidate
    current_vector = vector_of(current)
    moves = 0
    improved = True
    while improved and moves < MAX_ROOM_REFINEMENT_MOVES and monotonic() < deadline:
        improved = False
        for lesson in sorted(
            current.lessons,
            key=lambda row: (row.assignment_id, row.period.start_utc, row.lesson_id),
        ):
            if lesson.lesson_id in protected_ids or monotonic() >= deadline:
                continue
            assignment = assignments.get(lesson.assignment_id)
            if assignment is None:
                continue
            week = week_index(snapshot.origin, lesson.period)
            for period in eligible.get(assignment.assignment_id, ()):
                if (
                    week_index(snapshot.origin, period) != week
                    or period.duration_minutes != lesson.period.duration_minutes
                    or period == lesson.period
                ):
                    continue
                for room_id in available_rooms(snapshot, assignment, period):
                    if monotonic() >= deadline:
                        break
                    trial = _replace_lesson(
                        current, replace(lesson, period=period, room_id=room_id)
                    )
                    if not validate_candidate(snapshot, trial).valid:
                        continue
                    vector = vector_of(trial)
                    if vector < current_vector:
                        current, current_vector = trial, vector
                        moves += 1
                        improved = True
                        break
                if improved:
                    break
            if improved:
                break
    return current


def _verify_materialization(
    snapshot: PlanningSnapshot,
    selections: Mapping[int, list[tuple[Period, int, int]]],
    distribution: QuotaDistribution,
) -> str | None:
    counts: Counter = Counter()
    for assignment_id, rows in selections.items():
        for period, _room, _credit in rows:
            counts[
                (assignment_id, week_index(snapshot.origin, period), period.duration_minutes)
            ] += 1
    expected = dict(distribution.counts)
    if dict(counts) != expected:
        differences = sorted(
            (key, counts.get(key, 0), expected.get(key, 0))
            for key in set(counts) | set(expected)
            if counts.get(key, 0) != expected.get(key, 0)
        )
        return f"period counts do not match the annual distribution: {differences[:4]}"
    for assignment_id, (week, duration) in distribution.final_groups.items():
        rows = sorted(selections.get(assignment_id, ()), key=lambda row: row[0].start_utc)
        if not rows:
            return "the final group has no materialized lesson"
        last = rows[-1][0]
        if week_index(snapshot.origin, last) != week or last.duration_minutes != duration:
            return "the partial lesson is not in the final group"
    return None


def _objective_days(snapshot: PlanningSnapshot, candidate: CandidateSchedule) -> int:
    if not candidate.lessons:
        return 0
    return max((lesson.period.school_date - snapshot.origin).days for lesson in candidate.lessons)


def solve_placement(
    snapshot: PlanningSnapshot,
    periods: tuple[Period, ...],
    *,
    distribution: QuotaDistribution | None = None,
    time_limit_seconds: float = 10.0,
    num_workers: int = 1,
    random_seed: int = 1,
    reuse: dict | None = None,
    cache_salt: str = "",
    should_cancel: Callable[[], bool] | None = None,
    quality_of: Callable[[CandidateSchedule], Any] | None = None,
    room_cost: Callable[[Assignment, Period, int], int] | None = None,
    stop_at_first_complete: bool = False,
) -> PlacementOutcome:
    if type(snapshot) is not PlanningSnapshot:
        raise ValueError("Placement needs a planning snapshot.")
    if time_limit_seconds <= 0:
        raise ValueError("The time limit must be positive.")
    if num_workers < 1:
        raise ValueError("At least one worker is required.")
    start = monotonic()
    deadline = start + time_limit_seconds
    if distribution is None:
        scopes = (_unrestricted_scope(snapshot, periods),)
        objective_scope = OBJECTIVE_SCOPE_UNRESTRICTED
    else:
        scopes = _window_scopes(snapshot, periods, distribution)
        objective_scope = OBJECTIVE_SCOPE_CONDITIONAL
    combined: dict[int, list] = defaultdict(list)
    records: list[_StageRecord] = []
    statistics = {
        "windows": len(scopes),
        "variables": 0,
        "build_ms": 0,
        "solve_ms": 0,
        "room_ms": 0,
    }
    cache = {} if reuse is None else reuse
    global_stop = STOP_OPTIMAL
    incomplete = False
    optimize_room_continuity = len(scopes) == 1 and not stop_at_first_complete
    has_role_cap = any(not role.protected for role in snapshot.teacher_roles)
    if has_role_cap:
        # ponytail: forward greedy role_usage across week windows that straddle an
        # ISO week can pick an earlier selection that starves a later window in the
        # same ISO week; search retries other distributions. Upgrade to shared
        # ISO-week variables across windows if a school hits that ceiling.
        ordered_scopes = sorted(
            scopes, key=lambda row: (row.week is None, row.week if row.week is not None else 0)
        )
    else:
        ordered_scopes = sorted(scopes, key=lambda row: -(row.week or 0))
    has_class_cap = max_week_minutes(snapshot) is not None
    if has_class_cap:
        # The class week cap carries usage forward the same way.
        ordered_scopes = sorted(
            scopes, key=lambda row: (row.week is None, row.week if row.week is not None else 0)
        )
    role_usage: dict[tuple[int, tuple[int, int]], int] = defaultdict(int)
    class_usage: dict[tuple[int, tuple[int, int]], int] = defaultdict(int)
    teacher_weeks = TeacherWeeks.of(snapshot.school_rules)
    if teacher_weeks is not None:
        # Days and minutes carry forward across the windows of one ISO week.
        ordered_scopes = sorted(
            scopes, key=lambda row: (row.week is None, row.week if row.week is not None else 0)
        )
        teacher_weeks.add_lessons(
            snapshot.protected_lessons, {row.assignment_id: row for row in snapshot.assignments}
        )
    reserve = min(2.0, max(0.0, deadline - start) * 0.1)

    def remember_role_usage(selections: Mapping[int, Sequence]) -> None:
        if not (has_role_cap or has_class_cap or teacher_weeks is not None):
            return
        assignments = {row.assignment_id: row for row in snapshot.assignments}
        for assignment_id, rows in selections.items():
            assignment = assignments.get(assignment_id)
            if assignment is None:
                continue
            for period, _room, _credit in rows:
                if teacher_weeks is not None:
                    teacher_weeks.add(
                        assignment.teacher_id,
                        assignment.class_ids,
                        period.school_date,
                        period.duration_minutes,
                    )
                week = iso_week_of(period.school_date)
                if has_role_cap:
                    role_usage[(assignment.teacher_id, week)] += period.duration_minutes
                if has_class_cap:
                    for class_id in assignment.class_ids:
                        class_usage[(class_id, week)] += period.duration_minutes

    lunch_salt = _lunch_cache_salt(snapshot, cache_salt)
    try:
        for index, scope in enumerate(ordered_scopes):
            if should_cancel is not None and should_cancel():
                return PlacementOutcome(
                    STATUS_CANCELLED,
                    None,
                    None,
                    monotonic() - start,
                    objective_scope,
                    statistics,
                    message="The request was cancelled before the next window.",
                )
            now = monotonic()
            remaining = deadline - reserve - now
            if remaining <= MIN_STAGE_SECONDS:
                global_stop = STOP_SAFETY
                incomplete = True
                break
            window_deadline = now + remaining / (len(ordered_scopes) - index)
            scope_salt = lunch_salt
            if has_role_cap:
                scope_weeks = {
                    (row.assignment.teacher_id, iso_week_of(period.school_date))
                    for row in scope.assignments.values()
                    for period in row.periods
                }
                relevant_usage = tuple(
                    sorted(
                        (key, value)
                        for key, value in role_usage.items()
                        if key in scope_weeks and value
                    )
                )
                scope_salt = f"{scope_salt}|role_usage:{relevant_usage}"
            taken = class_usage
            if has_class_cap:
                # Later windows of a shared ISO week keep what the annual plan gave them.
                if distribution is not None and scope.week is not None:
                    taken = class_usage.copy()
                    for (class_id, week, window), minutes in distribution.class_iso_minutes.items():
                        if window > scope.week:
                            taken[(class_id, week)] += minutes
                scope_weeks = {
                    (class_id, iso_week_of(period.school_date))
                    for row in scope.assignments.values()
                    for class_id in row.assignment.class_ids
                    for period in row.periods
                }
                used = sorted((k, v) for k, v in taken.items() if k in scope_weeks and v)
                scope_salt = f"{scope_salt}|class_usage:{used}"
            if teacher_weeks is not None:
                scope_salt = f"{scope_salt}|teacher_weeks:{teacher_weeks.state()}"
            cache_key = _scope_cache_key(scope, scope_salt)
            cached = cache.get(cache_key)
            if (
                cached is not None
                and cached.room_continuity == optimize_room_continuity
                and all(record.proven for record in cached.records)
            ):
                records.extend(replace(record, reused=True) for record in cached.records)
                remember_role_usage(cached.selections)
                for assignment_id, rows in cached.selections.items():
                    combined[assignment_id].extend(rows)
                continue
            estimated = _estimated_variables(scope, snapshot)
            if estimated > MAX_PLACEMENT_VARIABLES:
                diagnostics.model_too_large(
                    "PLACEMENT", estimated, MAX_PLACEMENT_VARIABLES, window=scope.week
                )
                statistics["oversized_scopes"] = statistics.get("oversized_scopes", 0) + 1
                return PlacementOutcome(
                    STATUS_INCONCLUSIVE,
                    None,
                    None,
                    monotonic() - start,
                    objective_scope,
                    statistics,
                    message="The exact placement model exceeds the worker memory budget.",
                )
            build_start = monotonic()
            diagnostics.phase_started("PLACEMENT", window=scope.week)
            usage = {"class_usage": taken} if taken else {}
            if teacher_weeks is not None:
                usage["teacher_weeks"] = teacher_weeks
            state = (
                _build_scope_state(snapshot, scope, role_usage, **usage)
                if role_usage
                else _build_scope_state(snapshot, scope, **usage)
            )
            diagnostics.model_built("PLACEMENT", state.model, window=scope.week)
            statistics["build_ms"] += int((monotonic() - build_start) * 1000)
            statistics["variables"] += len(state.model.Proto().variables)
            solver = cp_model.CpSolver()
            solver.parameters.num_search_workers = num_workers
            solver.parameters.random_seed = random_seed
            solve_start = monotonic()
            status, selections, scope_records, stop_reason = _solve_scope(
                state,
                deadline=window_deadline,
                solver=solver,
                optimize_room_continuity=optimize_room_continuity,
                should_cancel=should_cancel,
                room_cost=room_cost,
                stop_at_first_complete=stop_at_first_complete,
            )
            statistics["solve_ms"] += int((monotonic() - solve_start) * 1000)
            if selections is not None and "first_candidate_ms" not in statistics:
                statistics["first_candidate_ms"] = int((monotonic() - start) * 1000)
            records.extend(scope_records)
            if (
                selections is not None
                and stop_reason == STOP_OPTIMAL
                and all(record.proven for record in scope_records)
            ):
                cache[cache_key] = _CachedWindow(
                    selections={key: tuple(rows) for key, rows in selections.items()},
                    records=tuple(scope_records),
                    room_continuity=optimize_room_continuity,
                )
            if status == STATUS_CANCELLED:
                return PlacementOutcome(
                    STATUS_CANCELLED,
                    None,
                    None,
                    monotonic() - start,
                    objective_scope,
                    statistics,
                    message="The request was cancelled during the search.",
                )
            if status == STATUS_INFEASIBLE:
                return PlacementOutcome(
                    STATUS_INFEASIBLE,
                    None,
                    None,
                    monotonic() - start,
                    objective_scope,
                    statistics,
                    message="The detailed model is infeasible for this distribution.",
                )
            if selections is None:
                global_stop = STOP_SAFETY
                incomplete = True
                break
            if stop_reason == STOP_SAFETY:
                global_stop = STOP_SAFETY
            elif stop_reason != STOP_OPTIMAL and global_stop == STOP_OPTIMAL:
                global_stop = stop_reason
            remember_role_usage(selections)
            for assignment_id, rows in selections.items():
                combined[assignment_id].extend(rows)
            del state, solver
    except NoEligiblePeriodsError as error:
        return PlacementOutcome(
            STATUS_INFEASIBLE,
            None,
            None,
            monotonic() - start,
            objective_scope,
            statistics,
            message=str(error),
        )
    if incomplete:
        return PlacementOutcome(
            STATUS_INCONCLUSIVE,
            None,
            None,
            monotonic() - start,
            objective_scope,
            statistics,
            evidence=_assemble_evidence(
                records, objective_scope=objective_scope, stop_reason=global_stop
            ),
            message="The search stopped before a complete candidate.",
        )
    if distribution is not None:
        mismatch = _verify_materialization(snapshot, combined, distribution)
        if mismatch is not None:
            return PlacementOutcome(
                STATUS_FAILED,
                None,
                None,
                monotonic() - start,
                objective_scope,
                statistics,
                message=mismatch,
            )
    candidate = repair_class_days(
        snapshot,
        periods,
        _build_candidate(snapshot, combined),
        deadline=deadline,
        should_cancel=should_cancel,
        weights=snapshot.priority_weights,
    )
    room_start = monotonic()
    if not optimize_room_continuity and not stop_at_first_complete:
        candidate, room_record = _optimize_rooms(
            snapshot,
            candidate,
            deadline=deadline,
            num_workers=num_workers,
            random_seed=random_seed,
            room_cost=room_cost,
            should_cancel=should_cancel,
        )
        if should_cancel is not None and should_cancel():
            return PlacementOutcome(
                STATUS_CANCELLED,
                None,
                None,
                monotonic() - start,
                objective_scope,
                statistics,
                message="The request was cancelled during room optimization.",
            )
        if room_record.value > 0 and deadline - monotonic() > MIN_STAGE_SECONDS:
            refined = _refine_room_positions(
                snapshot, periods, candidate, deadline=deadline, quality_of=quality_of
            )
            if refined != candidate:
                candidate = refined
                room_value = measure_initial_quality(snapshot, candidate).room_change_cost
                room_record = replace(room_record, value=room_value, proven=room_value == 0)
        records.append(room_record)
        if not room_record.proven and global_stop == STOP_OPTIMAL:
            global_stop = STOP_FEASIBLE
    statistics["room_ms"] += int((monotonic() - room_start) * 1000)
    return PlacementOutcome(
        STATUS_PARTIAL if candidate.unplaced else STATUS_COMPLETE,
        candidate,
        _objective_days(snapshot, candidate),
        monotonic() - start,
        objective_scope,
        statistics,
        evidence=_assemble_evidence(
            records, objective_scope=objective_scope, stop_reason=global_stop
        ),
    )
