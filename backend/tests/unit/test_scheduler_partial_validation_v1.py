"""Unit tests for Phase 2 S1: partial domain contracts, validator, and per-class deadlines."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, time

import pytest

from app.scheduler.application.contracts import (
    NOT_ASSESSED,
    CompletionReport,
    RecoveryAssessment,
    RepairSummary,
)
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    UnplacedModule,
)
from app.scheduler.domain.candidate_validation import (
    ValidationViolationCode,
    lesson_violations,
    validate_candidate,
)
from app.scheduler.domain.capacity import eligible_periods
from app.scheduler.domain.oracle import _eligible_pairs
from app.scheduler.domain.priorities import school_priority_weights
from app.scheduler.domain.priority_metrics import measure_priority_metrics, priority_cost
from app.scheduler.domain.projection import (
    FutureLesson,
    ModuleRequirement,
    ModuleSlice,
    project_unplaced_modules,
)
from app.scheduler.domain.quality import measure_initial_quality
from app.scheduler.domain.recovery import (
    DisruptionMetrics,
    RecoveryPolicy,
    RecoveryQualityMetrics,
)
from app.scheduler.domain.results import OUTCOME_PARTIAL
from app.scheduler.domain.serialization import (
    candidate_digest,
    candidate_from_dict,
    candidate_to_dict,
    snapshot_from_dict,
    snapshot_to_dict,
)

TZ = "Europe/Lisbon"
MON = date(2026, 9, 21)
TUE = date(2026, 9, 22)
WED = date(2026, 9, 23)
THU = date(2026, 9, 24)
FRI = date(2026, 9, 25)


def _period(day: date, start_hour: int = 9, end_hour: int = 10):
    return normalize_period(day, time(start_hour), time(end_hour), TZ)


def _grid_slots() -> tuple[GridSlot, ...]:
    return tuple(
        GridSlot(weekday, time(hour), time(hour + 1)) for weekday in range(5) for hour in (9, 10)
    )


def _lesson(
    lesson_id: int,
    assignment_id: int,
    day: date,
    start_hour: int,
    room_id: int,
    slices: tuple[tuple[int, int, int], ...],
    *,
    credit: int = 60,
    end_hour: int | None = None,
) -> ScheduledLesson:
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=assignment_id,
        period=_period(day, start_hour, end_hour if end_hour is not None else start_hour + 1),
        room_id=room_id,
        credit_minutes=credit,
        slices=tuple(ModuleSlice(lesson_id, mid, off, amt) for mid, off, amt in slices),
    )


def _snapshot(
    assignments: tuple[Assignment, ...],
    *,
    strategy: SchedulingStrategy = SchedulingStrategy.COMPLETE_GENERATION,
    origin: date = MON,
    preferred: date = TUE,
    hard: date = FRI,
    executed: dict[int, dict[int, int]] | None = None,
    protected: tuple[ScheduledLesson, ...] = (),
    authorized: frozenset[int] | None = None,
) -> PlanningSnapshot:
    return PlanningSnapshot(
        strategy=strategy,
        origin=origin,
        preferred_end_date=preferred,
        hard_end_date=hard,
        timezone_name=TZ,
        grid_slots=_grid_slots(),
        assignments=assignments,
        executed_minutes=executed or {},
        blocked_dates=frozenset(),
        unavailable=(),
        protected_lessons=protected,
        authorized_after_preferred_class_ids=authorized,
    )


def _two_module_assignment(assignment_id: int = 1, class_ids: tuple[int, ...] = (10,)):
    return Assignment(
        assignment_id=assignment_id,
        class_ids=class_ids,
        subject_id=100 + assignment_id,
        teacher_id=200 + assignment_id,
        eligible_room_ids=frozenset({300 + assignment_id}),
        modules=(ModuleRequirement(1, 1, 120), ModuleRequirement(2, 2, 60)),
    )


def test_outcome_partial_constant_exists() -> None:
    assert OUTCOME_PARTIAL == "PARTIAL"


def test_unplaced_module_and_candidate_validation_contracts() -> None:
    with pytest.raises(ValueError):
        UnplacedModule(1, 1, 0)
    with pytest.raises(ValueError):
        UnplacedModule(0, 1, 60)
    with pytest.raises(ValueError):
        UnplacedModule(1, -1, 60)

    entry = UnplacedModule(1, 2, 60)
    with pytest.raises(ValueError):
        CandidateSchedule((), unplaced=(entry, UnplacedModule(1, 2, 30)))


def test_project_unplaced_modules_returns_exact_tail_in_chronological_order() -> None:
    modules = (ModuleRequirement(20, 2, 60), ModuleRequirement(10, 1, 120))
    lessons = (FutureLesson(1, MON, 9 * 60, 60, 60),)

    unplaced = project_unplaced_modules(
        modules,
        completed_minutes={10: 30},
        lessons=lessons,
        assignment_id=7,
    )

    assert unplaced == (
        UnplacedModule(7, 10, 30),
        UnplacedModule(7, 20, 60),
    )


def test_r02_i01_partial_candidate_coverage_and_unknown_refs() -> None:
    assignment = _two_module_assignment()
    snapshot = _snapshot((assignment,))
    first = _lesson(1, 1, MON, 9, 301, ((1, 0, 60),))
    second = _lesson(2, 1, MON, 10, 301, ((1, 60, 60),))

    valid_partial = CandidateSchedule(
        lessons=(first, second),
        unplaced=(UnplacedModule(1, 2, 60),),
    )
    report = validate_candidate(snapshot, valid_partial)
    assert report.valid, report.violations
    assert report.credited_minutes == {1: 120}
    assert report.total_credit_minutes == 120
    assert report.completion_dates == {}

    # Deleting a lesson without updating unplaced -> COVERAGE_MISMATCH
    dropped = CandidateSchedule(
        lessons=(first,),
        unplaced=(UnplacedModule(1, 2, 60),),
    )
    dropped_report = validate_candidate(snapshot, dropped)
    assert ValidationViolationCode.COVERAGE_MISMATCH in {v.code for v in dropped_report.violations}

    # Extra unplaced minutes -> COVERAGE_MISMATCH
    extra = CandidateSchedule(
        lessons=(first, second),
        unplaced=(UnplacedModule(1, 2, 90),),
    )
    extra_report = validate_candidate(snapshot, extra)
    assert ValidationViolationCode.COVERAGE_MISMATCH in {v.code for v in extra_report.violations}

    # Unknown assignment in unplaced
    bad_assignment = CandidateSchedule(
        lessons=(first, second),
        unplaced=(UnplacedModule(99, 1, 60), UnplacedModule(1, 2, 60)),
    )
    bad_assignment_report = validate_candidate(snapshot, bad_assignment)
    assert ValidationViolationCode.UNKNOWN_ASSIGNMENT in {
        v.code for v in bad_assignment_report.violations
    }

    # Unknown module in unplaced
    bad_module = CandidateSchedule(
        lessons=(first, second),
        unplaced=(UnplacedModule(1, 2, 60), UnplacedModule(1, 999, 10)),
    )
    bad_module_report = validate_candidate(snapshot, bad_module)
    assert ValidationViolationCode.MODULE_MISMATCH in {v.code for v in bad_module_report.violations}


def test_r16_unplaced_in_earlier_module_while_later_module_credited_rejected() -> None:
    assignment = _two_module_assignment()
    snapshot = _snapshot((assignment,))
    # Place 60m in M1 (leaving 60m unplaced in M1) AND 60m in M2
    m1 = _lesson(1, 1, MON, 9, 301, ((1, 0, 60),))
    m2 = _lesson(2, 1, MON, 10, 301, ((2, 0, 60),))
    candidate = CandidateSchedule(
        lessons=(m1, m2),
        unplaced=(UnplacedModule(1, 1, 60),),
    )

    report = validate_candidate(snapshot, candidate)
    assert not report.valid
    assert ValidationViolationCode.MODULE_MISMATCH in {v.code for v in report.violations}


def test_r07_i04_i05_assignment_end_date_and_per_class_authorization() -> None:
    single_a = Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 60),))
    joint_ab = Assignment(2, (10, 20), 102, 202, frozenset({302}), (ModuleRequirement(1, 1, 60),))
    periods = (_period(MON), _period(TUE), _period(WED), _period(THU))

    # Legacy None -> COMPLETE_GENERATION uses preferred, ADAPTIVE_RECOVERY uses hard
    legacy_gen = _snapshot((single_a, joint_ab), strategy=SchedulingStrategy.COMPLETE_GENERATION)
    assert legacy_gen.assignment_end_date(single_a) == TUE
    assert legacy_gen.assignment_end_date(joint_ab) == TUE
    legacy_rec = _snapshot((single_a, joint_ab), strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    assert legacy_rec.assignment_end_date(single_a) == FRI
    assert legacy_rec.assignment_end_date(joint_ab) == FRI

    # Only class 10 authorized: single_a -> hard, joint (10, 20) -> preferred
    partial_auth = _snapshot((single_a, joint_ab), authorized=frozenset({10}))
    assert partial_auth.assignment_end_date(single_a) == FRI
    assert partial_auth.assignment_end_date(joint_ab) == TUE

    eligible_a = eligible_periods(partial_auth, single_a, periods)
    eligible_ab = eligible_periods(partial_auth, joint_ab, periods)
    assert any(p.school_date == WED for p in eligible_a)
    assert all(p.school_date <= TUE for p in eligible_ab)

    # Oracle _eligible_pairs respects the same per-assignment deadline
    assert any(p.school_date == WED for p, _ in _eligible_pairs(partial_auth, single_a, periods))
    assert all(p.school_date <= TUE for p, _ in _eligible_pairs(partial_auth, joint_ab, periods))

    late_a = _lesson(1, 1, WED, 9, 301, ((1, 0, 60),))
    late_ab = _lesson(2, 2, WED, 9, 302, ((1, 0, 60),))
    assert lesson_violations(partial_auth, late_a) == ()
    ab_violations = lesson_violations(partial_auth, late_ab)
    assert ValidationViolationCode.OUT_OF_CALENDAR in {v.code for v in ab_violations}

    # Both classes authorized -> joint allowed up to hard_end_date
    both_auth = _snapshot((single_a, joint_ab), authorized=frozenset({10, 20}))
    assert both_auth.assignment_end_date(joint_ab) == FRI
    assert lesson_violations(both_auth, late_ab) == ()
    assert any(p.school_date == WED for p in eligible_periods(both_auth, joint_ab, periods))

    # Validation rejects non-frozenset or non-positive class IDs
    with pytest.raises(ValueError):
        replace(partial_auth, authorized_after_preferred_class_ids={10})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        replace(partial_auth, authorized_after_preferred_class_ids=frozenset({0}))


def test_w07_protected_lesson_after_preferred_valid_without_authorization() -> None:
    single_a = Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 60),))
    protected_late = _lesson(90, 1, WED, 9, 301, ((1, 0, 60),))
    snapshot = _snapshot(
        (single_a,),
        protected=(protected_late,),
        authorized=frozenset(),
    )

    assert lesson_violations(snapshot, protected_late, protected_ids=frozenset({90})) == ()
    # Without being protected, the same lesson is rejected because class 10 is unauthorized
    unprotected_violations = lesson_violations(snapshot, protected_late, protected_ids=frozenset())
    assert ValidationViolationCode.OUT_OF_CALENDAR in {v.code for v in unprotected_violations}


def test_r17_w13_authorized_late_plus_incomplete_class_metrics_and_reports() -> None:
    a_auth = Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 60),))
    b_inc = Assignment(2, (20,), 102, 202, frozenset({302}), (ModuleRequirement(2, 1, 120),))
    snapshot = _snapshot((a_auth, b_inc), authorized=frozenset({10}))

    late_a = _lesson(1, 1, THU, 9, 301, ((1, 0, 60),))
    partial_b = _lesson(2, 2, MON, 9, 302, ((2, 0, 60),))
    candidate = CandidateSchedule(
        lessons=(late_a, partial_b),
        unplaced=(UnplacedModule(2, 2, 60),),
    )

    quality = measure_initial_quality(snapshot, candidate)
    assert dict(quality.completion_dates) == {10: THU}
    assert quality.incomplete_class_ids == (20,)
    # Vector accepts completion > preferred_end_date when hard_end_date is provided
    vector = quality.vector(origin=MON, preferred_end_date=TUE, hard_end_date=FRI)
    assert vector.completion_days_desc == ((THU - MON).days,)

    completion = CompletionReport(
        completion_dates=dict(quality.completion_dates),
        latest_completion_date=THU,
        preferred_end_date=TUE,
        margin_days=(TUE - THU).days,
        classes_after_preferred=(10,),
        recovery=RecoveryAssessment("SINGLE_LESSON", NOT_ASSESSED),
        incomplete_class_ids=quality.incomplete_class_ids,
        hard_end_date=FRI,
    )
    assert completion.classes_after_preferred == (10,)
    assert completion.incomplete_class_ids == (20,)

    repair = RepairSummary(
        completion_dates=dict(quality.completion_dates),
        latest_completion_date=THU,
        preferred_end_date=TUE,
        hard_end_date=FRI,
        classes_after_preferred=(10,),
        excess_days=(THU - TUE).days,
        disruption_cost=0,
        changed_lessons=0,
        incomplete_class_ids=quality.incomplete_class_ids,
    )
    assert repair.incomplete_class_ids == (20,)

    priorities = measure_priority_metrics(snapshot, candidate)
    assert priorities["finish_early"] == THU
    assert priorities["subject_pace"] == 0


def test_r17_w13_all_classes_incomplete_has_no_fabricated_origin_completion() -> None:
    a = Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 120),))
    snapshot = _snapshot((a,), authorized=frozenset())
    only_partial = _lesson(1, 1, MON, 9, 301, ((1, 0, 60),))
    candidate = CandidateSchedule(
        lessons=(only_partial,),
        unplaced=(UnplacedModule(1, 1, 60),),
    )

    report = validate_candidate(snapshot, candidate)
    assert report.valid, report.violations
    assert report.completion_dates == {}

    quality = measure_initial_quality(snapshot, candidate)
    assert dict(quality.completion_dates) == {}
    assert quality.incomplete_class_ids == (10,)
    assert quality.vector(origin=MON, preferred_end_date=TUE).completion_days_desc == ()
    with pytest.raises(ValueError, match="Scheduling dates are invalid"):
        quality.vector(origin=MON, preferred_end_date=WED, hard_end_date=TUE)

    policy = RecoveryPolicy("test", (1,), 1, 1, 1, 1, 0, 0, 0, 0)
    rec_quality = RecoveryQualityMetrics(quality, DisruptionMetrics((), 0))
    assert (
        rec_quality.vector(
            origin=MON,
            preferred_end_date=TUE,
            hard_end_date=FRI,
            policy=policy,
        ).completion_days_desc
        == ()
    )

    completion = CompletionReport(
        completion_dates={},
        latest_completion_date=None,
        preferred_end_date=TUE,
        margin_days=None,
        classes_after_preferred=(),
        recovery=RecoveryAssessment("SINGLE_LESSON", NOT_ASSESSED),
        incomplete_class_ids=(10,),
    )
    assert completion.latest_completion_date is None
    assert completion.margin_days is None

    repair = RepairSummary(
        completion_dates={},
        latest_completion_date=None,
        preferred_end_date=TUE,
        hard_end_date=FRI,
        classes_after_preferred=(),
        excess_days=0,
        disruption_cost=0,
        changed_lessons=0,
        incomplete_class_ids=(10,),
    )
    assert repair.latest_completion_date is None
    assert repair.excess_days == 0

    with pytest.raises(ValueError):
        CompletionReport(
            completion_dates={},
            latest_completion_date=None,
            preferred_end_date=TUE,
            margin_days=None,
            classes_after_preferred=(),
            recovery=RecoveryAssessment("SINGLE_LESSON", NOT_ASSESSED),
            incomplete_class_ids=(),
        )
    with pytest.raises(ValueError):
        RepairSummary(
            completion_dates={},
            latest_completion_date=None,
            preferred_end_date=TUE,
            hard_end_date=FRI,
            classes_after_preferred=(),
            excess_days=0,
            disruption_cost=0,
            changed_lessons=0,
            incomplete_class_ids=(),
        )

    priorities = measure_priority_metrics(snapshot, candidate)
    assert priorities["finish_early"] is None
    assert priorities["subject_pace"] == 0
    weights = school_priority_weights()
    cost = priority_cost(
        priorities,
        weights,
        origin=MON,
        lesson_minutes=60,
        preferred_end_date=TUE,
    )
    assert isinstance(cost, int)
    assert cost >= 0
    # Must match pricing the other 10 criteria with completion_days=0 and no lateness
    at_origin = dict(priorities, finish_early=MON)
    assert cost == priority_cost(
        at_origin,
        weights,
        origin=MON,
        lesson_minutes=60,
        preferred_end_date=TUE,
    )
    with pytest.raises(ValueError):
        priority_cost(
            dict(priorities, finish_early="not-a-date"),  # type: ignore[arg-type]
            weights,
            origin=MON,
            lesson_minutes=60,
        )


def test_partial_edge_cases_tail_zero_credit_and_completed_module() -> None:
    assignment = _two_module_assignment()
    snapshot = _snapshot((assignment,))

    # Valid partial-M1 + untouched-M2 tail
    first_half = _lesson(1, 1, MON, 9, 301, ((1, 0, 60),))
    partial_m1 = CandidateSchedule(
        lessons=(first_half,),
        unplaced=(UnplacedModule(1, 1, 60), UnplacedModule(1, 2, 60)),
    )
    partial_m1_report = validate_candidate(snapshot, partial_m1)
    assert partial_m1_report.valid, partial_m1_report.violations

    # Valid credited == 0 with unplaced == residual
    zero_credit = CandidateSchedule(
        lessons=(),
        unplaced=(UnplacedModule(1, 1, 120), UnplacedModule(1, 2, 60)),
    )
    zero_report = validate_candidate(snapshot, zero_credit)
    assert zero_report.valid, zero_report.violations
    assert zero_report.credited_minutes == {1: 0}
    assert zero_report.completion_dates == {}

    # Unplaced on already-completed module (executed == required) rejected
    exec_snapshot = _snapshot((assignment,), executed={1: {1: 120}})
    m2_lesson = _lesson(1, 1, MON, 9, 301, ((2, 0, 60),))
    bad_completed_mod = CandidateSchedule(
        lessons=(m2_lesson,),
        unplaced=(UnplacedModule(1, 1, 10),),
    )
    bad_completed_report = validate_candidate(exec_snapshot, bad_completed_mod)
    assert not bad_completed_report.valid
    assert ValidationViolationCode.COVERAGE_MISMATCH in {
        v.code for v in bad_completed_report.violations
    }
    assert ValidationViolationCode.MODULE_MISMATCH in {
        v.code for v in bad_completed_report.violations
    }

    # Unplaced on residual == 0 assignment rejected
    done_snapshot = _snapshot((assignment,), executed={1: {1: 120, 2: 60}})
    bad_done = CandidateSchedule(lessons=(), unplaced=(UnplacedModule(1, 2, 10),))
    bad_done_report = validate_candidate(done_snapshot, bad_done)
    assert not bad_done_report.valid
    assert ValidationViolationCode.COVERAGE_MISMATCH in {v.code for v in bad_done_report.violations}


def test_partial_credit_rejected_when_assignment_has_unplaced_minutes() -> None:
    single = Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 60),))
    snapshot = _snapshot((single,))
    wasted = _lesson(1, 1, MON, 9, 301, ((1, 0, 30),), credit=30)
    candidate = CandidateSchedule(lessons=(wasted,), unplaced=(UnplacedModule(1, 1, 30),))

    report = validate_candidate(snapshot, candidate)
    assert not report.valid
    assert ValidationViolationCode.PARTIAL_CREDIT_VIOLATION in {v.code for v in report.violations}


def test_precedence_violated_when_predecessor_has_unplaced_minutes() -> None:
    source = Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 120),))
    target = Assignment(2, (10,), 102, 202, frozenset({302}), (ModuleRequirement(2, 1, 60),))
    target_lesson = _lesson(2, 2, TUE, 9, 302, ((2, 0, 60),))

    # 0-lesson incomplete predecessor -> PRECEDENCE_VIOLATION on editable target
    snap_zero = replace(_snapshot((source, target)), precedences=((1, 2),))
    cand_zero = CandidateSchedule(
        lessons=(target_lesson,),
        unplaced=(UnplacedModule(1, 1, 120),),
    )
    report_zero = validate_candidate(snap_zero, cand_zero)
    assert ValidationViolationCode.PRECEDENCE_VIOLATION in {v.code for v in report_zero.violations}

    # Partially-placed incomplete predecessor -> PRECEDENCE_VIOLATION on editable target
    source_partial = _lesson(1, 1, MON, 9, 301, ((1, 0, 60),))
    cand_partial = CandidateSchedule(
        lessons=(source_partial, target_lesson),
        unplaced=(UnplacedModule(1, 1, 60),),
    )
    report_partial = validate_candidate(snap_zero, cand_partial)
    assert ValidationViolationCode.PRECEDENCE_VIOLATION in {
        v.code for v in report_partial.violations
    }

    # Protected target lesson remains exempt even when predecessor is incomplete
    snap_protected = replace(
        _snapshot((source, target), protected=(target_lesson,)),
        precedences=((1, 2),),
    )
    report_protected = validate_candidate(snap_protected, cand_partial)
    assert ValidationViolationCode.PRECEDENCE_VIOLATION not in {
        v.code for v in report_protected.violations
    }
    assert report_protected.valid, report_protected.violations


def test_w01_w06_serialization_omits_defaults_and_round_trips() -> None:
    a = Assignment(1, (10,), 101, 201, frozenset({301}), (ModuleRequirement(1, 1, 120),))
    lesson = _lesson(1, 1, MON, 9, 301, ((1, 0, 60),))

    # Candidate with empty unplaced omits key and keeps legacy digest shape
    empty_cand = CandidateSchedule((lesson,))
    empty_dict = candidate_to_dict(empty_cand)
    assert "unplaced" not in empty_dict
    assert candidate_from_dict(empty_dict) == empty_cand
    assert candidate_digest(empty_cand) == candidate_digest(candidate_from_dict(empty_dict))

    # Candidate with non-empty unplaced round-trips canonically
    partial_cand = CandidateSchedule(
        (lesson,),
        unplaced=(UnplacedModule(1, 1, 60),),
    )
    partial_dict = candidate_to_dict(partial_cand)
    assert partial_dict["unplaced"] == [[1, 1, 60]]
    assert candidate_from_dict(partial_dict) == partial_cand

    # Snapshot with authorized=None omits key
    snap_none = _snapshot((a,), authorized=None)
    dict_none = snapshot_to_dict(snap_none)
    assert "authorized_after_preferred_class_ids" not in dict_none
    assert snapshot_from_dict(dict_none).authorized_after_preferred_class_ids is None

    # Snapshot with authorized=frozenset() serializes [] and round-trips to frozenset()
    snap_empty = _snapshot((a,), authorized=frozenset())
    dict_empty = snapshot_to_dict(snap_empty)
    assert dict_empty["authorized_after_preferred_class_ids"] == []
    assert snapshot_from_dict(dict_empty).authorized_after_preferred_class_ids == frozenset()

    # Snapshot with authorized=frozenset({2, 1}) serializes sorted [1, 2] and round-trips
    snap_ids = _snapshot((a,), authorized=frozenset({2, 1}))
    dict_ids = snapshot_to_dict(snap_ids)
    assert dict_ids["authorized_after_preferred_class_ids"] == [1, 2]
    assert snapshot_from_dict(dict_ids).authorized_after_preferred_class_ids == frozenset({1, 2})
