"""TDD tests for Phase 2 S3: partial orchestration, diagnostics and proposal payload."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, time, timedelta
from time import monotonic, sleep

import pytest

import app.scheduler.infrastructure.search as search_module
from app.scheduler.application.generation import generate_complete
from app.scheduler.application.publishing import (
    initial_proposal_payload,
    plan_recovery_allocations,
    recovery_proposal_payload,
)
from app.scheduler.application.recovery import repair_schedule
from app.scheduler.composition import generate_schedule, repair_published_schedule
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
from app.scheduler.domain.candidate_validation import validate_candidate
from app.scheduler.domain.diagnostics import (
    DiagnosisCode,
    diagnose_partial,
    estimate_extra_school_days_by_class,
    places_no_new_lesson,
    unplaced_cause_map,
)
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice, UnplacedModule
from app.scheduler.domain.quality import measure_initial_quality
from app.scheduler.domain.recovery import RecoveryPolicy, measure_recovery_quality
from app.scheduler.domain.results import (
    OUTCOME_CANCELLED,
    OUTCOME_COMPLETE,
    OUTCOME_FAILED,
    OUTCOME_INCONCLUSIVE,
    OUTCOME_INFEASIBLE,
    OUTCOME_INVALID_INPUT,
    OUTCOME_PARTIAL,
    SearchOutcome,
)
from app.scheduler.infrastructure.annual_model import (
    STATUS_INCONCLUSIVE as ANNUAL_INCONCLUSIVE,
)
from app.scheduler.infrastructure.annual_model import (
    STATUS_INFEASIBLE as ANNUAL_INFEASIBLE,
)
from app.scheduler.infrastructure.annual_model import AnnualPlan
from app.scheduler.infrastructure.placement_model import (
    STATUS_INCONCLUSIVE as PLACEMENT_INCONCLUSIVE,
)
from app.scheduler.infrastructure.placement_model import (
    STATUS_INFEASIBLE as PLACEMENT_INFEASIBLE,
)
from app.scheduler.infrastructure.placement_model import PlacementOutcome
from app.scheduler.infrastructure.search import (
    search_adaptive_schedule,
    search_complete_schedule,
)

TZ = "Europe/Lisbon"
ORIGIN = date(2026, 9, 21)  # Monday
PREFERRED = date(2026, 9, 25)  # Friday (5 school days)
HARD = date(2026, 10, 2)  # Next Friday (10 school days)

# 2 x 60m slots per day Mon-Fri = 120m/day, 600m/week
GRID = tuple(
    GridSlot(day_of_week=wd, start_local=start, end_local=end)
    for wd in range(5)
    for start, end in ((time(9, 0), time(10, 0)), (time(10, 0), time(11, 0)))
)

POLICY = RecoveryPolicy(
    version="test-p2-s3",
    daily_slopes=tuple(range(1, (PREFERRED - ORIGIN).days + 1)),
    disruption_weight=1,
    move_cost=10,
    insert_cost=12,
    remove_cost=15,
    room_change_cost=3,
    urgency_horizon_days=4,
    urgency_slope=1,
    recurrence_penalty=1,
)


def _periods(start: date = ORIGIN, end: date = HARD) -> tuple[Period, ...]:
    out: list[Period] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            for s, e in ((time(9, 0), time(10, 0)), (time(10, 0), time(11, 0))):
                out.append(normalize_period(cur, s, e, TZ))
        cur += timedelta(days=1)
    return tuple(out)


def _assignment(
    aid: int,
    class_ids: tuple[int, ...],
    teacher_id: int,
    minutes: int,
    *,
    subject_id: int | None = None,
    module_id: int | None = None,
    rooms: frozenset[int] | None = None,
) -> Assignment:
    return Assignment(
        assignment_id=aid,
        class_ids=class_ids,
        subject_id=subject_id or aid,
        teacher_id=teacher_id,
        eligible_room_ids=rooms or frozenset({aid}),
        modules=(ModuleRequirement(module_id or aid, 1, minutes),),
    )


def _snapshot(
    assignments: tuple[Assignment, ...],
    *,
    strategy: SchedulingStrategy = SchedulingStrategy.COMPLETE_GENERATION,
    origin: date = ORIGIN,
    preferred: date = PREFERRED,
    hard: date = HARD,
    unavailable: tuple[Unavailability, ...] = (),
    protected_lessons: tuple[ScheduledLesson, ...] = (),
    baseline_lessons: tuple[ScheduledLesson, ...] = (),
    authorized_after_preferred: frozenset[int] | None = None,
    open_debt_minutes: dict[int, int] | None = None,
    claim_assignments: dict[int, int] | None = None,
    active_version_id: int | None = None,
    teacher_presence: tuple[TeacherPresenceRule, ...] = (),
) -> PlanningSnapshot:
    return PlanningSnapshot(
        strategy=strategy,
        origin=origin,
        preferred_end_date=preferred,
        hard_end_date=hard,
        timezone_name=TZ,
        grid_slots=GRID,
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=unavailable,
        protected_lessons=protected_lessons,
        baseline_lessons=baseline_lessons,
        authorized_after_preferred_class_ids=authorized_after_preferred,
        open_debt_minutes=open_debt_minutes or {},
        claim_assignments=claim_assignments or {},
        active_version_id=active_version_id,
        teacher_presence=teacher_presence,
    )


def _lesson(
    lesson_id: int,
    assignment_id: int,
    school_date: date,
    start: time,
    end: time,
    room_id: int,
    module_id: int,
    offset: int,
    credit: int | None = None,
) -> ScheduledLesson:
    p = normalize_period(school_date, start, end, TZ)
    c = p.duration_minutes if credit is None else credit
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=assignment_id,
        period=p,
        room_id=room_id,
        credit_minutes=c,
        slices=(ModuleSlice(lesson_id, module_id, offset, c),),
    )


# ---------------------------------------------------------------------------
# 1. F2-R01 & W13: 3 classes (1 overloaded +10h = 600m) + authorized late excess_days
# ---------------------------------------------------------------------------


def test_partial_construction_reuses_snapshot_when_baseline_lessons_are_equal(monkeypatch):
    snap = _snapshot(
        (_assignment(1, (1,), 1, 60),), strategy=SchedulingStrategy.ADAPTIVE_RECOVERY
    )
    profile = search_module._SearchProfile(CandidateSchedule(()), POLICY)
    real_replace = search_module.replace
    replaced = []

    def counted_replace(obj, *args, **kwargs):
        if obj is snap and "baseline_lessons" in kwargs:
            replaced.append(kwargs["baseline_lessons"])
        return real_replace(obj, *args, **kwargs)

    monkeypatch.setattr(search_module, "replace", counted_replace)
    real_construct = search_module.construct_recovery
    captured = []

    def capture(planning, *args, **kwargs):
        captured.append(planning)
        return real_construct(planning, *args, **kwargs)

    monkeypatch.setattr(search_module, "construct_recovery", capture)

    outcome = search_module._run_partial_construction(
        snap,
        _periods(ORIGIN, PREFERRED),
        profile,
        start=0.0,
        deadline=monotonic() + 10,
        should_cancel=None,
        phase_totals={},
        rounds=0,
        excluded=[],
    )

    assert replaced == []
    assert captured and all(planning is snap for planning in captured)
    assert outcome.candidate is not None


def test_partial_construction_replaces_a_different_baseline(monkeypatch):
    old = _lesson(100, 1, ORIGIN, time(10), time(11), 1, 1, 0)
    new = _lesson(200, 1, ORIGIN, time(9), time(10), 1, 1, 0)
    snap = _snapshot(
        (_assignment(1, (1,), 1, 60),),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        baseline_lessons=(old,),
    )
    baseline = CandidateSchedule((new,))
    profile = search_module._SearchProfile(baseline, POLICY)
    real_replace = search_module.replace
    replaced = []

    def counted_replace(obj, *args, **kwargs):
        if obj is snap and "baseline_lessons" in kwargs:
            replaced.append(kwargs["baseline_lessons"])
        return real_replace(obj, *args, **kwargs)

    monkeypatch.setattr(search_module, "replace", counted_replace)

    outcome = search_module._run_partial_construction(
        snap,
        _periods(ORIGIN, PREFERRED),
        profile,
        start=0.0,
        deadline=monotonic() + 10,
        should_cancel=None,
        phase_totals={},
        rounds=0,
        excluded=[],
    )

    assert replaced == [baseline.lessons]
    assert outcome.candidate is not None
    assert 200 in {
        row.lesson_id for row in outcome.candidate.lessons
    } | {row.source_lesson_id for row in outcome.candidate.lessons}


def test_adaptive_search_avoids_replacing_an_equal_baseline(monkeypatch):
    published = (_lesson(1, 1, ORIGIN, time(9), time(10), 1, 1, 0),)
    snap = _snapshot(
        (_assignment(1, (1,), 1, 60),),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        baseline_lessons=tuple(list(published)),
    )
    baseline = CandidateSchedule(published)
    assert snap.baseline_lessons == baseline.lessons
    assert snap.baseline_lessons is not baseline.lessons
    real_replace = search_module.replace
    replaced = []

    def counted_replace(obj, *args, **kwargs):
        if obj is snap and "baseline_lessons" in kwargs:
            replaced.append(kwargs["baseline_lessons"])
        return real_replace(obj, *args, **kwargs)

    monkeypatch.setattr(search_module, "replace", counted_replace)
    real_construct = search_module.construct_recovery
    captured = []

    def capture(planning, *args, **kwargs):
        captured.append(planning)
        return real_construct(planning, *args, **kwargs)

    monkeypatch.setattr(search_module, "construct_recovery", capture)

    outcome = search_adaptive_schedule(
        snap,
        _periods(ORIGIN, PREFERRED),
        baseline,
        POLICY,
        stop_at_first_complete=True,
        time_limit_seconds=10.0,
    )

    assert replaced == []
    assert captured and captured[0] is snap
    assert outcome.status == OUTCOME_COMPLETE
    assert outcome.candidate is not None


def test_adaptive_search_replaces_a_different_baseline(monkeypatch):
    published = _lesson(2, 1, ORIGIN, time(9), time(10), 1, 1, 0)
    snap = _snapshot(
        (_assignment(1, (1,), 1, 60),), strategy=SchedulingStrategy.ADAPTIVE_RECOVERY
    )
    baseline = CandidateSchedule((published,))
    real_replace = search_module.replace
    replaced = []

    def counted_replace(obj, *args, **kwargs):
        if obj is snap and "baseline_lessons" in kwargs:
            replaced.append(kwargs["baseline_lessons"])
        return real_replace(obj, *args, **kwargs)

    monkeypatch.setattr(search_module, "replace", counted_replace)
    real_construct = search_module.construct_recovery
    captured = []

    def capture(planning, *args, **kwargs):
        captured.append(planning)
        return real_construct(planning, *args, **kwargs)

    monkeypatch.setattr(search_module, "construct_recovery", capture)

    outcome = search_adaptive_schedule(
        snap,
        _periods(ORIGIN, PREFERRED),
        baseline,
        POLICY,
        stop_at_first_complete=True,
        time_limit_seconds=10.0,
    )

    assert replaced == [baseline.lessons]
    assert captured and captured[0].baseline_lessons == baseline.lessons
    assert outcome.candidate is not None
    assert published.lesson_id in {
        row.lesson_id for row in outcome.candidate.lessons
    } | {row.source_lesson_id for row in outcome.candidate.lessons}



def test_f2_r01_and_w13_overloaded_class_returns_partial_with_payload_metrics() -> None:
    # Each class has 600m capacity Mon-Fri. Class 1 and 2 need 600m; class 3 needs 1200m (+600m).
    assignments = (
        _assignment(1, (1,), 1, 600),
        _assignment(2, (2,), 2, 600),
        _assignment(3, (3,), 3, 1200),
    )
    snap = _snapshot(assignments, authorized_after_preferred=frozenset())
    periods = _periods(ORIGIN, PREFERRED)

    result = generate_complete(
        snap,
        periods,
        search=search_complete_schedule,
        allow_partial=True,
        time_limit_seconds=10.0,
    )

    assert result.outcome == OUTCOME_PARTIAL
    assert result.candidate is not None
    assert result.report is not None and result.report.valid
    assert result.quality is not None
    assert result.completion is not None
    assert set(result.quality.completion_dates) == {1, 2}
    assert result.quality.incomplete_class_ids == (3,)
    assert result.completion.incomplete_class_ids == (3,)
    assert sum(u.minutes for u in result.candidate.unplaced) == 600
    assert {u.assignment_id for u in result.candidate.unplaced} == {3}

    payload = initial_proposal_payload(
        snap,
        result.candidate,
        quality=result.quality,
        report=result.report,
        evidence=result.evidence,
        diagnoses=result.diagnoses,
        periods=periods,
    )
    assert payload.metrics["result_code"] == OUTCOME_PARTIAL
    assert payload.metrics["unplaced_total_minutes"] == 600
    assert payload.metrics["incomplete_class_ids"] == [3]
    assert payload.metrics["extra_school_days_by_class"]["3"] > 0
    assert len(payload.metrics["unplaced"]) == 1
    assert payload.metrics["unplaced"][0]["assignment_id"] == 3
    assert payload.metrics["unplaced"][0]["minutes"] == 600
    assert payload.metrics["unplaced"][0]["class_ids"] == [3]
    assert payload.metrics["unplaced"][0]["teacher_id"] == 3
    assert payload.metrics["unplaced"][0]["cause_code"] == (
        DiagnosisCode.INSUFFICIENT_CLASS_TIME.value
    )


def test_w13_authorized_late_completion_reports_real_excess_days_on_first_generation() -> None:
    # Class 1 needs 720m: fits in HARD (10 days = 1200m), finishes after PREFERRED (5 days = 600m).
    snap = _snapshot(
        (_assignment(1, (1,), 1, 720),),
        authorized_after_preferred=frozenset({1}),
    )
    periods = _periods(ORIGIN, HARD)

    result = generate_complete(
        snap,
        periods,
        search=search_complete_schedule,
        allow_partial=True,
        time_limit_seconds=10.0,
    )

    assert result.outcome == OUTCOME_COMPLETE
    assert result.candidate is not None
    assert result.report is not None and result.quality is not None
    assert result.report.completion_dates[1] > PREFERRED

    payload = initial_proposal_payload(
        snap,
        result.candidate,
        quality=result.quality,
        report=result.report,
        evidence=result.evidence,
        diagnoses=result.diagnoses,
        periods=periods,
    )
    assert payload.metrics["result_code"] == OUTCOME_COMPLETE
    assert payload.metrics["excess_days"] == (result.report.completion_dates[1] - PREFERRED).days
    assert payload.metrics["excess_days"] > 0


# ---------------------------------------------------------------------------
# 2. F2-R04 & F2-I02: complete search runs first; PARTIAL never emitted with empty unplaced
# ---------------------------------------------------------------------------


def test_f2_r04_solvable_case_completes_via_fallback_even_with_allow_partial(monkeypatch) -> None:
    snap = _snapshot((_assignment(1, (1,), 1, 120),))
    periods = _periods(ORIGIN, PREFERRED)
    monkeypatch.setattr(
        search_module,
        "plan_annual_quotas",
        lambda *_a, **_k: AnnualPlan(
            ANNUAL_INCONCLUSIVE, None, None, None, 0, False, 0.0, {"variables": 0}
        ),
    )
    constructive_calls: list[bool] = []

    def _constructive_misses(*_args, **kwargs):
        constructive_calls.append(kwargs.get("allow_partial", False))
        return None

    monkeypatch.setattr(search_module, "construct_schedule", _constructive_misses)

    result = generate_complete(
        snap,
        periods,
        search=search_complete_schedule,
        allow_partial=True,
        time_limit_seconds=10.0,
    )

    assert result.outcome == OUTCOME_COMPLETE
    assert result.candidate is not None
    assert result.candidate.unplaced == ()
    # The exact fallback completed, so the partial builder never ran (F2-I03).
    assert constructive_calls
    assert not any(constructive_calls)


def test_f2_i02_partial_outcome_with_empty_unplaced_is_normalized_to_complete() -> None:
    snap = _snapshot((_assignment(1, (1,), 1, 60),))
    periods = _periods(ORIGIN, PREFERRED)
    lesson = _lesson(1, 1, ORIGIN, time(9, 0), time(10, 0), 1, 1, 0)
    candidate = CandidateSchedule((lesson,), unplaced=())

    def lying_search(*_args, **_kwargs):
        return SearchOutcome(
            OUTCOME_PARTIAL,
            candidate,
            0,
            None,
            "should normalize to COMPLETE",
            0.01,
            {},
            measure_initial_quality(snap, candidate),
        )

    result = generate_complete(snap, periods, search=lying_search, allow_partial=True)

    assert result.outcome == OUTCOME_COMPLETE
    assert result.candidate is not None and result.candidate.unplaced == ()


# ---------------------------------------------------------------------------
# 3. F2-R05: shared teacher shortage across 2 classes
# ---------------------------------------------------------------------------


def test_f2_r05_shared_teacher_shortage_splits_unplaced_and_names_teacher() -> None:
    # Shared teacher 10 has 600m capacity (Mon-Fri 2h/day). Each class asks 420m => total 840m (240m deficit).
    assignments = (
        _assignment(1, (1,), 10, 420, rooms=frozenset({1})),
        _assignment(2, (2,), 10, 420, rooms=frozenset({2})),
    )
    snap = _snapshot(assignments, authorized_after_preferred=frozenset())
    periods = _periods(ORIGIN, PREFERRED)

    result = generate_complete(
        snap,
        periods,
        search=search_complete_schedule,
        allow_partial=True,
        time_limit_seconds=10.0,
    )

    assert result.outcome == OUTCOME_PARTIAL
    assert result.candidate is not None
    assert result.report is not None and result.report.valid
    unplaced_by_assignment = {u.assignment_id: u.minutes for u in result.candidate.unplaced}
    assert sum(unplaced_by_assignment.values()) == 240
    assert unplaced_by_assignment == {1: 120, 2: 120}
    teacher_diags = [
        d for d in result.diagnoses if d.code is DiagnosisCode.INSUFFICIENT_TEACHER_TIME
    ]
    assert teacher_diags
    assert any(d.affected_teacher_ids == (10,) for d in teacher_diags)
    causes = unplaced_cause_map(snap, result.candidate, periods)
    assert all(code is DiagnosisCode.INSUFFICIENT_TEACHER_TIME for code in causes.values())
    payload = initial_proposal_payload(
        snap,
        result.candidate,
        quality=result.quality,
        report=result.report,
        evidence=result.evidence,
        diagnoses=result.diagnoses,
        periods=periods,
    )
    # One school day gives the shared teacher only 120 min, so each class needs 2 days.
    assert payload.metrics["extra_school_days_by_class"] == {"1": 2, "2": 2}
    assert {row["teacher_id"] for row in payload.metrics["unplaced"]} == {10}


# ---------------------------------------------------------------------------
# 4. F2-R08 & W05: repair with open debt + shortage + no after-preferred auth
# ---------------------------------------------------------------------------


def test_f2_r08_and_w05_repair_partial_keeps_editable_before_preferred_and_reserves_debt() -> None:
    # 10 slots Mon-Fri = 600m available up to PREFERRED. Demand = 720m, open debt = 720m.
    assignment = _assignment(1, (1,), 1, 720)
    baseline = CandidateSchedule(
        (
            _lesson(1, 1, ORIGIN, time(9, 0), time(10, 0), 1, 1, 0),
            _lesson(2, 1, ORIGIN, time(10, 0), time(11, 0), 1, 1, 60),
        )
    )
    snap = _snapshot(
        (assignment,),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        baseline_lessons=baseline.lessons,
        authorized_after_preferred=frozenset(),
        open_debt_minutes={1: 720},
        claim_assignments={1: 1},
        active_version_id=1,
    )
    periods = _periods(ORIGIN, HARD)

    result = repair_schedule(
        snap,
        periods,
        baseline,
        search=search_adaptive_schedule,
        policy=POLICY,
        allow_partial=True,
        time_limit_seconds=10.0,
    )

    assert result.outcome == OUTCOME_PARTIAL
    assert result.candidate is not None
    assert result.report is not None and result.report.valid
    assert all(lesson.period.school_date <= PREFERRED for lesson in result.candidate.lessons)
    placed_credit = sum(lesson.credit_minutes for lesson in result.candidate.lessons)
    assert placed_credit == 600
    assert sum(u.minutes for u in result.candidate.unplaced) == 120

    allocations = plan_recovery_allocations(snap, result.candidate)
    assert sum(row.minutes for row in allocations) == placed_credit

    # Verify W05 safety: debt exceeding placed + unplaced still raises ValueError
    over_snap = replace(snap, open_debt_minutes={1: 721})
    with pytest.raises(ValueError, match="exceeds the candidate credit"):
        plan_recovery_allocations(over_snap, result.candidate)

    # Multiple claims combined exceeding unplaced allowance also raises ValueError
    two_claims_snap = replace(
        snap,
        open_debt_minutes={1: 600, 2: 100, 3: 100},
        claim_assignments={1: 1, 2: 1, 3: 1},
    )
    with pytest.raises(ValueError, match="exceeds the candidate credit"):
        plan_recovery_allocations(two_claims_snap, result.candidate)


# ---------------------------------------------------------------------------
# 5. F2-R09 (engine): revoked authorization drops future editable lessons past preferred
# ---------------------------------------------------------------------------


def test_f2_r09_revoked_authorization_keeps_protected_and_drops_future_after_preferred() -> None:
    protected = _lesson(1, 1, date(2026, 9, 28), time(9, 0), time(10, 0), 1, 1, 0)
    future_late = _lesson(2, 1, date(2026, 9, 29), time(9, 0), time(10, 0), 1, 1, 60)
    # Assignment 1 (120m) keeps its protected lesson on 2026-09-28 (> PREFERRED) and can place
    # nothing earlier or later without authorization. Assignment 2 (120m) has one free slot
    # before PREFERRED, so one new lesson is placed and the rest of both stays unplaced.
    periods = _periods(ORIGIN, HARD)
    first_slot = periods[0]
    unavailable = tuple(
        Unavailability(UnavailableResource.CLASS, 2, p)
        for p in periods
        if p.school_date <= PREFERRED and p != first_slot
    )
    assignments = (_assignment(1, (1,), 1, 120), _assignment(2, (2,), 2, 120))
    baseline = CandidateSchedule((protected, future_late))
    snap = _snapshot(
        assignments,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        protected_lessons=(protected,),
        baseline_lessons=baseline.lessons,
        unavailable=unavailable,
        authorized_after_preferred=frozenset(),
    )

    result = repair_schedule(
        snap,
        periods,
        baseline,
        search=search_adaptive_schedule,
        policy=POLICY,
        allow_partial=True,
        time_limit_seconds=10.0,
    )

    assert result.outcome == OUTCOME_PARTIAL
    assert result.candidate is not None
    assert result.report is not None and result.report.valid
    assert protected in result.candidate.lessons
    editable = [lesson for lesson in result.candidate.lessons if lesson != protected]
    assert [lesson.period for lesson in editable] == [first_slot]
    assert {(u.assignment_id, u.minutes) for u in result.candidate.unplaced} == {(1, 60), (2, 60)}


# ---------------------------------------------------------------------------
# 6. F2-R13 & F2-I07: inconclusive / timeout / cancel NEVER become PARTIAL
# ---------------------------------------------------------------------------


def test_f2_r13_inconclusive_search_never_becomes_partial_and_blames_no_class(monkeypatch) -> None:
    snap = _snapshot((_assignment(1, (1,), 1, 120),))
    periods = _periods(ORIGIN, PREFERRED)
    monkeypatch.setattr(
        search_module,
        "plan_annual_quotas",
        lambda *_a, **_k: AnnualPlan(
            ANNUAL_INCONCLUSIVE, None, None, None, 0, False, 0.0, {"variables": 0}
        ),
    )
    monkeypatch.setattr(
        search_module,
        "solve_placement",
        lambda *_a, **_k: PlacementOutcome(PLACEMENT_INCONCLUSIVE, None, None, 0.0, "X", {}),
    )
    monkeypatch.setattr(search_module, "construct_schedule", lambda *_a, **_k: None)

    gen = generate_complete(
        snap,
        periods,
        search=search_complete_schedule,
        allow_partial=True,
        time_limit_seconds=5.0,
    )
    assert gen.outcome == OUTCOME_INCONCLUSIVE
    assert gen.candidate is None
    assert all(d.affected_class_ids == () for d in gen.diagnoses)

    adaptive_snap = replace(snap, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    rep = repair_schedule(
        adaptive_snap,
        periods,
        CandidateSchedule(()),
        search=search_adaptive_schedule,
        policy=POLICY,
        allow_partial=True,
        time_limit_seconds=5.0,
    )
    assert rep.outcome == OUTCOME_INCONCLUSIVE
    assert rep.candidate is None
    assert all(d.affected_class_ids == () for d in rep.diagnoses)


def test_f2_i07_cancellation_returns_cancelled_with_allow_partial() -> None:
    snap = _snapshot((_assignment(1, (1,), 1, 120),))
    periods = _periods(ORIGIN, PREFERRED)

    gen = generate_complete(
        snap,
        periods,
        search=search_complete_schedule,
        allow_partial=True,
        should_cancel=lambda: True,
        time_limit_seconds=5.0,
    )
    assert gen.outcome == OUTCOME_CANCELLED
    assert gen.candidate is None


# ---------------------------------------------------------------------------
# 7. F2-R18 & W03: zero lessons -> INFEASIBLE; isolated joint unit -> PARTIAL
# ---------------------------------------------------------------------------


def test_f2_r18_zero_eligible_periods_returns_infeasible_not_empty_proposal() -> None:
    snap = _snapshot((_assignment(1, (1,), 1, 120),))

    result = generate_complete(
        snap,
        (),
        search=search_complete_schedule,
        allow_partial=True,
        time_limit_seconds=5.0,
    )

    assert result.outcome == OUTCOME_INFEASIBLE
    assert result.candidate is None


def test_f2_d01_and_r18_isolated_joint_unit_allows_other_unit_to_schedule_partially() -> None:
    periods = _periods(ORIGIN, PREFERRED)
    # Normal unit 1 (class 1, teacher 1) fits easily.
    normal = _assignment(1, (1,), 1, 120, rooms=frozenset({1}))
    # Joint unit 2 (classes 1 and 2, teacher 2) has class 2 completely unavailable -> isolated!
    joint = _assignment(2, (1, 2), 2, 120, rooms=frozenset({2}))
    unavailable = tuple(Unavailability(UnavailableResource.CLASS, 2, p) for p in periods)
    snap = _snapshot((normal, joint), unavailable=unavailable)

    result = generate_complete(
        snap,
        periods,
        search=search_complete_schedule,
        allow_partial=True,
        time_limit_seconds=10.0,
    )

    assert result.outcome == OUTCOME_PARTIAL
    assert result.candidate is not None
    assert result.report is not None and result.report.valid
    assert sum(lesson.credit_minutes for lesson in result.candidate.lessons) == 120
    assert {lesson.assignment_id for lesson in result.candidate.lessons} == {1}
    assert [(u.assignment_id, u.minutes) for u in result.candidate.unplaced] == [(2, 120)]
    joint_diags = [d for d in result.diagnoses if d.code is DiagnosisCode.JOINT_NO_COMMON_TIME]
    assert joint_diags
    causes = unplaced_cause_map(snap, result.candidate, periods)
    assert causes[(2, 2)] is DiagnosisCode.JOINT_NO_COMMON_TIME


# ---------------------------------------------------------------------------
# 8. F2-R19 & W07: protected lesson after preferred with revoked auth never FAILS
# ---------------------------------------------------------------------------


def test_f2_r19_protected_lesson_after_preferred_with_revoked_auth_never_fails() -> None:
    protected = _lesson(1, 1, date(2026, 9, 28), time(9, 0), time(10, 0), 1, 1, 0)
    # Assignment 1 can only be completed after the protected lesson, which is past PREFERRED.
    # Assignment 2 is free, so the update still places new lessons.
    assignments = (_assignment(1, (1,), 1, 120), _assignment(2, (2,), 2, 60))
    baseline = CandidateSchedule((protected,))
    snap = _snapshot(
        assignments,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        protected_lessons=(protected,),
        baseline_lessons=baseline.lessons,
        authorized_after_preferred=frozenset(),
    )
    periods = _periods(ORIGIN, HARD)

    result = repair_schedule(
        snap,
        periods,
        baseline,
        search=search_adaptive_schedule,
        policy=POLICY,
        allow_partial=True,
        time_limit_seconds=10.0,
    )

    assert result.outcome in {OUTCOME_COMPLETE, OUTCOME_PARTIAL}
    assert result.outcome != OUTCOME_FAILED
    assert result.candidate is not None
    assert protected in result.candidate.lessons
    assert any(lesson.assignment_id == 2 for lesson in result.candidate.lessons)


# ---------------------------------------------------------------------------
# 9. W05 defaults & configuration errors
# ---------------------------------------------------------------------------


def test_w05_defaults_keep_allow_partial_false_and_return_infeasible() -> None:
    assignment = _assignment(1, (1,), 1, 1200)
    gen_snap = _snapshot((assignment,))
    periods = _periods(ORIGIN, PREFERRED)

    assert generate_complete(gen_snap, periods, search=search_complete_schedule).outcome == (
        OUTCOME_INFEASIBLE
    )
    assert generate_schedule(gen_snap, periods).outcome == OUTCOME_INFEASIBLE

    rep_snap = replace(gen_snap, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    baseline = CandidateSchedule(())
    assert (
        repair_schedule(
            rep_snap, periods, baseline, search=search_adaptive_schedule, policy=POLICY
        ).outcome
        == OUTCOME_INFEASIBLE
    )
    assert repair_published_schedule(rep_snap, periods, baseline, POLICY).outcome == (
        OUTCOME_INFEASIBLE
    )


def test_f2_d09_configuration_errors_stop_even_with_allow_partial() -> None:
    periods = _periods(ORIGIN, PREFERRED)
    # Impossible teacher presence stops even with allow_partial=True.
    presence_snap = _snapshot(
        (_assignment(1, (1,), 1, 120),),
        teacher_presence=(
            TeacherPresenceRule(teacher_id=1, minimum_minutes=300, max_gap_minutes=0),
        ),
    )
    assert (
        generate_complete(
            presence_snap,
            periods,
            search=search_complete_schedule,
            allow_partial=True,
        ).outcome
        == OUTCOME_INFEASIBLE
    )
    # residual < 0 (via monkeypatched residual_minutes since Snapshot guards static invariants)
    from unittest.mock import patch

    snap = _snapshot((_assignment(1, (1,), 1, 60),))
    with patch("app.scheduler.application.generation.residual_minutes", return_value=-1):
        assert (
            generate_complete(
                snap,
                periods,
                search=search_complete_schedule,
                allow_partial=True,
            ).outcome
            == OUTCOME_INVALID_INPUT
        )


# ---------------------------------------------------------------------------
# 10. W13 empty completion_dates in completion report, summary and payloads
# ---------------------------------------------------------------------------


def test_w13_payloads_handle_all_classes_incomplete() -> None:
    snap = _snapshot((_assignment(1, (1,), 1, 120),))
    periods = _periods(ORIGIN, PREFERRED)
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 120),))
    report = validate_candidate(snap, candidate)
    quality = measure_initial_quality(snap, candidate)
    assert quality.completion_dates == {}
    assert quality.incomplete_class_ids == (1,)

    initial = initial_proposal_payload(
        snap,
        candidate,
        quality=quality,
        report=report,
        evidence=None,
        periods=periods,
    )
    assert initial.metrics["result_code"] == OUTCOME_PARTIAL
    assert initial.metrics["latest_completion_date"] is None
    assert initial.metrics["margin_days"] is None
    assert initial.metrics["excess_days"] == 0
    assert initial.metrics["classes_after_preferred"] == []
    assert initial.metrics["priority_summary"]["proposal"]["finish_early"] is None
    assert initial.metrics["unplaced_total_minutes"] == 120
    assert initial.metrics["extra_school_days_by_class"] == {"1": 1}

    adaptive_snap = replace(snap, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    rec_quality = measure_recovery_quality(adaptive_snap, CandidateSchedule(()), candidate, POLICY)
    recovery = recovery_proposal_payload(
        adaptive_snap,
        candidate,
        quality=rec_quality,
        report=report,
        evidence=None,
        periods=periods,
    )
    assert recovery.metrics["result_code"] == OUTCOME_PARTIAL
    assert recovery.metrics["latest_completion_date"] is None
    assert recovery.metrics["priority_summary"]["proposal"]["finish_early"] is None
    assert estimate_extra_school_days_by_class(snap, candidate, periods) == {1: 1}
    assert diagnose_partial(snap, CandidateSchedule(()), periods) == ()
    assert diagnose_partial(snap, candidate, periods)


# ---------------------------------------------------------------------------
# 11. Review fixes: extra school days, payload contract, zero new lessons, causes
# ---------------------------------------------------------------------------


def test_extra_school_days_follow_the_class_own_availability() -> None:
    # Class 1 is only available Monday and Tuesday: 240 min per week, i.e. 48 min per school day.
    periods = _periods(ORIGIN, HARD)
    unavailable = tuple(
        Unavailability(UnavailableResource.CLASS, 1, p)
        for p in periods
        if p.school_date.weekday() > 1
    )
    snap = _snapshot((_assignment(1, (1,), 1, 480),), unavailable=unavailable)
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 240),))

    assert estimate_extra_school_days_by_class(snap, candidate, periods) == {1: 5}


def test_payload_with_unplaced_demand_requires_periods_and_complete_payload_omits_partial_keys():
    snap = _snapshot((_assignment(1, (1,), 1, 120),))
    partial = CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 120),))
    report = validate_candidate(snap, partial)
    quality = measure_initial_quality(snap, partial)
    with pytest.raises(ValueError, match="Periods are required"):
        initial_proposal_payload(snap, partial, quality=quality, report=report, evidence=None)
    adaptive = replace(snap, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
    rec_quality = measure_recovery_quality(adaptive, CandidateSchedule(()), partial, POLICY)
    with pytest.raises(ValueError, match="Periods are required"):
        recovery_proposal_payload(
            adaptive, partial, quality=rec_quality, report=report, evidence=None
        )

    complete = CandidateSchedule(
        (
            _lesson(1, 1, ORIGIN, time(9, 0), time(10, 0), 1, 1, 0),
            _lesson(2, 1, ORIGIN, time(10, 0), time(11, 0), 1, 1, 60),
        )
    )
    payload = initial_proposal_payload(
        snap,
        complete,
        quality=measure_initial_quality(snap, complete),
        report=validate_candidate(snap, complete),
        evidence=None,
    )
    assert payload.metrics["result_code"] == OUTCOME_COMPLETE
    for key in (
        "unplaced",
        "unplaced_total_minutes",
        "incomplete_class_ids",
        "extra_school_days_by_class",
    ):
        assert key not in payload.metrics


def test_places_no_new_lesson_ignores_protected_lessons() -> None:
    protected = _lesson(1, 1, date(2026, 9, 28), time(9, 0), time(10, 0), 1, 1, 0)
    snap = _snapshot(
        (_assignment(1, (1,), 1, 120),),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        protected_lessons=(protected,),
        baseline_lessons=(protected,),
    )
    only_protected = CandidateSchedule((protected,), unplaced=(UnplacedModule(1, 1, 60),))
    fresh = _lesson(2, 1, ORIGIN, time(9, 0), time(10, 0), 1, 1, 60)
    with_new = CandidateSchedule((fresh, protected))

    assert places_no_new_lesson(snap, only_protected)
    assert not places_no_new_lesson(snap, with_new)
    assert not places_no_new_lesson(
        replace(snap, protected_lessons=(), baseline_lessons=()), with_new
    )


def test_w03_repair_that_places_no_new_lesson_is_infeasible_not_partial() -> None:
    protected = _lesson(1, 1, date(2026, 9, 28), time(9, 0), time(10, 0), 1, 1, 0)
    periods = _periods(ORIGIN, HARD)
    unavailable = tuple(
        Unavailability(UnavailableResource.CLASS, 1, p)
        for p in periods
        if p.start_utc != protected.period.start_utc
    )
    baseline = CandidateSchedule((protected,))
    snap = _snapshot(
        (_assignment(1, (1,), 1, 120),),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        protected_lessons=(protected,),
        baseline_lessons=baseline.lessons,
        unavailable=unavailable,
        authorized_after_preferred=frozenset(),
    )

    result = repair_schedule(
        snap,
        periods,
        baseline,
        search=search_adaptive_schedule,
        policy=POLICY,
        allow_partial=True,
        time_limit_seconds=10.0,
    )

    assert result.outcome == OUTCOME_INFEASIBLE
    assert result.candidate is None


def test_f2_d16_joint_unit_reports_class_time_for_every_uncovered_class() -> None:
    # Class 1 is over capacity (720 > 600 min), class 2 only shares the joint unit.
    periods = _periods(ORIGIN, PREFERRED)
    snap = _snapshot(
        (
            _assignment(1, (1,), 1, 600, rooms=frozenset({1})),
            _assignment(2, (1, 2), 2, 120, rooms=frozenset({2})),
        )
    )
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(2, 2, 120),))

    diagnoses = diagnose_partial(snap, candidate, periods)

    class_scopes = {d.scope for d in diagnoses if d.code is DiagnosisCode.INSUFFICIENT_CLASS_TIME}
    assert class_scopes == {"CLASS:1", "CLASS:2"}


# ---------------------------------------------------------------------------
# 12. Search paths that reach (or must not reach) partial construction
# ---------------------------------------------------------------------------


def _partial_search_fixture(monkeypatch, *, annual_status: str, placement_status):
    """Complete routes fail on purpose; the partial constructor returns 60 of 120 min."""
    snap = _snapshot((_assignment(1, (1,), 1, 120),))
    periods = _periods(ORIGIN, HARD)
    partial = CandidateSchedule(
        (_lesson(1, 1, ORIGIN, time(9, 0), time(10, 0), 1, 1, 0),),
        unplaced=(UnplacedModule(1, 1, 60),),
    )
    partial_calls: list[bool] = []

    def constructor(*_args, **kwargs):
        if kwargs.get("allow_partial", False):
            partial_calls.append(True)
            return partial
        return None

    monkeypatch.setattr(
        search_module,
        "plan_annual_quotas",
        lambda *_a, **_k: AnnualPlan(annual_status, None, None, None, 0, False, 0.0, {}),
    )
    monkeypatch.setattr(search_module, "solve_placement", placement_status)
    monkeypatch.setattr(search_module, "construct_schedule", constructor)
    return snap, periods, partial_calls


def test_f2_r13_partial_is_reached_when_the_full_horizon_fallback_proves_infeasible(
    monkeypatch,
) -> None:
    snap, periods, partial_calls = _partial_search_fixture(
        monkeypatch,
        annual_status=ANNUAL_INCONCLUSIVE,
        placement_status=lambda *_a, **_k: PlacementOutcome(
            PLACEMENT_INFEASIBLE, None, None, 0.0, "X", {}
        ),
    )

    result = generate_complete(
        snap, periods, search=search_complete_schedule, allow_partial=True, time_limit_seconds=10.0
    )

    assert partial_calls
    assert result.outcome == OUTCOME_PARTIAL
    assert [(u.assignment_id, u.minutes) for u in result.candidate.unplaced] == [(1, 60)]


def test_f2_r13_partial_is_reached_when_the_annual_relaxation_is_exhausted(monkeypatch) -> None:
    snap, periods, partial_calls = _partial_search_fixture(
        monkeypatch,
        annual_status=ANNUAL_INFEASIBLE,
        placement_status=lambda *_a, **_k: PlacementOutcome(
            PLACEMENT_INCONCLUSIVE, None, None, 0.0, "X", {}
        ),
    )

    result = generate_complete(
        snap, periods, search=search_complete_schedule, allow_partial=True, time_limit_seconds=10.0
    )

    assert partial_calls
    assert result.outcome == OUTCOME_PARTIAL


def test_f2_i07_infeasible_early_horizon_but_inconclusive_full_horizon_is_not_partial(
    monkeypatch,
) -> None:
    periods = _periods(ORIGIN, HARD)

    def placement(_snapshot, horizon_periods, **_kwargs):
        status = (
            PLACEMENT_INFEASIBLE if len(horizon_periods) < len(periods) else PLACEMENT_INCONCLUSIVE
        )
        return PlacementOutcome(status, None, None, 0.0, "X", {})

    snap, _periods_again, partial_calls = _partial_search_fixture(
        monkeypatch, annual_status=ANNUAL_INCONCLUSIVE, placement_status=placement
    )

    result = generate_complete(
        snap, periods, search=search_complete_schedule, allow_partial=True, time_limit_seconds=10.0
    )

    assert not partial_calls
    assert result.outcome == OUTCOME_INCONCLUSIVE
    assert result.candidate is None


def test_f2_i07_timeout_during_partial_construction_is_inconclusive_and_blames_no_class(
    monkeypatch,
) -> None:
    # 1200 min in a 600 min window: the capacity check skips the complete search.
    snap = _snapshot((_assignment(1, (1,), 1, 1200),))
    periods = _periods(ORIGIN, PREFERRED)

    def slow_constructor(*_args, **_kwargs):
        sleep(0.6)
        return None

    monkeypatch.setattr(search_module, "construct_schedule", slow_constructor)

    result = generate_complete(
        snap, periods, search=search_complete_schedule, allow_partial=True, time_limit_seconds=0.5
    )

    assert result.outcome == OUTCOME_INCONCLUSIVE
    assert result.candidate is None
    assert all(d.affected_class_ids == () for d in result.diagnoses)
    assert not any(d.code is DiagnosisCode.INSUFFICIENT_CLASS_TIME for d in result.diagnoses)
