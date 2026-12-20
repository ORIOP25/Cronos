"""F3-R21/F3-R22: inactive teacher assignments stay in the snapshot but are not scheduled."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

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
)
from app.scheduler.domain.candidate_validation import (
    VALIDATOR_VERSION,
    ValidationViolationCode,
    validate_candidate,
)
from app.scheduler.domain.diagnostics import DiagnosisCode, unplaced_cause_map
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice, UnplacedModule
from app.scheduler.domain.recovery import RecoveryPolicy
from app.scheduler.domain.results import OUTCOME_PARTIAL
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
    return PlanningSnapshot(
        strategy=strategy,
        origin=ORIGIN,
        preferred_end_date=PREFERRED,
        hard_end_date=HARD,
        timezone_name=TZ,
        grid_slots=_grid_slots(),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=(),
        inactive_teacher_ids=frozenset(inactive_teacher_ids),
        **changes,
    )


def _lesson(
    lesson_id: int,
    assignment_id: int,
    when: Period,
    *,
    module_id: int,
    offset: int,
    credit: int | None = None,
) -> ScheduledLesson:
    minutes = when.duration_minutes if credit is None else credit
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=assignment_id,
        period=when,
        room_id=301,
        credit_minutes=minutes,
        slices=(ModuleSlice(lesson_id, module_id, offset, minutes),),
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
    assert VALIDATOR_VERSION == "v10"
