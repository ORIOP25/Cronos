"""F3-R21/F3-R22: inactive teacher assignments stay in the snapshot but are not scheduled."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from time import monotonic

from app.scheduler.application.generation import generate_complete
from app.scheduler.application.publishing import initial_proposal_payload
from app.scheduler.application.recovery import repair_schedule
from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
)
from app.scheduler.domain.candidate_validation import (
    VALIDATOR_VERSION,
    ValidationViolationCode,
    validate_candidate,
)
from app.scheduler.domain.capacity import has_inactive_residual
from app.scheduler.domain.diagnostics import (
    DiagnosisCode,
    diagnose_partial,
    diagnose_teacher_presence_rules,
    unplaced_cause_map,
)
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice, UnplacedModule
from app.scheduler.domain.recovery import RecoveryPolicy
from app.scheduler.domain.results import OUTCOME_COMPLETE, OUTCOME_INFEASIBLE, OUTCOME_PARTIAL
from app.scheduler.domain.serialization import snapshot_from_dict, snapshot_to_dict
from app.scheduler.domain.teacher_presence import impossible_presence_teacher_ids
from app.scheduler.infrastructure import queries as query_read_model
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.search import (
    search_adaptive_schedule,
    search_complete_schedule,
)

TZ = "Europe/Lisbon"
ORIGIN = date(2026, 9, 21)  # Monday
PREFERRED = date(2026, 9, 25)  # Friday
HARD = date(2026, 10, 2)
WEDNESDAY_NOON = datetime(2026, 9, 23, 12, 0, tzinfo=UTC)
HOURS = (9, 10)
MONDAY = ORIGIN
THURSDAY = date(2026, 9, 24)
FRIDAY = date(2026, 9, 25)

POLICY = RecoveryPolicy(
    version="test-inactive-teacher",
    daily_slopes=tuple(range(1, 21)),
    disruption_weight=1,
    move_cost=10,
    insert_cost=12,
    remove_cost=15,
    room_change_cost=3,
    urgency_horizon_days=4,
    urgency_slope=1,
    recurrence_penalty=1,
)


def _weekdays(start: date, count: int) -> tuple[date, ...]:
    days: list[date] = []
    current = start
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return tuple(days)


def _periods(start: date = ORIGIN, end: date = HARD) -> tuple[Period, ...]:
    return tuple(
        normalize_period(day, time(hour), time(hour + 1), TZ)
        for day in _weekdays(start, 10)
        if day <= end
        for hour in HOURS
    )


def _grid_slots() -> tuple[GridSlot, ...]:
    return tuple(
        GridSlot(weekday, time(hour), time(hour + 1)) for weekday in range(5) for hour in HOURS
    )


def _assignment(identity: int, teacher_id: int, module_id: int, minutes: int = 60) -> Assignment:
    return Assignment(
        assignment_id=identity,
        class_ids=(10,),
        subject_id=101,
        teacher_id=teacher_id,
        eligible_room_ids=frozenset({301}),
        modules=(ModuleRequirement(module_id, 1, minutes),),
    )


def _snapshot(
    assignments: tuple[Assignment, ...],
    *,
    strategy: SchedulingStrategy = SchedulingStrategy.COMPLETE_GENERATION,
    inactive_teacher_ids: frozenset[int] = frozenset(),
    **changes,
) -> PlanningSnapshot:
    values = {
        "strategy": strategy,
        "origin": ORIGIN,
        "preferred_end_date": PREFERRED,
        "hard_end_date": HARD,
        "timezone_name": TZ,
        "grid_slots": _grid_slots(),
        "assignments": assignments,
        "executed_minutes": {},
        "blocked_dates": frozenset(),
        "unavailable": (),
        "inactive_teacher_ids": frozenset(inactive_teacher_ids),
    }
    values.update(changes)
    return PlanningSnapshot(**values)


def _lesson(
    lesson_id: int,
    assignment_id: int,
    when: Period,
    *,
    module_id: int,
    offset: int,
    credit: int | None = None,
    teacher_id: int | None = None,
) -> ScheduledLesson:
    minutes = when.duration_minutes if credit is None else credit
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=assignment_id,
        period=when,
        room_id=301,
        credit_minutes=minutes,
        slices=(ModuleSlice(lesson_id, module_id, offset, minutes),),
        teacher_id=teacher_id,
    )


def test_f3_r21_inactive_teacher_module_is_unplaced_and_other_modules_are_scheduled() -> None:
    periods = _periods(ORIGIN, PREFERRED)
    snapshot = _snapshot(
        (
            _assignment(1, 201, 1),
            _assignment(2, 202, 2),
            _assignment(3, 203, 3),
        ),
        inactive_teacher_ids=frozenset({203}),
    )

    result = generate_complete(
        snapshot,
        periods,
        search=search_complete_schedule,
        allow_partial=True,
        time_limit_seconds=10.0,
    )

    assert result.outcome == OUTCOME_PARTIAL
    assert result.candidate is not None
    assert result.report is not None and result.report.valid
    assert {lesson.assignment_id for lesson in result.candidate.lessons} == {1, 2}
    assert result.candidate.unplaced == (UnplacedModule(3, 3, 60),)
    assert unplaced_cause_map(snapshot, result.candidate, periods) == {
        (3, 3): DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER
    }
    assert any(
        diagnosis.code is DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER
        for diagnosis in result.diagnoses
    )

    payload = initial_proposal_payload(
        snapshot,
        result.candidate,
        quality=result.quality,
        report=result.report,
        evidence=result.evidence,
        diagnoses=result.diagnoses,
        periods=periods,
    )
    assert payload.metrics["result_code"] == OUTCOME_PARTIAL
    assert payload.metrics["unplaced"] == [
        {
            "assignment_id": 3,
            "class_ids": [10],
            "subject_id": 101,
            "teacher_id": 203,
            "module_id": 3,
            "minutes": 60,
            "cause_code": "MODULE_WITHOUT_ACTIVE_TEACHER",
        }
    ]


def test_f3_r22_inactive_teacher_keeps_past_and_protected_and_drops_editable_future() -> None:
    past_period = normalize_period(MONDAY, time(9), time(10), TZ)
    protected_period = normalize_period(THURSDAY, time(9), time(10), TZ)
    editable_period = normalize_period(FRIDAY, time(9), time(10), TZ)
    past = _lesson(11, 1, past_period, module_id=1, offset=0)
    fixed = _lesson(12, 1, protected_period, module_id=1, offset=60)
    editable = _lesson(13, 1, editable_period, module_id=1, offset=120)
    snapshot = _snapshot(
        (_assignment(1, 201, 1, 180),),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        inactive_teacher_ids=frozenset({201}),
        now_utc=WEDNESDAY_NOON,
        protected_dates=frozenset({THURSDAY}),
        protected_lessons=(past, fixed),
        baseline_lessons=(past, fixed, editable),
        active_version_id=1,
    )
    periods = _periods(ORIGIN, HARD)

    result = repair_schedule(
        snapshot,
        periods,
        CandidateSchedule(snapshot.baseline_lessons),
        search=search_adaptive_schedule,
        policy=POLICY,
        allow_partial=True,
        stop_at_first_complete=True,
        time_limit_seconds=5.0,
    )

    assert result.outcome == OUTCOME_PARTIAL
    assert result.candidate is not None
    assert result.report is not None and result.report.valid
    assert {lesson.lesson_id for lesson in result.candidate.lessons} == {11, 12}
    assert result.candidate.unplaced == (UnplacedModule(1, 1, 60),)
    assert unplaced_cause_map(snapshot, result.candidate, periods) == {
        (1, 1): DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER
    }
    assert any(
        diagnosis.code is DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER
        for diagnosis in result.diagnoses
    )


def test_validate_candidate_rejects_a_new_lesson_of_an_inactive_teacher() -> None:
    when = normalize_period(MONDAY, time(9), time(10), TZ)
    snapshot = _snapshot(
        (_assignment(1, 201, 1),),
        inactive_teacher_ids=frozenset({201}),
    )
    candidate = CandidateSchedule((_lesson(1, 1, when, module_id=1, offset=0),))

    report = validate_candidate(snapshot, candidate)

    assert not report.valid
    assert [violation.code for violation in report.violations if violation.lesson_id == 1] == [
        ValidationViolationCode.INACTIVE_TEACHER
    ]


def test_validate_candidate_accepts_protected_lessons_of_an_inactive_teacher() -> None:
    when = normalize_period(MONDAY, time(9), time(10), TZ)
    protected = _lesson(7, 1, when, module_id=1, offset=0)
    snapshot = _snapshot(
        (_assignment(1, 201, 1),),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        inactive_teacher_ids=frozenset({201}),
        now_utc=WEDNESDAY_NOON,
        protected_lessons=(protected,),
    )

    report = validate_candidate(snapshot, CandidateSchedule((protected,)))

    assert report.valid, report.violations


def test_the_validator_version_moves_with_the_inactive_teacher_rule() -> None:
    assert int(VALIDATOR_VERSION.removeprefix("v")) >= 14


def test_impossible_presence_ignores_inactive_teacher_with_rule() -> None:
    periods = _periods(ORIGIN, PREFERRED)
    rule = TeacherPresenceRule(
        teacher_id=201,
        lunch_required=False,
        minimum_minutes=600,
        max_gap_minutes=0,
    )
    snapshot = _snapshot(
        (_assignment(1, 201, 1),),
        inactive_teacher_ids=frozenset({201}),
        teacher_presence=(rule,),
    )

    assert impossible_presence_teacher_ids(snapshot, periods) == ()
    assert diagnose_teacher_presence_rules(snapshot) is None

    active = replace(snapshot, inactive_teacher_ids=frozenset())
    assert impossible_presence_teacher_ids(active, periods) == (201,)
    diagnosis = diagnose_teacher_presence_rules(active)
    assert diagnosis is not None
    assert diagnosis.affected_teacher_ids == (201,)


def test_snapshot_serialization_roundtrips_inactive_teacher_ids_and_omits_empty() -> None:
    snapshot = _snapshot(
        (_assignment(1, 201, 1),),
        inactive_teacher_ids=frozenset({201}),
    )
    payload = snapshot_to_dict(snapshot)

    assert payload["inactive_teacher_ids"] == [201]
    assert snapshot_from_dict(payload) == snapshot

    empty = _snapshot((_assignment(1, 201, 1),))
    empty_payload = snapshot_to_dict(empty)
    assert "inactive_teacher_ids" not in empty_payload
    assert snapshot_from_dict(empty_payload) == empty


def test_joint_inactive_teacher_cause_precedes_joint_no_common_time() -> None:
    periods = _periods(ORIGIN, PREFERRED)
    joint = replace(_assignment(1, 201, 1), class_ids=(10, 11))
    snapshot = _snapshot((joint,), inactive_teacher_ids=frozenset({201}))
    candidate = CandidateSchedule((), unplaced=(UnplacedModule(1, 1, 60),))

    assert unplaced_cause_map(snapshot, candidate, periods) == {
        (1, 1): DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER
    }
    assert [diagnosis.code for diagnosis in diagnose_partial(snapshot, candidate, periods)] == [
        DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER
    ]


def test_inactive_teacher_with_no_remaining_hours_is_complete() -> None:
    periods = _periods(ORIGIN, PREFERRED)
    when = normalize_period(MONDAY, time(9), time(10), TZ)
    protected = _lesson(7, 1, when, module_id=1, offset=30, credit=30)
    snapshot = _snapshot(
        (_assignment(1, 201, 1, 60),),
        inactive_teacher_ids=frozenset({201}),
        executed_minutes={1: {1: 30}},
        protected_lessons=(protected,),
    )

    assert not has_inactive_residual(snapshot)
    result = generate_complete(
        snapshot,
        periods,
        search=search_complete_schedule,
        allow_partial=True,
        time_limit_seconds=5.0,
    )

    assert result.outcome == OUTCOME_COMPLETE
    assert result.candidate is not None
    assert result.report is not None and result.report.valid
    assert result.candidate.unplaced == ()


def test_job_diagnostics_keeps_inactive_teacher_cause_alongside_class_time() -> None:
    class _EmptyResult:
        def all(self):
            return []

    class _EmptySession:
        async def execute(self, _statement):
            return _EmptyResult()

    diagnoses = [
        {
            "code": DiagnosisCode.INSUFFICIENT_CLASS_TIME.value,
            "minimum_missing_minutes": 60,
            "affected_class_ids": [10],
            "affected_subject_id": None,
        },
        {
            "code": DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER.value,
            "minimum_missing_minutes": None,
            "affected_class_ids": [10],
            "affected_subject_id": 101,
        },
    ]

    rows = asyncio.run(query_read_model._job_diagnostics(_EmptySession(), 1, diagnoses))

    assert rows == [
        {
            "code": "INSUFFICIENT_CLASS_TIME",
            "minimum_missing_minutes": 60,
            "class_id": 10,
            "class_name": None,
            "course_id": None,
            "subject_name": None,
        },
        {
            "code": "MODULE_WITHOUT_ACTIVE_TEACHER",
            "minimum_missing_minutes": None,
            "class_id": 10,
            "class_name": None,
            "course_id": None,
            "subject_name": None,
        },
    ]


def test_validate_candidate_rejects_new_lesson_recorded_with_inactive_teacher() -> None:
    when = normalize_period(MONDAY, time(9), time(10), TZ)
    snapshot = _snapshot(
        (_assignment(1, 201, 1),),
        inactive_teacher_ids=frozenset({202}),
    )
    candidate = CandidateSchedule((_lesson(1, 1, when, module_id=1, offset=0, teacher_id=202),))

    report = validate_candidate(snapshot, candidate)

    assert not report.valid
    violation = next(
        violation
        for violation in report.violations
        if violation.code is ValidationViolationCode.INACTIVE_TEACHER
    )
    assert violation.lesson_id == 1
    assert violation.resource_type == "teacher"
    assert violation.resource_id == 202


def test_allow_partial_false_with_inactive_residual_is_infeasible_not_partial() -> None:
    periods = _periods(ORIGIN, PREFERRED)
    snapshot = _snapshot(
        (_assignment(1, 201, 1), _assignment(2, 202, 2)),
        inactive_teacher_ids=frozenset({201}),
    )

    assert construct_schedule(snapshot, periods, allow_partial=False) is None
    outcome = search_complete_schedule(
        snapshot,
        periods,
        allow_partial=False,
        time_limit_seconds=5.0,
    )
    assert outcome.status == OUTCOME_INFEASIBLE

    result = generate_complete(
        snapshot,
        periods,
        search=search_complete_schedule,
        allow_partial=False,
        time_limit_seconds=5.0,
    )
    assert result.outcome == OUTCOME_INFEASIBLE
    assert result.candidate is None
    assert any(
        diagnosis.code is DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER
        for diagnosis in result.diagnoses
    )


def test_recovery_without_partial_returns_none_for_inactive_residual() -> None:
    snapshot = _snapshot(
        (_assignment(1, 201, 1),),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        inactive_teacher_ids=frozenset({201}),
        active_version_id=1,
    )

    assert (
        construct_recovery(
            snapshot,
            _periods(ORIGIN, PREFERRED),
            deadline=monotonic() + 5,
            allow_partial=False,
        )
        is None
    )


def test_all_inactive_demand_without_protected_lessons_is_infeasible_with_diagnosis() -> None:
    periods = _periods(ORIGIN, PREFERRED)
    snapshot = _snapshot(
        (_assignment(1, 201, 1),),
        inactive_teacher_ids=frozenset({201}),
    )

    result = generate_complete(
        snapshot,
        periods,
        search=search_complete_schedule,
        allow_partial=True,
        time_limit_seconds=5.0,
    )

    assert result.outcome == OUTCOME_INFEASIBLE
    assert result.candidate is None
    assert [diagnosis.code for diagnosis in result.diagnoses] == [
        DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER
    ]


def test_repair_all_inactive_demand_without_protected_lessons_is_infeasible_with_diagnosis() -> (
    None
):
    snapshot = _snapshot(
        (_assignment(1, 201, 1),),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        inactive_teacher_ids=frozenset({201}),
        active_version_id=1,
    )

    result = repair_schedule(
        snapshot,
        _periods(ORIGIN, PREFERRED),
        CandidateSchedule(()),
        search=search_adaptive_schedule,
        policy=POLICY,
        allow_partial=True,
        stop_at_first_complete=True,
        time_limit_seconds=5.0,
    )

    assert result.outcome == OUTCOME_INFEASIBLE
    assert any(
        diagnosis.code is DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER
        for diagnosis in result.diagnoses
    )
