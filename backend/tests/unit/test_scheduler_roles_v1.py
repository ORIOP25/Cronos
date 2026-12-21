"""Phase 3 S15: protected roles, weekly role capacity and meetings (W22, W26).

F3-R13, F3-R14, F3-R15 and F3-R31 are exercised through the pure role rules,
the validator, both constructors and the exact annual and placement models.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from time import monotonic

from app.scheduler.application.generation import generate_complete
from app.scheduler.domain.calendar import Period, normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import (
    ValidationViolationCode,
    validate_candidate,
)
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice, UnplacedModule
from app.scheduler.domain.results import OUTCOME_PARTIAL
from app.scheduler.domain.role_capacity import (
    ProtectedRoleSlot,
    TeacherMeeting,
    TeacherRole,
    iso_week_of,
    non_yielding_minutes,
)
from app.scheduler.domain.serialization import snapshot_from_dict, snapshot_to_dict
from app.scheduler.infrastructure.annual_model import (
    STATUS_FEASIBLE,
    STATUS_INFEASIBLE,
    plan_annual_quotas,
)
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import STATUS_COMPLETE as PLACEMENT_COMPLETE
from app.scheduler.infrastructure.placement_model import STATUS_INFEASIBLE as PLACEMENT_INFEASIBLE
from app.scheduler.infrastructure.placement_model import solve_placement
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.infrastructure.search import search_complete_schedule

TZ = "Europe/Lisbon"
ORIGIN = date(2026, 9, 21)  # Monday, ISO week 39 of 2026
FRIDAY = date(2026, 9, 25)
HARD = FRIDAY
TEACHER = 201
ROOM = 301
CLASS = 10
HOURS = (9, 10, 11, 12)
WEEK_DAYS = tuple(ORIGIN + timedelta(days=offset) for offset in range(5))
ROLE_TYPE = 1


def _period(day: date = ORIGIN, start: int = 9, end: int = 10) -> Period:
    return normalize_period(day, time(start), time(end), TZ)


def _periods() -> tuple[Period, ...]:
    return tuple(_period(day, hour, hour + 1) for day in WEEK_DAYS for hour in HOURS)


def _grid_slots() -> tuple[GridSlot, ...]:
    return tuple(
        GridSlot(weekday, time(hour), time(hour + 1)) for weekday in range(5) for hour in HOURS
    )


def _assignment(
    identity: int = 1,
    *,
    teacher_id: int = TEACHER,
    class_id: int = CLASS,
    room_id: int = ROOM,
    subject_id: int = 101,
    module_id: int = 1,
    minutes: int = 60,
) -> Assignment:
    return Assignment(
        assignment_id=identity,
        class_ids=(class_id,),
        subject_id=subject_id,
        teacher_id=teacher_id,
        eligible_room_ids=frozenset({room_id}),
        modules=(ModuleRequirement(module_id, 1, minutes),),
    )


def _snapshot(
    assignments: tuple[Assignment, ...],
    *,
    strategy: SchedulingStrategy = SchedulingStrategy.COMPLETE_GENERATION,
    preferred_end_date: date = FRIDAY,
    hard_end_date: date = HARD,
    role_weeks_per_year: int = 40,
    role_margin_percent: int = 50,
    teacher_roles: tuple[TeacherRole, ...] = (),
    protected_role_slots: tuple[ProtectedRoleSlot, ...] = (),
    teacher_meetings: tuple[TeacherMeeting, ...] = (),
    **changes,
) -> PlanningSnapshot:
    values = {
        "strategy": strategy,
        "origin": ORIGIN,
        "preferred_end_date": preferred_end_date,
        "hard_end_date": hard_end_date,
        "timezone_name": TZ,
        "grid_slots": _grid_slots(),
        "assignments": assignments,
        "executed_minutes": {},
        "blocked_dates": frozenset(),
        "unavailable": (),
        "role_weeks_per_year": role_weeks_per_year,
        "role_margin_percent": role_margin_percent,
        "teacher_roles": teacher_roles,
        "protected_role_slots": protected_role_slots,
        "teacher_meetings": teacher_meetings,
    }
    values.update(changes)
    return PlanningSnapshot(**values)


def _lesson(
    lesson_id: int,
    period: Period,
    *,
    assignment_id: int = 1,
    module_id: int = 1,
    offset: int = 0,
    credit: int = 60,
    room_id: int = ROOM,
) -> ScheduledLesson:
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=assignment_id,
        period=period,
        room_id=room_id,
        credit_minutes=credit,
        slices=(ModuleSlice(lesson_id, module_id, offset, credit),),
    )


def _role(annual_minutes: int = 80 * 60, *, protected: bool = False, teacher_id: int = TEACHER):
    return TeacherRole(
        teacher_id=teacher_id,
        role_type_id=ROLE_TYPE,
        annual_minutes=annual_minutes,
        protected=protected,
    )


def test_f3_r13_non_yielding_minutes_and_weekly_cap_are_60_and_1140() -> None:
    snapshot = _snapshot(
        (_assignment(minutes=1200),),
        teacher_roles=(_role(),),
    )
    iso_year, iso_week = iso_week_of(ORIGIN)

    assert (
        non_yielding_minutes(
            TEACHER,
            snapshot.teacher_roles,
            snapshot.teacher_meetings,
            iso_year,
            iso_week,
            weeks_per_year=40,
            margin_percent=50,
        )
        == 60
    )
    assert snapshot.weekly_teaching_cap(TEACHER, iso_year, iso_week) == 1140


def test_f3_r13_validator_rejects_more_than_19_hours_with_role_capacity() -> None:
    periods = _periods()
    assignment = _assignment(minutes=1200)
    snapshot = _snapshot((assignment,), teacher_roles=(_role(),))
    lessons = tuple(
        _lesson(index + 1, period, offset=index * 60) for index, period in enumerate(periods)
    )

    report = validate_candidate(snapshot, CandidateSchedule(lessons))

    assert not report.valid
    violations = [
        row for row in report.violations if row.code is ValidationViolationCode.ROLE_CAPACITY
    ]
    assert len(violations) == 1
    assert (violations[0].resource_type, violations[0].resource_id) == ("teacher", TEACHER)

    accepted = CandidateSchedule(
        lessons[:19],
        unplaced=(UnplacedModule(1, 1, 60),),
    )
    assert validate_candidate(snapshot, accepted).valid


def test_f3_r13_constructive_places_at_most_19_hours_and_leaves_one_unplaced() -> None:
    periods = _periods()
    snapshot = _snapshot((_assignment(minutes=1200),), teacher_roles=(_role(),))

    candidate = construct_schedule(snapshot, periods, allow_partial=True)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert len(candidate.lessons) == 19
    assert sum(row.period.duration_minutes for row in candidate.lessons) == 1140
    assert candidate.unplaced == (UnplacedModule(1, 1, 60),)


def test_f3_r13_constructive_without_roles_places_all_20_hours() -> None:
    periods = _periods()
    snapshot = _snapshot((_assignment(minutes=1200),))

    assert snapshot.weekly_teaching_cap(TEACHER, *iso_week_of(ORIGIN)) is None
    candidate = construct_schedule(snapshot, periods)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert len(candidate.lessons) == 20


def test_f3_r13_annual_model_rejects_a_week_over_the_role_cap() -> None:
    periods = _periods()
    with_role = _snapshot((_assignment(minutes=1200),), teacher_roles=(_role(),))
    without_role = _snapshot((_assignment(minutes=1200),))

    capped = plan_annual_quotas(with_role, periods, time_limit_seconds=5)
    free = plan_annual_quotas(without_role, periods, time_limit_seconds=5)

    assert capped.status == STATUS_INFEASIBLE
    assert free.status == STATUS_FEASIBLE


def test_f3_r13_placement_model_rejects_a_week_over_the_role_cap() -> None:
    periods = _periods()
    with_role = _snapshot((_assignment(minutes=1200),), teacher_roles=(_role(),))
    without_role = _snapshot((_assignment(minutes=1200),))

    capped = solve_placement(with_role, periods, time_limit_seconds=5)
    free = solve_placement(without_role, periods, time_limit_seconds=5)

    assert capped.status == PLACEMENT_INFEASIBLE
    assert free.status == "COMPLETE"
    assert free.candidate is not None
    assert len(free.candidate.lessons) == 20


def test_available_minutes_uses_only_planned_periods_up_to_preferred_end() -> None:
    preferred = ORIGIN + timedelta(days=1)
    snapshot = _snapshot(
        (_assignment(minutes=120),),
        grid_slots=(
            GridSlot(0, time(9), time(10)),
            GridSlot(1, time(9), time(10)),
            GridSlot(2, time(9), time(10)),
        ),
        preferred_end_date=preferred,
        hard_end_date=FRIDAY,
        teacher_roles=(_role(annual_minutes=4800),),
    )
    monday = _period(ORIGIN, 9, 10)
    tuesday = _period(ORIGIN + timedelta(days=1), 9, 10)

    assert snapshot.teacher_available_minutes(TEACHER, *iso_week_of(ORIGIN)) == 120
    assert snapshot.weekly_teaching_cap(TEACHER, *iso_week_of(ORIGIN)) == 60

    report = validate_candidate(
        snapshot,
        CandidateSchedule(
            (
                _lesson(1, monday, module_id=1, offset=0, credit=60),
                _lesson(2, tuesday, module_id=1, offset=60, credit=60),
            )
        ),
    )

    violations = [
        row for row in report.violations if row.code is ValidationViolationCode.ROLE_CAPACITY
    ]
    assert len(violations) == 1
    assert violations[0].resource_id == TEACHER


def test_f3_r14_protected_role_blocks_tuesday_morning_and_partial_result_keeps_it_empty() -> None:
    monday = _period(ORIGIN, 9, 10)
    tuesday_morning = _period(ORIGIN + timedelta(days=1), 9, 10)
    periods = (monday, tuesday_morning)
    slot = ProtectedRoleSlot(
        teacher_id=TEACHER,
        weekday=1,
        start_local=time(9),
        end_local=time(10),
        week=1,
    )
    snapshot = _snapshot(
        (_assignment(minutes=120),),
        teacher_roles=(_role(protected=True),),
        protected_role_slots=(slot,),
    )

    candidate = construct_schedule(snapshot, periods, allow_partial=True)
    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert [row.period.school_date for row in candidate.lessons] == [ORIGIN]
    assert candidate.unplaced == (UnplacedModule(1, 1, 60),)

    outcome = generate_complete(
        snapshot,
        periods,
        search=search_complete_schedule,
        allow_partial=True,
        stop_at_first_complete=True,
        time_limit_seconds=5.0,
    )
    assert outcome.outcome == OUTCOME_PARTIAL
    assert outcome.candidate is not None
    assert all(
        row.period.school_date != ORIGIN + timedelta(days=1) for row in outcome.candidate.lessons
    )

    rejected = CandidateSchedule(
        (
            _lesson(1, monday, offset=0),
            _lesson(2, tuesday_morning, offset=60),
        )
    )
    report = validate_candidate(snapshot, rejected)
    assert not report.valid
    assert ValidationViolationCode.RESOURCE_UNAVAILABLE in {row.code for row in report.violations}


def test_f3_r14_recovery_construction_keeps_the_protected_slot_empty() -> None:
    monday = _period(ORIGIN, 9, 10)
    tuesday_morning = _period(ORIGIN + timedelta(days=1), 9, 10)
    periods = (monday, tuesday_morning)
    slot = ProtectedRoleSlot(TEACHER, 1, time(9), time(10), week=1)
    snapshot = _snapshot(
        (_assignment(minutes=120),),
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        teacher_roles=(_role(protected=True),),
        protected_role_slots=(slot,),
        active_version_id=1,
    )

    candidate = construct_recovery(snapshot, periods, deadline=monotonic() + 5, allow_partial=True)

    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert [row.period.school_date for row in candidate.lessons] == [ORIGIN]
    assert candidate.unplaced == (UnplacedModule(1, 1, 60),)


def test_protected_role_slot_respects_the_teacher_alternation_week() -> None:
    tuesday = ORIGIN + timedelta(days=1)
    next_tuesday = tuesday + timedelta(days=7)
    slot = ProtectedRoleSlot(
        teacher_id=TEACHER,
        weekday=1,
        start_local=time(9),
        end_local=time(10),
        week=2,
        alternation_start=ORIGIN,
    )
    snapshot = _snapshot(
        (_assignment(minutes=60),),
        teacher_roles=(_role(protected=True),),
        protected_role_slots=(slot,),
    )

    assert not snapshot.teacher_forbidden(TEACHER, _period(tuesday, 9, 10))
    assert snapshot.teacher_forbidden(TEACHER, _period(next_tuesday, 9, 10))


def test_f3_r15_meeting_all_except_only_blocks_the_participating_teachers() -> None:
    when = _period(ORIGIN, 9, 10)
    meeting = TeacherMeeting(
        teacher_id=204,
        school_date=ORIGIN,
        start_local=time(9),
        end_local=time(10),
    )
    assignments = tuple(
        _assignment(
            identity=identity,
            teacher_id=teacher_id,
            class_id=class_id,
            room_id=room_id,
            module_id=module_id,
        )
        for identity, teacher_id, class_id, room_id, module_id in (
            (1, 201, 10, 301, 1),
            (2, 202, 11, 302, 2),
            (3, 203, 12, 303, 3),
            (4, 204, 13, 304, 4),
        )
    )
    snapshot = _snapshot(
        assignments,
        teacher_meetings=(meeting,),
        **{
            "grid_slots": (GridSlot(0, time(9), time(10)),),
            "preferred_end_date": ORIGIN,
            "hard_end_date": ORIGIN,
        },
    )

    assert not snapshot.teacher_forbidden(201, when)
    assert not snapshot.teacher_forbidden(202, when)
    assert not snapshot.teacher_forbidden(203, when)
    assert snapshot.teacher_forbidden(204, when)

    candidate = construct_schedule(snapshot, (when,), allow_partial=True)
    assert candidate is not None
    assert validate_candidate(snapshot, candidate).valid
    assert {row.assignment_id for row in candidate.lessons} == {1, 2, 3}
    assert candidate.unplaced == (UnplacedModule(4, 4, 60),)

    rejected = CandidateSchedule(
        (_lesson(1, when, assignment_id=4, module_id=4, room_id=304),),
        unplaced=(
            UnplacedModule(1, 1, 60),
            UnplacedModule(2, 2, 60),
            UnplacedModule(3, 3, 60),
        ),
    )
    report = validate_candidate(snapshot, rejected)
    assert not report.valid
    assert any(
        row.code is ValidationViolationCode.RESOURCE_UNAVAILABLE
        and row.resource_type == "teacher"
        and row.resource_id == 204
        for row in report.violations
    )


def test_f3_r31_a_meeting_counts_toward_the_role_without_double_counting() -> None:
    iso_year, iso_week = iso_week_of(ORIGIN)
    roles = (_role(),)
    meeting = TeacherMeeting(
        teacher_id=TEACHER,
        school_date=ORIGIN,
        start_local=time(9),
        end_local=time(10),
        role_type_id=ROLE_TYPE,
    )
    snap = _snapshot(
        (_assignment(minutes=60),),
        teacher_roles=roles,
        teacher_meetings=(meeting,),
    )

    assert (
        non_yielding_minutes(
            TEACHER, roles, (meeting,), iso_year, iso_week, weeks_per_year=40, margin_percent=50
        )
        == 0
    )
    # The meeting blocks Monday 09:00-10:00, so all 19 remaining hours are available.
    assert snap.teacher_available_minutes(TEACHER, iso_year, iso_week) == 1140
    assert snap.weekly_teaching_cap(TEACHER, iso_year, iso_week) == 1140

    next_week = ORIGIN + timedelta(days=7)
    other_meeting = TeacherMeeting(
        teacher_id=TEACHER,
        school_date=next_week,
        start_local=time(9),
        end_local=time(10),
        role_type_id=ROLE_TYPE,
    )
    assert (
        non_yielding_minutes(
            TEACHER,
            roles,
            (other_meeting,),
            iso_year,
            iso_week,
            weeks_per_year=40,
            margin_percent=50,
        )
        == 60
    )


def test_multi_building_available_minutes_preserves_the_building_with_a_mark() -> None:
    monday_b1 = normalize_period(ORIGIN, time(9), time(10), TZ, building_id=1)
    monday_b2 = normalize_period(ORIGIN, time(9), time(10), TZ, building_id=2)
    snapshot = _snapshot(
        (_assignment(minutes=60),),
        grid_slots=(
            GridSlot(0, time(9), time(10), 1),
            GridSlot(0, time(9), time(10), 2),
        ),
        preferred_end_date=ORIGIN,
        hard_end_date=ORIGIN,
        class_building_ids={10: 1},
        room_building={301: 1},
        building_grid={1: 1, 2: 2},
        unavailable=(Unavailability(UnavailableResource.TEACHER, TEACHER, monday_b2),),
    )

    assert snapshot.teacher_available_minutes(TEACHER, *iso_week_of(ORIGIN)) == 60

    swapped = _snapshot(
        (_assignment(minutes=60),),
        grid_slots=(
            GridSlot(0, time(9), time(10), 1),
            GridSlot(0, time(9), time(10), 2),
        ),
        preferred_end_date=ORIGIN,
        hard_end_date=ORIGIN,
        class_building_ids={10: 1},
        room_building={301: 1},
        building_grid={1: 1, 2: 2},
        unavailable=(Unavailability(UnavailableResource.TEACHER, TEACHER, monday_b1),),
    )
    assert swapped.teacher_available_minutes(TEACHER, *iso_week_of(ORIGIN)) == 60

    with_meeting = _snapshot(
        (_assignment(minutes=60),),
        grid_slots=(
            GridSlot(0, time(9), time(10), 1),
            GridSlot(0, time(9), time(10), 2),
        ),
        preferred_end_date=ORIGIN,
        hard_end_date=ORIGIN,
        teacher_meetings=(TeacherMeeting(TEACHER, ORIGIN, time(9), time(10)),),
    )
    assert with_meeting.teacher_available_minutes(TEACHER, *iso_week_of(ORIGIN)) == 0


def test_non_monday_origin_role_caps_are_strictly_per_iso_week_in_annual_model() -> None:
    tuesday = date(2026, 9, 22)
    monday = date(2026, 9, 28)
    periods = (
        normalize_period(tuesday, time(9), time(10), TZ),
        normalize_period(monday, time(9), time(10), TZ),
    )
    snapshot = _snapshot(
        (_assignment(minutes=60),),
        origin=tuesday,
        preferred_end_date=monday,
        hard_end_date=monday,
        grid_slots=(GridSlot(0, time(9), time(10)), GridSlot(1, time(9), time(10))),
        # 2400 / 40 = 60 weekly; 50% margin -> 30 reserve per ISO week.
        teacher_roles=(_role(annual_minutes=2400),),
    )
    assert snapshot.weekly_teaching_cap(TEACHER, *iso_week_of(tuesday)) == 30
    assert snapshot.weekly_teaching_cap(TEACHER, *iso_week_of(monday)) == 30

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=5)

    assert plan.status == STATUS_INFEASIBLE


def test_non_monday_origin_straddling_weeks_stay_capped_in_placement_model() -> None:
    tuesday = date(2026, 9, 22)
    next_tuesday = date(2026, 9, 29)
    periods = tuple(
        normalize_period(day, time(9), time(10), TZ)
        for day in (tuesday, date(2026, 9, 28), next_tuesday)
    )
    snapshot = _snapshot(
        (_assignment(minutes=60),),
        origin=tuesday,
        preferred_end_date=next_tuesday,
        hard_end_date=next_tuesday,
        grid_slots=(GridSlot(0, time(9), time(10)), GridSlot(1, time(9), time(10))),
        teacher_roles=(_role(annual_minutes=4800),),
    )

    outcome = solve_placement(snapshot, periods, time_limit_seconds=5)

    assert outcome.status == PLACEMENT_COMPLETE
    assert outcome.candidate is not None
    placed = outcome.candidate.lessons
    assert len(placed) == 1
    assert iso_week_of(placed[0].period.school_date) == iso_week_of(date(2026, 9, 28))


def test_past_protected_lessons_over_a_lowered_cap_do_not_raise_role_capacity_alone() -> None:
    monday = _period(ORIGIN, 9, 10)
    protected = _lesson(1, monday, module_id=1, offset=0, credit=60)
    now = datetime(2026, 9, 21, 8, 30, tzinfo=UTC)
    snapshot = _snapshot(
        (_assignment(minutes=60),),
        grid_slots=(GridSlot(0, time(9), time(10)),),
        preferred_end_date=ORIGIN,
        hard_end_date=ORIGIN,
        teacher_roles=(_role(annual_minutes=4800),),
        now_utc=now,
        protected_lessons=(protected,),
    )
    assert snapshot.weekly_teaching_cap(TEACHER, *iso_week_of(ORIGIN)) == 0

    report = validate_candidate(snapshot, CandidateSchedule((protected,)))

    assert ValidationViolationCode.ROLE_CAPACITY not in {row.code for row in report.violations}
    assert report.valid, report.violations


def test_an_editable_lesson_over_the_lowered_cap_still_raises_role_capacity() -> None:
    monday = _period(ORIGIN, 9, 10)
    tuesday = _period(ORIGIN + timedelta(days=1), 9, 10)
    protected = _lesson(1, monday, module_id=1, offset=0, credit=60)
    editable = _lesson(2, tuesday, module_id=1, offset=60, credit=60)
    now = datetime(2026, 9, 21, 8, 30, tzinfo=UTC)
    snapshot = _snapshot(
        (_assignment(minutes=120),),
        grid_slots=(GridSlot(0, time(9), time(10)), GridSlot(1, time(9), time(10))),
        preferred_end_date=FRIDAY,
        hard_end_date=HARD,
        teacher_roles=(_role(annual_minutes=4800),),
        now_utc=now,
        protected_lessons=(protected,),
    )
    assert snapshot.weekly_teaching_cap(TEACHER, *iso_week_of(ORIGIN)) == 60

    report = validate_candidate(snapshot, CandidateSchedule((protected, editable)))

    violations = [
        row for row in report.violations if row.code is ValidationViolationCode.ROLE_CAPACITY
    ]
    assert len(violations) == 1
    assert violations[0].resource_id == TEACHER


def test_placement_forces_editable_terms_to_zero_when_protected_exceeds_the_cap() -> None:
    wednesday = date(2026, 9, 23)
    next_monday = date(2026, 9, 28)
    next_wednesday = date(2026, 9, 30)
    grid_days = (0, 2)
    grid_slots = (
        GridSlot(0, time(9), time(10)),
        GridSlot(0, time(10), time(11)),
        GridSlot(0, time(11), time(12)),
        GridSlot(2, time(9), time(10)),
    )
    periods = (
        _period(ORIGIN, 9, 10),
        _period(ORIGIN, 10, 11),
        _period(ORIGIN, 11, 12),
        _period(wednesday, 9, 10),
        _period(next_monday, 9, 10),
        _period(next_monday, 10, 11),
        _period(next_monday, 11, 12),
        _period(next_wednesday, 9, 10),
    )
    assert grid_days == (0, 2)
    protected = (
        _lesson(10, periods[0], module_id=1, offset=0, credit=60),
        _lesson(11, periods[1], module_id=1, offset=60, credit=60),
    )
    blocked = Unavailability(
        UnavailableResource.TEACHER,
        TEACHER,
        normalize_period(wednesday, time(9), time(10), TZ),
    )
    snapshot = _snapshot(
        (_assignment(minutes=180),),
        grid_slots=grid_slots,
        preferred_end_date=next_wednesday,
        hard_end_date=next_wednesday,
        unavailable=(blocked,),
        teacher_roles=(_role(annual_minutes=7200),),
        protected_lessons=protected,
    )
    # Week 39: 3 Monday slots available (Wednesday blocked) -> reserve 90 -> cap 90,
    # below the 120 protected minutes. Week 40: 4 slots -> cap 150.
    assert snapshot.weekly_teaching_cap(TEACHER, *iso_week_of(ORIGIN)) == 90
    assert snapshot.weekly_teaching_cap(TEACHER, *iso_week_of(next_monday)) == 150

    outcome = solve_placement(snapshot, periods, time_limit_seconds=5)

    assert outcome.status == PLACEMENT_COMPLETE
    assert outcome.candidate is not None
    editable = [row for row in outcome.candidate.lessons if row.lesson_id not in {10, 11}]
    assert len(editable) == 1
    assert editable[0].period.school_date in {next_monday, next_wednesday}
    assert iso_week_of(editable[0].period.school_date) == iso_week_of(next_monday)
    assert validate_candidate(snapshot, outcome.candidate).valid


def test_annual_model_forces_editable_terms_to_zero_when_protected_exceeds_the_cap() -> None:
    wednesday = date(2026, 9, 23)
    next_monday = date(2026, 9, 28)
    next_wednesday = date(2026, 9, 30)
    grid_slots = (
        GridSlot(0, time(9), time(10)),
        GridSlot(0, time(10), time(11)),
        GridSlot(0, time(11), time(12)),
        GridSlot(2, time(9), time(10)),
    )
    periods = (
        _period(ORIGIN, 9, 10),
        _period(ORIGIN, 10, 11),
        _period(ORIGIN, 11, 12),
        _period(wednesday, 9, 10),
        _period(next_monday, 9, 10),
        _period(next_monday, 10, 11),
        _period(next_monday, 11, 12),
        _period(next_wednesday, 9, 10),
    )
    protected = (
        _lesson(10, periods[0], module_id=1, offset=0, credit=60),
        _lesson(11, periods[1], module_id=1, offset=60, credit=60),
    )
    blocked = Unavailability(
        UnavailableResource.TEACHER,
        TEACHER,
        normalize_period(wednesday, time(9), time(10), TZ),
    )
    snapshot = _snapshot(
        (_assignment(minutes=180),),
        grid_slots=grid_slots,
        preferred_end_date=next_wednesday,
        hard_end_date=next_wednesday,
        unavailable=(blocked,),
        teacher_roles=(_role(annual_minutes=7200),),
        protected_lessons=protected,
    )

    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=5)

    assert plan.status == STATUS_FEASIBLE
    assert plan.distribution is not None
    assert plan.distribution.counts
    assert all(week == 1 for _, week, _ in plan.distribution.counts)


def test_non_yielding_minutes_rounds_up_and_sums_each_role_type() -> None:
    roles = (
        TeacherRole(TEACHER, 1, 1001, False),
        TeacherRole(TEACHER, 2, 1001, False),
        TeacherRole(TEACHER, 3, 4800, True),
    )
    iso_year, iso_week = iso_week_of(ORIGIN)

    # 1001 / 40 = 25.025 weekly; 50% margin -> ceil(12.5125) = 13 per type.
    assert (
        non_yielding_minutes(
            TEACHER, roles, (), iso_year, iso_week, weeks_per_year=40, margin_percent=50
        )
        == 26
    )
    meeting = TeacherMeeting(TEACHER, ORIGIN, time(9, 0), time(9, 5), role_type_id=1)
    overlapping = TeacherMeeting(TEACHER, ORIGIN, time(9, 3), time(9, 10), role_type_id=1)
    assert (
        non_yielding_minutes(
            TEACHER,
            roles,
            (meeting, overlapping),
            iso_year,
            iso_week,
            weeks_per_year=40,
            margin_percent=50,
        )
        == (13 - 10) + 13
    )


def test_snapshot_serialization_roundtrips_roles_and_omits_legacy_defaults() -> None:
    slot = ProtectedRoleSlot(TEACHER, 1, time(9), time(10), week=2, alternation_start=ORIGIN)
    meeting = TeacherMeeting(TEACHER, ORIGIN, time(9), time(10), role_type_id=ROLE_TYPE)
    snapshot = _snapshot(
        (_assignment(minutes=60),),
        teacher_roles=(_role(),),
        protected_role_slots=(slot,),
        teacher_meetings=(meeting,),
    )

    payload = snapshot_to_dict(snapshot)
    assert snapshot_from_dict(payload) == snapshot

    legacy = _snapshot((_assignment(minutes=60),))
    legacy_payload = snapshot_to_dict(legacy)
    assert "teacher_roles" not in legacy_payload
    assert "protected_role_slots" not in legacy_payload
    assert "teacher_meetings" not in legacy_payload
    assert "role_weeks_per_year" not in legacy_payload
    assert "role_margin_percent" not in legacy_payload
    assert snapshot_from_dict(legacy_payload) == legacy
