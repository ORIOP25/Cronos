"""Joint physical eligibility, residual demand and aggregate capacity checks.

Pure domain logic: no clock, database, solver or environment access. The same
rules feed the necessary-capacity precheck, the annual relaxation and the
detailed placement, so a period that the validator rejects can never become a
placement candidate. Periods are canonicalized in chronological order and
duplicates are collapsed before any model uses them.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime

from app.scheduler.domain.calendar import Period
from app.scheduler.domain.candidate import (
    Assignment,
    PlanningSnapshot,
    ScheduledLesson,
    Unavailability,
    UnavailableResource,
    is_physically_protected,
)
from app.scheduler.domain.pins import place_pins
from app.scheduler.domain.published_changes import (
    CLASS_CLOSED_OR_FCT,
    MODULE_HELD,
    SCHOOL_CLOSED,
    SCHOOL_RULE,
    overlapping_unavailability_cause,
)
from app.scheduler.domain.rule_primitives import SchoolRuleSet


@dataclass(frozen=True)
class CapacityCheck:
    deficits: Mapping[int, int]
    class_deficits: Mapping[int, int] = field(default_factory=dict)
    teacher_deficits: Mapping[int, int] = field(default_factory=dict)
    evidence_kind: str = "PROVEN_LOWER_BOUND"
    # Assignments with demand and no eligible period; None when the check did not look.
    without_periods: tuple[int, ...] | None = field(default=None, compare=False)

    @property
    def proven_infeasible(self) -> bool:
        return any(
            minutes > 0
            for deficit_map in (self.deficits, self.class_deficits, self.teacher_deficits)
            for minutes in deficit_map.values()
        )


def protected_credit_minutes(snapshot: PlanningSnapshot, assignment_id: int) -> int:
    return sum(
        lesson.credit_minutes
        for lesson in snapshot.protected_lessons
        if lesson.assignment_id == assignment_id
    )


def residual_minutes(snapshot: PlanningSnapshot, assignment_id: int) -> int:
    assignment = snapshot.assignment_for(assignment_id)
    if assignment is None:
        raise ValueError("The assignment does not belong to the snapshot.")
    executed = sum(snapshot.executed_for(assignment_id).values())
    required = sum(module.required_minutes for module in assignment.modules)
    return required - executed - protected_credit_minutes(snapshot, assignment_id)


def has_inactive_residual(snapshot: PlanningSnapshot) -> bool:
    """True when an inactive teacher's assignment still has demand to place (W01)."""
    return any(
        snapshot.teacher_is_inactive(assignment.teacher_id)
        and residual_minutes(snapshot, assignment.assignment_id) > 0
        for assignment in snapshot.assignments
    )


def _claim_group(snapshot: PlanningSnapshot, claim_id: int) -> tuple[int, int]:
    """The (unit, class) pair that one debt claim draws its minutes from."""
    unit_id = snapshot.claim_assignments[claim_id]
    class_id = snapshot.claim_classes.get(claim_id)
    if class_id is None:
        class_id = snapshot.assignment_for(unit_id).class_ids[0]
    return unit_id, class_id


def _held_debt(snapshot: PlanningSnapshot) -> Counter[int]:
    """The minutes that each claim already recovers on protected lessons."""
    protected_ids = {lesson.lesson_id for lesson in snapshot.protected_lessons}
    held: Counter[int] = Counter()
    for row in snapshot.reservations:
        if row.version_id == snapshot.active_version_id and row.lesson_id in protected_ids:
            held[row.claim_id] += row.minutes
    return held


def _unreservable_debt(snapshot: PlanningSnapshot) -> dict[tuple[int, int], int]:
    """The open debt of each (unit, class) beyond what the search can still recover."""
    if snapshot.active_version_id is None or not snapshot.open_debt_minutes:
        return {}
    held_by_claim = _held_debt(snapshot)
    owed: Counter[tuple[int, int]] = Counter()
    held: Counter[tuple[int, int]] = Counter()
    for claim_id, minutes in snapshot.open_debt_minutes.items():
        group = _claim_group(snapshot, claim_id)
        owed[group] += minutes
        held[group] += held_by_claim[claim_id]
    beyond = {
        group: minutes - residual_minutes(snapshot, group[0]) - held[group]
        for group, minutes in owed.items()
    }
    return {group: minutes for group, minutes in beyond.items() if minutes > 0}


def unreservable_debt_assignments(snapshot: PlanningSnapshot) -> tuple[int, ...]:
    """Units whose open debt cannot be reserved on the lessons the search still places.

    A necessary condition for ``plan_recovery_allocations``: per (unit, class) the
    open debt must fit in the unit's unprotected residual plus the minutes its
    claims already hold as committed reservations on protected lessons. It does
    not choose lessons, so a unit that passes can still fail the allocation.
    """
    return tuple(sorted({unit_id for unit_id, _class_id in _unreservable_debt(snapshot)}))


def debt_after_substitutions(
    snapshot: PlanningSnapshot,
    planned: Mapping[tuple[int, int], int],
    claim_order: Iterable[int],
) -> dict[int, int]:
    """The open debt without what the planned substitutions of each (unit, class) will pay.

    Their hours already left the residual, and the credit of a substitution settles the
    oldest debt of its subject, so ``claim_order`` lists the claims oldest first. Only the
    debt that no lesson can recover is taken off.
    """
    debt = dict(snapshot.open_debt_minutes)
    claim_order = tuple(claim_order)
    held = _held_debt(snapshot)
    for group, beyond in _unreservable_debt(snapshot).items():
        left = min(beyond, planned.get(group, 0))
        for claim_id in claim_order:
            if _claim_group(snapshot, claim_id) == group:
                paid = min(left, max(0, debt[claim_id] - held[claim_id]))
                debt[claim_id] -= paid
                left -= paid
    return debt


def debt_after_published_period(
    snapshot: PlanningSnapshot,
    *,
    stability_dates: frozenset[date],
) -> tuple[dict[int, int], dict[tuple[int, int], int]] | None:
    """The open debt after setting aside what only the published days made impossible (W22).

    Returns ``(debt, deferred)`` where ``debt`` keeps every claim key and never falls
    below the minutes already held on protected lessons. Returns None when the debt
    would still not fit with only the stability window, so the caller refuses as today.
    """
    debt = dict(snapshot.open_debt_minutes)
    if snapshot.active_version_id is None or not debt:
        return debt, {}
    beyond_with = _unreservable_debt(snapshot)
    if not beyond_with:
        return debt, {}
    now_utc = snapshot.now_utc
    without_published = replace(
        snapshot,
        protected_lessons=tuple(
            lesson
            for lesson in snapshot.protected_lessons
            if (now_utc is not None and lesson.period.start_utc <= now_utc)
            or lesson.period.school_date in stability_dates
        ),
        protected_dates=stability_dates,
    )
    kept_ids = {lesson.lesson_id for lesson in without_published.protected_lessons}
    without_published = replace(
        without_published,
        reservations=tuple(row for row in snapshot.reservations if row.lesson_id in kept_ids),
    )
    if _unreservable_debt(without_published):
        return None
    held = _held_debt(snapshot)
    claim_order = tuple(snapshot.open_debt_minutes)
    deferred: dict[tuple[int, int], int] = {}
    for group in sorted(beyond_with):
        left = beyond_with[group]
        paid_total = 0
        for claim_id in claim_order:
            if left <= 0:
                break
            if _claim_group(snapshot, claim_id) != group:
                continue
            paid = min(left, max(0, debt[claim_id] - held[claim_id]))
            if paid:
                debt[claim_id] -= paid
                left -= paid
                paid_total += paid
        if paid_total:
            deferred[group] = paid_total
    return debt, deferred


def _overlaps(period: Period, other: Period) -> bool:
    return period.start_utc < other.end_utc and other.start_utc < period.end_utc


def canonical_periods(periods: tuple[Period, ...]) -> tuple[Period, ...]:
    """Chronological order with duplicate UTC intervals collapsed per building."""
    seen: set[tuple] = set()
    canonical = []
    for period in sorted(
        periods,
        key=lambda row: (
            row.start_utc,
            row.end_utc,
            row.building_id is not None,
            row.building_id or 0,
        ),
    ):
        key = (period.start_utc, period.end_utc, period.building_id)
        if key in seen:
            continue
        seen.add(key)
        canonical.append(period)
    return tuple(canonical)


def period_in_building(snapshot: PlanningSnapshot, assignment: Assignment, period: Period) -> bool:
    """True when the period belongs to the class building on the date (W16).

    A joint unit only accepts a period when all its classes are in the same
    building (F3-D11). A period without a building is only legacy when the grid
    carries no buildings; a building-tagged grid requires the period's building.

    At a time a pin asks for a place, only the period of the pin counts (S20).
    """
    if asked := place_pins(snapshot, assignment.assignment_id, period):
        return any(pin.periods[0].building_id == period.building_id for pin in asked)
    buildings = {
        snapshot.class_building_on(class_id, period.school_date)
        for class_id in assignment.class_ids
    }
    if None in buildings:
        return True
    if len(buildings) > 1:
        return False
    grid_building = snapshot.grid_building_for_class_on(assignment.class_ids[0], period.school_date)
    if grid_building is None:
        return True
    if period.building_id is not None:
        return period.building_id == grid_building
    return not snapshot.grid_has_buildings


def rooms_for(snapshot: PlanningSnapshot, assignment: Assignment, period: Period) -> frozenset[int]:
    """Eligible rooms of the assignment in the class building on the date (W17, W21).

    Where a pin asks for a place, its rooms serve instead, whatever their type (S20).
    """
    if asked := place_pins(snapshot, assignment.assignment_id, period):
        return frozenset(room_id for pin in asked for room_id in pin.room_ids)
    buildings = {
        snapshot.class_building_on(class_id, period.school_date)
        for class_id in assignment.class_ids
    }
    known = {building_id for building_id in buildings if building_id is not None}
    if len(known) > 1:
        return frozenset()
    if None in buildings or not known or not snapshot.room_building:
        eligible = assignment.eligible_room_ids
    else:
        building_id = next(iter(known))
        eligible = frozenset(
            room_id
            for room_id in assignment.eligible_room_ids
            if snapshot.room_building.get(room_id) == building_id
        )
    rules = snapshot.school_rules
    choice = rules.rooms_on(assignment.assignment_id, period.school_date) if rules else None
    if choice is None or choice.allowed is None:
        return eligible
    return eligible & choice.allowed


def release_reason_from_window(
    lesson: ScheduledLesson,
    assignment: Assignment,
    *,
    now_utc: datetime,
    protected_dates: frozenset[date],
    blocked_dates: frozenset[date],
    class_blocked_dates: Mapping[int, frozenset[date]],
    unavailable: Iterable[Unavailability],
    school_rules: SchoolRuleSet | None = None,
    module_ids: Iterable[int] | None = None,
) -> str | None:
    """The W07 cause when a published lesson inside the window must be released.

    Returns None when the lesson stays. The checks and their order are those of
    ``is_released_from_window``; only the cause is added.
    """
    school_date = lesson.period.school_date
    if lesson.period.start_utc <= now_utc or school_date not in protected_dates:
        return None
    if school_date in blocked_dates:
        return SCHOOL_CLOSED
    if any(
        school_date in class_blocked_dates.get(class_id, frozenset())
        for class_id in assignment.class_ids
    ):
        return CLASS_CLOSED_OR_FCT
    if school_rules and school_rules.blocks(assignment.assignment_id, lesson.period):
        return SCHOOL_RULE
    if module_ids is None:
        module_ids = tuple(slice_.module_id for slice_ in lesson.slices)
    if school_rules and any(
        school_rules.module_held(assignment.assignment_id, module_id, school_date)
        for module_id in module_ids
    ):
        return MODULE_HELD
    resources = {
        (UnavailableResource.TEACHER, lesson.teacher_id or assignment.teacher_id),
        (UnavailableResource.ROOM, lesson.room_id),
        *((UnavailableResource.CLASS, class_id) for class_id in assignment.class_ids),
    }
    matches = (
        (row.resource_type.value, row.origin)
        for row in unavailable
        if (row.resource_type, row.resource_id) in resources and row.overlaps(lesson.period)
    )
    return overlapping_unavailability_cause(matches)


def is_released_from_window(
    lesson: ScheduledLesson,
    assignment: Assignment,
    *,
    now_utc: datetime,
    protected_dates: frozenset[date],
    blocked_dates: frozenset[date],
    class_blocked_dates: Mapping[int, frozenset[date]],
    unavailable: Iterable[Unavailability],
    school_rules: SchoolRuleSet | None = None,
    module_ids: Iterable[int] | None = None,
) -> bool:
    """A future published lesson inside the window that the configuration rules out.

    The window keeps a published lesson in place, but it only forbids new lessons.
    A lesson on a school or class closure, overlapping a hard unavailability of its
    teacher, one of its classes or its room, blocked by a school rule or carrying
    credit of a held module, cannot stay, so it is released.
    """
    return (
        release_reason_from_window(
            lesson,
            assignment,
            now_utc=now_utc,
            protected_dates=protected_dates,
            blocked_dates=blocked_dates,
            class_blocked_dates=class_blocked_dates,
            unavailable=unavailable,
            school_rules=school_rules,
            module_ids=module_ids,
        )
        is not None
    )


def _is_unavailable(snapshot: PlanningSnapshot, assignment: Assignment, period: Period) -> bool:
    if snapshot.teacher_forbidden(assignment.teacher_id, period):
        return True
    if snapshot.school_rules and snapshot.school_rules.blocks(assignment.assignment_id, period):
        return True
    resources = [(UnavailableResource.TEACHER, assignment.teacher_id)]
    resources.extend((UnavailableResource.CLASS, class_id) for class_id in assignment.class_ids)
    for resource_type, resource_id in resources:
        if any(
            row.overlaps(period)
            for row in snapshot.hard_unavailable_on(resource_type, resource_id, period.school_date)
        ):
            return True
    return False


def room_free(snapshot: PlanningSnapshot, room_id: int, period: Period) -> bool:
    """A room is free when no hard unavailability or protected lesson occupies it."""
    if any(
        row.overlaps(period)
        for row in snapshot.hard_unavailable_on(
            UnavailableResource.ROOM, room_id, period.school_date
        )
    ):
        return False
    if room_id in snapshot.shared_room_ids:
        return True
    return not any(
        lesson.room_id == room_id and _overlaps(period, lesson.period)
        for lesson in snapshot.protected_on(period.school_date)
    )


def available_rooms(
    snapshot: PlanningSnapshot,
    assignment: Assignment,
    period: Period,
    eligible_rooms: Iterable[int] | None = None,
) -> tuple[int, ...]:
    """Rooms of an assignment that are concrete, eligible and still free."""
    rooms = rooms_for(snapshot, assignment, period) if eligible_rooms is None else eligible_rooms
    return tuple(room_id for room_id in sorted(rooms) if room_free(snapshot, room_id, period))


def fixed_periods(snapshot: PlanningSnapshot, assignment: Assignment) -> tuple[Period, ...]:
    """Periods already occupied by protected lessons for the same resources.

    A unit clashes with a protected lesson when they share the unit, any member
    class or the teacher (WBS 2.3.3).
    """
    member_classes = set(assignment.class_ids)

    def clashes(lesson: ScheduledLesson) -> bool:
        if lesson.assignment_id == assignment.assignment_id:
            return True
        owner = snapshot.assignment_for(lesson.assignment_id) or assignment
        return (
            not member_classes.isdisjoint(owner.class_ids)
            or (lesson.teacher_id or owner.teacher_id) == assignment.teacher_id
        )

    return tuple(lesson.period for lesson in snapshot.protected_lessons if clashes(lesson))


def _open_periods(snapshot: PlanningSnapshot, periods: tuple[Period, ...]) -> tuple[Period, ...]:
    """Canonical periods that some assignment could use: nothing here depends on one."""
    return tuple(
        period
        for period in canonical_periods(periods)
        if period.timezone_name == snapshot.timezone_name
        and period.school_date >= snapshot.origin
        and not is_physically_protected(snapshot, period)
        and snapshot.on_grid(period)
    )


def eligible_periods(
    snapshot: PlanningSnapshot,
    assignment: Assignment,
    periods: tuple[Period, ...],
) -> tuple[Period, ...]:
    """Chronological periods where class, teacher and one eligible room are free."""
    limit = snapshot.assignment_end_date(assignment)
    fixed = fixed_periods(snapshot, assignment)
    fixed_by_date: dict[date, list[Period]] = {}
    for occupied in fixed:
        fixed_by_date.setdefault(occupied.school_date, []).append(occupied)
    protected_end = max(
        (
            lesson.period.end_utc
            for lesson in snapshot.protected_lessons
            if lesson.assignment_id == assignment.assignment_id
        ),
        default=None,
    )
    eligible = []
    for period in snapshot.memoized_for_periods(periods, _open_periods):
        if (
            period.school_date > limit
            or any(
                snapshot.blocked_on(class_id, period.school_date)
                for class_id in assignment.class_ids
            )
            or not period_in_building(snapshot, assignment, period)
            or _is_unavailable(snapshot, assignment, period)
            or not any(
                room_free(snapshot, room_id, period)
                for room_id in rooms_for(snapshot, assignment, period)
            )
            or any(
                _overlaps(period, occupied)
                for occupied in fixed_by_date.get(period.school_date, ())
            )
            or (protected_end is not None and period.start_utc < protected_end)
        ):
            continue
        eligible.append(period)
    return tuple(eligible)


def _add_union_minutes(union: dict[tuple, int], periods: tuple[Period, ...]) -> None:
    for period in periods:
        union[(period.start_utc, period.end_utc)] = period.duration_minutes


def aggregate_capacity_check(
    snapshot: PlanningSnapshot, periods: tuple[Period, ...]
) -> CapacityCheck:
    """Per-assignment, per-class and per-teacher proven deficits in one pass.

    A class or a teacher only takes one lesson at a time, so the periods where
    their residual demand fits are the union of their assignments' eligible
    periods, counted once. These lower bounds never use the lunch rule, so they
    only name a resource when the shortage is demonstrated. A teacher is named
    only when its shortage is larger than the shortages of its own assignments,
    so one lone short assignment is not reported twice.
    """
    deficits: dict[int, int] = {}
    class_remaining: dict[int, int] = {}
    class_periods: dict[int, dict[tuple, int]] = {}
    teacher_remaining: dict[int, int] = {}
    teacher_periods: dict[int, dict[tuple, int]] = {}
    teacher_assignment_deficits: dict[int, int] = {}
    without_periods: list[int] = []
    for assignment in snapshot.assignments:
        if snapshot.teacher_is_inactive(assignment.teacher_id):
            continue
        remaining = residual_minutes(snapshot, assignment.assignment_id)
        if remaining <= 0:
            continue
        eligible = eligible_periods(snapshot, assignment, periods)
        if not eligible:
            without_periods.append(assignment.assignment_id)
        available = sum(period.duration_minutes for period in eligible)
        if available < remaining:
            deficits[assignment.assignment_id] = remaining - available
        teacher_id = assignment.teacher_id
        teacher_remaining[teacher_id] = teacher_remaining.get(teacher_id, 0) + remaining
        teacher_assignment_deficits[teacher_id] = teacher_assignment_deficits.get(
            teacher_id, 0
        ) + deficits.get(assignment.assignment_id, 0)
        _add_union_minutes(teacher_periods.setdefault(teacher_id, {}), eligible)
        for class_id in assignment.class_ids:
            class_remaining[class_id] = class_remaining.get(class_id, 0) + remaining
            _add_union_minutes(class_periods.setdefault(class_id, {}), eligible)
    class_deficits: dict[int, int] = {}
    for class_id, remaining in class_remaining.items():
        shared = sum(class_periods[class_id].values())
        if shared < remaining:
            class_deficits[class_id] = remaining - shared
    teacher_deficits: dict[int, int] = {}
    for teacher_id, remaining in teacher_remaining.items():
        shortage = remaining - sum(teacher_periods[teacher_id].values())
        if shortage > teacher_assignment_deficits[teacher_id]:
            teacher_deficits[teacher_id] = shortage
    return CapacityCheck(
        deficits, class_deficits, teacher_deficits, without_periods=tuple(without_periods)
    )
