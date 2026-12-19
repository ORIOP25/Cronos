"""Unit tests for Phase 2 S2: partial construction, fairness distribution, and recovery."""

from __future__ import annotations

from datetime import date, time, timedelta
from fractions import Fraction
from time import monotonic

import pytest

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
from app.scheduler.infrastructure import constructive
from app.scheduler.infrastructure.class_day_compaction import compact_class_days
from app.scheduler.infrastructure.constructive import (
    _deficit_teachers,
    _longest_presences,
    _minimum_presence_teachers,
    _period_objective_weights,
    _select_period,
    _slots_by_day,
    construct_schedule,
)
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


def test_w04_shared_teacher_shortage_splits_by_ratio_in_generation_and_update() -> None:
    # 3 school days * 3 hours/day = 9h (540 min) for one shared teacher.
    # Class 10 owes 600 min and class 20 owes 300 min -> 360 min must stay unplaced.
    # The larger ratio wins each period, so both classes end with 40% unplaced
    # (240 / 120). An absolute-balance rule would give 180 / 180.
    days = _weekdays(MON, 3)
    hours = (9, 10, 11)
    assignments = (
        Assignment(
            1,
            (10,),
            101,
            201,
            frozenset({301, 302}),
            (ModuleRequirement(1, 1, 300), ModuleRequirement(2, 2, 300)),
        ),
        Assignment(
            2,
            (20,),
            102,
            201,
            frozenset({301, 302}),
            (ModuleRequirement(3, 1, 150), ModuleRequirement(4, 2, 150)),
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
        assert report.total_credit_minutes == 540
        assert _unplaced_by_class(snapshot, candidate) == {10: 240, 20: 120}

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
        assert rec_report.total_credit_minutes == 540
        assert _unplaced_by_class(snapshot, rec) == {10: 240, 20: 120}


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


def _single_period_snapshot() -> tuple[PlanningSnapshot, tuple[Period, ...]]:
    days = _weekdays(MON, 1)
    hours = (9,)
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MON,
        preferred_end_date=days[-1],
        hard_end_date=days[-1],
        timezone_name=TZ,
        grid_slots=_grid_slots(hours),
        assignments=(
            Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 60),)),
        ),
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
    )
    return snapshot, _periods(days, hours)


def test_f2_r03_cancel_after_last_period_still_returns_complete_plan_when_not_partial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot, periods = _single_period_snapshot()
    state = {"cancel": False}
    original = constructive._select_period

    def select_then_cancel(*args, **kwargs):
        result = original(*args, **kwargs)
        state["cancel"] = True
        return result

    monkeypatch.setattr(constructive, "_select_period", select_then_cancel)

    candidate = construct_schedule(snapshot, periods, should_cancel=lambda: state["cancel"])

    assert candidate is not None
    assert candidate.unplaced == ()
    assert validate_candidate(snapshot, candidate).valid


def _option(
    assignment_id: int, class_ids: tuple[int, ...], teacher_id: int, room: int
) -> tuple[Assignment, tuple[int, ...]]:
    assignment = Assignment(
        assignment_id,
        class_ids,
        assignment_id,
        teacher_id,
        frozenset({room}),
        (ModuleRequirement(1, 1, 60),),
    )
    return assignment, (room,)


def test_w04_fairness_never_beats_lesson_count_in_the_period_model() -> None:
    # Five high-ratio options (ids 1-5) each clash with two neighbours of the six
    # low-ratio options (ids 6-11): the class of b_i and the teacher of b_i+1.
    # Fairness may only order equal-hour solutions, so six lessons beat five.
    options = [_option(i + 1, (i + 1,), 111 + i, 200 + i) for i in range(5)]
    options.extend(_option(6 + i, (i + 1,), 110 + i, 210 + i) for i in range(6))
    fairness = {i: Fraction(1) if i <= 5 else Fraction(1, 2) for i in range(1, 12)}

    selected = _select_period(
        options, deadline=None, scores={}, fill_admitted=True, fairness=fairness
    )

    assert {row.assignment_id for row, _room in selected} == set(range(6, 12))


def test_w04_equal_fairness_ratio_lets_school_value_decide() -> None:
    options = [_option(1, (10,), 101, 201), _option(2, (10,), 102, 202)]
    scores = {(1, 201): (False, 0, 0), (2, 202): (False, 5, 0)}
    fairness = {1: Fraction(1, 3), 2: Fraction(1, 3)}

    selected = _select_period(
        options, deadline=None, scores=scores, fill_admitted=True, fairness=fairness
    )

    assert [row.assignment_id for row, _room in selected] == [2]


def test_w04_higher_ratio_wins_when_values_are_equal() -> None:
    options = [_option(1, (10,), 101, 201), _option(2, (10,), 102, 202)]
    scores = {(1, 201): (False, 0, 0), (2, 202): (False, 0, 0)}
    fairness = {1: Fraction(1, 3), 2: Fraction(2, 3)}

    selected = _select_period(
        options, deadline=None, scores=scores, fill_admitted=True, fairness=fairness
    )

    assert [row.assignment_id for row, _room in selected] == [2]


def test_period_objective_weights_stay_inside_int64_for_a_large_period() -> None:
    options = [
        (
            Assignment(
                index + 1,
                (index % 48 + 1,),
                index + 1,
                index + 1,
                frozenset(range(index * 3 + 1, index * 3 + 4)),
                (ModuleRequirement(1, 1, 60),),
            ),
            tuple(range(index * 3 + 1, index * 3 + 4)),
        )
        for index in range(300)
    ]
    scores = {
        (assignment.assignment_id, room): (
            assignment.assignment_id % 7 == 0,
            (assignment.assignment_id * 37 + room * 11) % 5000 - 2500,
            assignment.assignment_id % 11,
        )
        for assignment, rooms in options
        for room in rooms
    }
    levels = {assignment.assignment_id: assignment.class_ids[0] for assignment, _ in options}

    urgency, fair, fill, priority, count = _period_objective_weights(options, scores, True, levels)

    total_value = sum(abs(value) for _necessary, value, _priority in scores.values())
    largest_choice = (
        count + max(urgency.values()) * priority + fill + max(levels.values()) * fair + total_value
    )
    chosen = min(48, 300)
    assert fair > 0
    assert chosen * largest_choice < 2**62
    # Without fairness the weights keep their legacy scale.
    legacy = _period_objective_weights(options, scores, True)
    assert legacy[1] == 0
    assert legacy[2] == 2 * total_value + 1


def test_w04_unweighted_partial_period_follows_option_order_when_greedy_falls_short() -> None:
    # Teachers 1-4 and classes 10-12: the greedy fill stops at two lessons and the
    # resource upper bound is three, so the model repairs it in option order.
    options = [
        _option(1, (10,), 101, 201),
        _option(2, (11,), 101, 202),
        _option(3, (12,), 102, 203),
        _option(4, (12,), 103, 204),
        _option(5, (12,), 104, 205),
    ]
    fairness = {row.assignment_id: Fraction(1) for row, _rooms in options}

    selected = _select_period(options, deadline=None, fairness=fairness)

    assert [row.assignment_id for row, _room in selected] == [1, 3]


def test_deficit_teachers_name_only_teachers_whose_hours_cannot_all_be_placed() -> None:
    days = _weekdays(MON, 3)
    hours = (9, 10)
    assignments = (
        # 300 min never splits into 120-minute presences: structural deficit.
        Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 300),)),
        # 240 min = two presences and enough capacity: no deficit.
        Assignment(2, (20,), 102, 202, frozenset({302}), (ModuleRequirement(2, 1, 240),)),
        # 480 min splits into presences but only 360 min of capacity exist.
        Assignment(3, (30,), 103, 203, frozenset({303}), (ModuleRequirement(3, 1, 480),)),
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
        teacher_presence=tuple(
            TeacherPresenceRule(teacher, minimum_minutes=120, max_gap_minutes=0)
            for teacher in (201, 202, 203)
        ),
    )
    rules = _minimum_presence_teachers(snapshot)
    longest = _longest_presences(snapshot, rules, _slots_by_day(snapshot))

    deficit = _deficit_teachers(
        snapshot,
        _periods(days, hours),
        rules,
        longest,
        {201: 300, 202: 240, 203: 480},
    )

    assert deficit == frozenset({201, 203})


def test_partial_update_keeps_the_published_identity_of_a_moved_lesson() -> None:
    days = _weekdays(MON, 3)
    hours = (9, 10)
    assignments = (
        Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 120),)),
        # Class 20 owes 8h but only 6 periods exist: the update is partial.
        Assignment(2, (20,), 102, 202, frozenset({302}), (ModuleRequirement(2, 1, 480),)),
    )
    moved = _lesson(91, 1, days[0], 9, 301, ((1, 0, 60),))
    kept = _lesson(92, 1, days[0], 10, 301, ((1, 60, 60),))
    snapshot = PlanningSnapshot(
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        origin=MON,
        preferred_end_date=days[-1],
        hard_end_date=days[-1],
        timezone_name=TZ,
        grid_slots=_grid_slots(hours),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(
            Unavailability(
                UnavailableResource.TEACHER, 201, normalize_period(days[0], time(9), time(10), TZ)
            ),
        ),
        baseline_lessons=(moved, kept),
    )

    candidate = construct_recovery(
        snapshot,
        _periods(days, hours),
        deadline=monotonic() + 10.0,
        allow_partial=True,
    )

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    class_10 = [row for row in candidate.lessons if row.assignment_id == 1]
    assert len(class_10) == 2
    assert any(row.period.school_date != days[0] for row in class_10)
    assert {row.source_lesson_id for row in class_10} == {91, 92}
    assert _unplaced_by_class(snapshot, candidate) == {10: 0, 20: 120}
