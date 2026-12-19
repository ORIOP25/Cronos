"""Unit tests for Phase 2 S2: partial construction, fairness distribution, and recovery."""

from __future__ import annotations

from datetime import date, time, timedelta
from time import monotonic

from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import lesson_violations, validate_candidate
from app.scheduler.domain.priorities import school_priority_weights
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.infrastructure.class_day_compaction import compact_class_days
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.room_assignment import assign_rooms_by_period

TZ = "Europe/Lisbon"
MON = date(2026, 9, 21)


def _weekdays(start: date, count: int) -> tuple[date, ...]:
    days: list[date] = []
    current = start
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return tuple(days)


def _grid_slots(hours: tuple[int, ...]) -> tuple[GridSlot, ...]:
    return tuple(
        GridSlot(weekday, time(hour), time(hour + 1)) for weekday in range(5) for hour in hours
    )


def _periods(days: tuple[date, ...], hours: tuple[int, ...]) -> tuple[Period, ...]:
    return tuple(
        normalize_period(day, time(hour), time(hour + 1), TZ) for day in days for hour in hours
    )


def _unplaced_by_class(snapshot: PlanningSnapshot, candidate: CandidateSchedule) -> dict[int, int]:
    totals: dict[int, int] = {
        class_id: 0 for row in snapshot.assignments for class_id in row.class_ids
    }
    for entry in candidate.unplaced:
        assignment = snapshot.assignment_for(entry.assignment_id)
        assert assignment is not None
        for class_id in assignment.class_ids:
            totals[class_id] += entry.minutes
    return totals


def _lesson(
    lesson_id: int,
    assignment_id: int,
    day: date,
    hour: int,
    room_id: int,
    slices: tuple[tuple[int, int, int], ...],
    *,
    credit: int = 60,
) -> ScheduledLesson:
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=assignment_id,
        period=normalize_period(day, time(hour), time(hour + 1), TZ),
        room_id=room_id,
        credit_minutes=credit,
        slices=tuple(ModuleSlice(lesson_id, mid, off, amt) for mid, off, amt in slices),
    )


def test_f2_r01_overloaded_class_partial_preserves_complete_classes_and_postpasses() -> None:
    # 5 school days * 2 hours/day = 10h (600 min) before preferred_end_date.
    # Classes 1 and 2 require 8h (480 min) each -> fit completely.
    # Class 3 requires 20h (1200 min) -> +10h (600 min) over capacity before preferred_end_date.
    days = _weekdays(MON, 10)
    preferred = days[4]
    hard = days[9]
    hours = (9, 10)
    assignments = (
        Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 480),)),
        Assignment(2, (20,), 102, 202, frozenset({302}), (ModuleRequirement(2, 1, 480),)),
        Assignment(
            3,
            (30,),
            103,
            203,
            frozenset({303}),
            (ModuleRequirement(3, 1, 600), ModuleRequirement(4, 2, 600)),
        ),
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MON,
        preferred_end_date=preferred,
        hard_end_date=hard,
        timezone_name=TZ,
        grid_slots=_grid_slots(hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
    )
    periods = _periods(days, hours)

    assert construct_schedule(snapshot, periods, allow_partial=False) is None

    candidate = construct_schedule(snapshot, periods, allow_partial=True)
    assert candidate is not None
    report = validate_candidate(snapshot, candidate)
    assert report.valid, report.violations
    assert _unplaced_by_class(snapshot, candidate) == {10: 0, 20: 0, 30: 600}
    assert all(lesson.period.school_date <= preferred for lesson in candidate.lessons)

    # Post-passes preserve candidate.unplaced and remain valid
    compacted = compact_class_days(snapshot, candidate, school_priority_weights())
    assert compacted.unplaced == candidate.unplaced
    assert validate_candidate(snapshot, compacted).valid

    reassigned = assign_rooms_by_period(snapshot, compacted)
    assert reassigned.unplaced == candidate.unplaced
    assert validate_candidate(snapshot, reassigned).valid


def test_f2_r03_complete_case_with_allow_partial_false_returns_complete_plan() -> None:
    days = _weekdays(MON, 5)
    hours = (9, 10)
    assignments = (
        Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 300),)),
        Assignment(2, (20,), 102, 202, frozenset({302}), (ModuleRequirement(2, 1, 300),)),
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MON,
        preferred_end_date=days[-1],
        hard_end_date=days[-1],
        timezone_name=TZ,
        grid_slots=_grid_slots(hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
    )
    periods = _periods(days, hours)

    legacy = construct_schedule(snapshot, periods, allow_partial=False)
    default = construct_schedule(snapshot, periods)
    partial_flag = construct_schedule(snapshot, periods, allow_partial=True)

    assert legacy is not None
    assert legacy.unplaced == ()
    assert legacy == default
    assert partial_flag == legacy
    assert validate_candidate(snapshot, legacy).valid


def test_f2_r05_shared_teacher_shortage_splits_evenly_unweighted_and_weighted() -> None:
    # 4 school days * 2 hours/day = 8h (480 min) available.
    # Shared teacher 201 teaches class 10 (6h = 360 min) and class 20 (6h = 360 min).
    # Total shortage = 4h (240 min) -> must split 120 min / 120 min evenly.
    days = _weekdays(MON, 4)
    hours = (9, 10)
    assignments = (
        Assignment(
            1,
            (10,),
            101,
            201,
            frozenset({301, 302}),
            (ModuleRequirement(1, 1, 180), ModuleRequirement(2, 2, 180)),
        ),
        Assignment(
            2,
            (20,),
            102,
            201,
            frozenset({301, 302}),
            (ModuleRequirement(3, 1, 180), ModuleRequirement(4, 2, 180)),
        ),
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MON,
        preferred_end_date=days[-1],
        hard_end_date=days[-1],
        timezone_name=TZ,
        grid_slots=_grid_slots(hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
    )
    periods = _periods(days, hours)

    for weights in (None, school_priority_weights()):
        candidate = construct_schedule(snapshot, periods, weights=weights, allow_partial=True)
        assert candidate is not None
        report = validate_candidate(snapshot, candidate)
        assert report.valid, report.violations
        assert report.total_credit_minutes == 480
        assert _unplaced_by_class(snapshot, candidate) == {10: 120, 20: 120}

        rec = construct_recovery(
            snapshot,
            periods,
            deadline=monotonic() + 10.0,
            weights=weights,
            allow_partial=True,
        )
        assert rec is not None
        rec_report = validate_candidate(snapshot, rec)
        assert rec_report.valid, rec_report.violations
        assert rec_report.total_credit_minutes == 480
        assert _unplaced_by_class(snapshot, rec) == {10: 120, 20: 120}


def test_f2_r06_authorization_controls_lessons_after_preferred_end_date() -> None:
    days = _weekdays(MON, 6)
    preferred = days[2]  # 3 days * 2h = 6h (360 min)
    hard = days[5]  # 6 days * 2h = 12h (720 min)
    hours = (9, 10)
    assignments = (
        Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 300),)),
        Assignment(2, (20,), 102, 202, frozenset({302}), (ModuleRequirement(2, 1, 480),)),
    )
    periods = _periods(days, hours)

    unauthorized = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MON,
        preferred_end_date=preferred,
        hard_end_date=hard,
        timezone_name=TZ,
        grid_slots=_grid_slots(hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
        authorized_after_preferred_class_ids=frozenset(),
    )
    partial = construct_schedule(unauthorized, periods, allow_partial=True)
    assert partial is not None
    assert validate_candidate(unauthorized, partial).valid
    assert _unplaced_by_class(unauthorized, partial) == {10: 0, 20: 120}
    assert all(lesson.period.school_date <= preferred for lesson in partial.lessons)

    authorized = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MON,
        preferred_end_date=preferred,
        hard_end_date=hard,
        timezone_name=TZ,
        grid_slots=_grid_slots(hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
        authorized_after_preferred_class_ids=frozenset({20}),
    )
    complete = construct_schedule(authorized, periods, allow_partial=True)
    assert complete is not None
    assert validate_candidate(authorized, complete).valid
    assert complete.unplaced == ()
    late_lessons = [row for row in complete.lessons if row.period.school_date > preferred]
    assert late_lessons
    assert {row.assignment_id for row in late_lessons} == {2}


def test_recovery_partial_preserves_protected_drops_unauthorized_late_baseline() -> None:
    days = _weekdays(MON, 4)
    preferred = days[1]  # Mon, Tue -> 2 days * 2h = 4h (240 min)
    hard = days[3]  # Wed, Thu
    hours = (9, 10)
    assignments = (
        # Class 10, assignment 1: 1h protected on Wed (after preferred!), 0h editable left (W07)
        Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 60),)),
        # Class 10, assignment 3: 2h editable, fits before preferred
        Assignment(3, (10,), 103, 203, frozenset({303}), (ModuleRequirement(4, 1, 120),)),
        # Class 20: 6h total (360 min), only 4h (240 min) fit before preferred -> 120 min unplaced
        Assignment(
            2,
            (20,),
            102,
            202,
            frozenset({302}),
            (ModuleRequirement(2, 1, 180), ModuleRequirement(3, 2, 180)),
        ),
    )
    # Protected lesson for class 10 on Wed (after preferred_end_date) must stay physical (W07)
    protected_late = _lesson(90, 1, days[2], 9, 301, ((1, 0, 60),))
    # Unauthorized editable baseline lesson for class 20 on Wed must be dropped
    unauthorized_late_baseline = _lesson(91, 2, days[2], 10, 302, ((2, 0, 60),))
    # Valid editable baseline lesson for class 20 on Mon 09:00 should be retained
    valid_baseline = _lesson(92, 2, days[0], 9, 302, ((2, 60, 60),))

    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        origin=MON,
        preferred_end_date=preferred,
        hard_end_date=hard,
        timezone_name=TZ,
        grid_slots=_grid_slots(hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
        protected_lessons=(protected_late,),
        baseline_lessons=(valid_baseline, unauthorized_late_baseline),
        authorized_after_preferred_class_ids=frozenset(),
    )
    periods = _periods(days, hours)

    # Confirm the unauthorized editable baseline lesson fails lesson_violations
    assert lesson_violations(
        snapshot,
        unauthorized_late_baseline,
        protected_ids=frozenset({protected_late.lesson_id}),
    )

    candidate = construct_recovery(
        snapshot,
        periods,
        deadline=monotonic() + 10.0,
        allow_partial=True,
    )
    assert candidate is not None
    report = validate_candidate(snapshot, candidate)
    assert report.valid, report.violations
    assert any(row.lesson_id == protected_late.lesson_id for row in candidate.lessons)
    editable = [row for row in candidate.lessons if row.lesson_id != protected_late.lesson_id]
    assert all(row.period.school_date <= preferred for row in editable)
    assert any(
        row.assignment_id == 2
        and row.period == valid_baseline.period
        and row.source_lesson_id == valid_baseline.lesson_id
        for row in editable
    )
    assert _unplaced_by_class(snapshot, candidate) == {10: 0, 20: 120}


def test_w02_presence_rule_with_deficit_places_valid_compliant_presences() -> None:
    # Teacher 201 requires minimum presence of 120 min with max gap 0 min.
    # Day 0: 9:00, 10:00 (2h valid block). Day 1: 9:00, 10:00 (2h valid block).
    # Day 2: 9:00 only (1h, cannot meet 120 min minimum).
    # Demand = 300 min (5h) -> 4h placed in two compliant 2h presences, 60 min unplaced.
    days = _weekdays(MON, 3)
    hours = (9, 10)
    assignments = (
        Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 300),)),
    )
    unavailable = (
        Unavailability(
            UnavailableResource.TEACHER,
            201,
            normalize_period(days[2], time(10), time(11), TZ),
        ),
    )
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MON,
        preferred_end_date=days[-1],
        hard_end_date=days[-1],
        timezone_name=TZ,
        grid_slots=_grid_slots(hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=unavailable,
        teacher_presence=(TeacherPresenceRule(201, minimum_minutes=120, max_gap_minutes=0),),
    )
    periods = _periods(days, hours)

    candidate = construct_schedule(snapshot, periods, allow_partial=True)
    assert candidate is not None
    report = validate_candidate(snapshot, candidate)
    assert report.valid, report.violations
    assert report.total_credit_minutes == 240
    assert _unplaced_by_class(snapshot, candidate) == {10: 60}

    rec = construct_recovery(
        snapshot,
        periods,
        deadline=monotonic() + 10.0,
        allow_partial=True,
    )
    assert rec is not None
    rec_report = validate_candidate(snapshot, rec)
    assert rec_report.valid, rec_report.violations
    assert rec_report.total_credit_minutes == 240
    assert _unplaced_by_class(snapshot, rec) == {10: 60}


def test_w03_zero_eligible_periods_and_f2_i07_interrupted_return_none() -> None:
    days = _weekdays(MON, 2)
    hours = (9, 10)
    assignments = (
        Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 120),)),
    )
    blocked = frozenset(days)
    snapshot_empty = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MON,
        preferred_end_date=days[-1],
        hard_end_date=days[-1],
        timezone_name=TZ,
        grid_slots=_grid_slots(hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=blocked,
        unavailable=(),
    )
    periods = _periods(days, hours)

    # W03: zero eligible periods -> never return empty schedule
    assert construct_schedule(snapshot_empty, periods, allow_partial=True) is None
    assert (
        construct_recovery(
            snapshot_empty,
            periods,
            deadline=monotonic() + 10.0,
            allow_partial=True,
        )
        is None
    )

    # F2-I07: interrupted (cancelled) -> never return partial candidate
    snapshot_ok = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MON,
        preferred_end_date=days[-1],
        hard_end_date=days[-1],
        timezone_name=TZ,
        grid_slots=_grid_slots(hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
    )
    assert (
        construct_schedule(
            snapshot_ok,
            periods,
            should_cancel=lambda: True,
            allow_partial=True,
        )
        is None
    )
    assert (
        construct_recovery(
            snapshot_ok,
            periods,
            deadline=monotonic() + 10.0,
            should_cancel=lambda: True,
            allow_partial=True,
        )
        is None
    )
