"""F3-R01..R06, F3-R27 and F3-I08: buildings, date-based rooms and travel rules."""

from __future__ import annotations

from datetime import date, time, timedelta
from types import SimpleNamespace

import pytest

from app.scheduler.application.generation import recovery_assessment
from app.scheduler.domain.availability_priority import TEACHER, AvailabilityLedger
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    ClassBuildingDayRule,
    GridSlot,
    LunchRule,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import (
    ValidationViolationCode,
    validate_candidate,
)
from app.scheduler.domain.capacity import canonical_periods, eligible_periods, rooms_for
from app.scheduler.domain.projection import ModuleRequirement, ModuleSlice
from app.scheduler.domain.results import OUTCOME_INFEASIBLE
from app.scheduler.domain.role_capacity import TeacherRole
from app.scheduler.domain.school_rules import RuleKind, RuleTarget, SchoolRule, TargetKind
from app.scheduler.domain.serialization import (
    payload_digest,
    period_from_dict,
    period_to_dict,
    snapshot_from_dict,
    snapshot_to_dict,
)
from app.scheduler.domain.substitution import (
    LessonFact,
    SubstituteWeekFacts,
    TeacherFact,
    WeekGridBlock,
    role_meeting_exclusions,
)
from app.scheduler.domain.teacher_presence import PresenceLesson, teacher_day_complies
from app.scheduler.infrastructure.rule_translation import LessonScope, RuleScope, translate_rules

TZ = "Europe/Lisbon"
ORIGIN = date(2026, 9, 21)  # Monday
PREFERRED = date(2026, 10, 2)  # Friday
HARD = date(2026, 10, 9)
MONDAY = ORIGIN
WEDNESDAY = date(2026, 9, 23)
CUTOFF_WEDNESDAY = date(2026, 9, 30)


def _period(day: date, start: time, end: time, *, building_id: int | None = None):
    return normalize_period(day, start, end, TZ, building_id=building_id)


def _assignment(
    assignment_id: int = 1,
    *,
    class_ids: tuple[int, ...] = (10,),
    teacher_id: int = 201,
    room_ids: frozenset[int] = frozenset({301}),
    subject_id: int = 101,
    module_id: int = 1,
    minutes: int = 60,
) -> Assignment:
    return Assignment(
        assignment_id=assignment_id,
        class_ids=class_ids,
        subject_id=subject_id,
        teacher_id=teacher_id,
        eligible_room_ids=room_ids,
        modules=(ModuleRequirement(module_id, 1, minutes),),
    )


def _lesson(
    lesson_id: int,
    assignment_id: int,
    when,
    *,
    room_id: int = 301,
    module_id: int = 1,
) -> ScheduledLesson:
    minutes = when.duration_minutes
    return ScheduledLesson(
        lesson_id=lesson_id,
        assignment_id=assignment_id,
        period=when,
        room_id=room_id,
        credit_minutes=minutes,
        slices=(ModuleSlice(lesson_id, module_id, 0, minutes),),
    )


def _grid_slots(*periods) -> tuple[GridSlot, ...]:
    seen: list[tuple] = []
    slots: list[GridSlot] = []
    for period in periods:
        key = (
            period.school_date.weekday(),
            period.start_local,
            period.end_local,
            period.building_id,
        )
        if key in seen:
            continue
        seen.append(key)
        slots.append(
            GridSlot(
                period.school_date.weekday(),
                period.start_local,
                period.end_local,
                period.building_id,
            )
        )
    return tuple(slots)


def _snapshot(assignments, *, slots=(), **changes) -> PlanningSnapshot:
    values = {
        "strategy": SchedulingStrategy.COMPLETE_GENERATION,
        "origin": ORIGIN,
        "preferred_end_date": PREFERRED,
        "hard_end_date": HARD,
        "timezone_name": TZ,
        "grid_slots": tuple(slots) or (GridSlot(0, time(9), time(10)),),
        "assignments": tuple(assignments),
        "executed_minutes": {},
        "blocked_dates": frozenset(),
        "unavailable": (),
    }
    values.update(changes)
    return PlanningSnapshot(**values)


def _codes(report) -> set[ValidationViolationCode]:
    return {violation.code for violation in report.violations}


def _two_building_setup(first_period, second_period, **changes):
    """Two classes, one teacher, one assignment each in a different building."""
    assignments = (
        _assignment(1, class_ids=(10,), room_ids=frozenset({301}), module_id=1),
        _assignment(
            2,
            class_ids=(11,),
            room_ids=frozenset({302}),
            subject_id=102,
            module_id=2,
        ),
    )
    snapshot = _snapshot(
        assignments,
        slots=_grid_slots(first_period, second_period),
        class_building_ids={10: 1, 11: 2},
        room_building={301: 1, 302: 2},
        building_grid={1: 1, 2: 2},
        **changes,
    )
    lessons = (
        _lesson(1, 1, first_period, room_id=301, module_id=1),
        _lesson(2, 2, second_period, room_id=302, module_id=2),
    )
    return snapshot, CandidateSchedule(lessons)


def test_f3_r01_overlapping_lessons_in_different_buildings_are_a_resource_conflict() -> None:
    first = _period(MONDAY, time(9), time(10), building_id=1)
    second = _period(MONDAY, time(8, 30), time(9, 30), building_id=2)
    snapshot, candidate = _two_building_setup(first, second)

    report = validate_candidate(snapshot, candidate)

    assert not report.valid
    teacher_conflicts = [
        violation
        for violation in report.violations
        if violation.code is ValidationViolationCode.RESOURCE_CONFLICT
        and violation.resource_type == "teacher"
        and violation.resource_id == 201
    ]
    assert teacher_conflicts
    assert ValidationViolationCode.TRAVEL_VIOLATION not in _codes(report)


def test_f3_r02_short_travel_between_buildings_is_rejected() -> None:
    morning = _period(MONDAY, time(11, 25), time(12, 25), building_id=1)
    too_soon = _period(MONDAY, time(12, 30), time(13, 30), building_id=2)
    snapshot, candidate = _two_building_setup(morning, too_soon)

    report = validate_candidate(snapshot, candidate)

    assert not report.valid
    travel = [
        violation
        for violation in report.violations
        if violation.code is ValidationViolationCode.TRAVEL_VIOLATION
    ]
    assert travel
    assert all(
        violation.resource_type == "teacher" and violation.resource_id == 201
        for violation in travel
    )

    on_time = _period(MONDAY, time(12, 55), time(13, 55), building_id=2)
    snapshot_ok, candidate_ok = _two_building_setup(morning, on_time)

    report_ok = validate_candidate(snapshot_ok, candidate_ok)

    assert report_ok.valid, report_ok.violations


def test_f3_r03_travel_time_does_not_count_as_lunch_break() -> None:
    rule = LunchRule(
        window_start=time(12, 0),
        window_end=time(14, 30),
        minimum_minutes=60,
    )
    morning = _period(MONDAY, time(11, 25), time(12, 25), building_id=1)
    too_early = _period(MONDAY, time(13, 45), time(14, 45), building_id=2)
    snapshot, candidate = _two_building_setup(morning, too_early, lunch_rule=rule)

    report = validate_candidate(snapshot, candidate)

    assert not report.valid
    assert any(
        violation.code is ValidationViolationCode.LUNCH_BREAK_VIOLATION
        and violation.resource_type == "teacher"
        and violation.resource_id == 201
        for violation in report.violations
    )
    assert ValidationViolationCode.TRAVEL_VIOLATION not in _codes(report)

    on_time = _period(MONDAY, time(13, 55), time(14, 55), building_id=2)
    snapshot_ok, candidate_ok = _two_building_setup(morning, on_time, lunch_rule=rule)

    report_ok = validate_candidate(snapshot_ok, candidate_ok)

    assert report_ok.valid, report_ok.violations


def test_f3_r04_returning_to_the_first_building_is_rejected() -> None:
    periods = (
        _period(MONDAY, time(9), time(10), building_id=1),
        _period(MONDAY, time(11), time(12), building_id=2),
        _period(MONDAY, time(14), time(15), building_id=1),
    )
    assignments = (
        _assignment(1, class_ids=(10,), room_ids=frozenset({301}), module_id=1),
        _assignment(2, class_ids=(11,), room_ids=frozenset({302}), subject_id=102, module_id=2),
        _assignment(3, class_ids=(12,), room_ids=frozenset({303}), subject_id=103, module_id=3),
    )
    snapshot = _snapshot(
        assignments,
        slots=_grid_slots(*periods),
        class_building_ids={10: 1, 11: 2, 12: 1},
        room_building={301: 1, 302: 2, 303: 1},
        building_grid={1: 1, 2: 2},
    )
    lessons = (
        _lesson(1, 1, periods[0], room_id=301, module_id=1),
        _lesson(2, 2, periods[1], room_id=302, module_id=2),
        _lesson(3, 3, periods[2], room_id=303, module_id=3),
    )

    report = validate_candidate(snapshot, CandidateSchedule(lessons))

    assert not report.valid
    assert any(
        violation.code is ValidationViolationCode.TRAVEL_VIOLATION and violation.resource_id == 201
        for violation in report.violations
    )


def test_f3_r04_three_buildings_in_one_day_are_rejected() -> None:
    periods = (
        _period(MONDAY, time(9), time(10), building_id=1),
        _period(MONDAY, time(11), time(12), building_id=2),
        _period(MONDAY, time(14), time(15), building_id=3),
    )
    assignments = (
        _assignment(1, class_ids=(10,), room_ids=frozenset({301}), module_id=1),
        _assignment(2, class_ids=(11,), room_ids=frozenset({302}), subject_id=102, module_id=2),
        _assignment(3, class_ids=(12,), room_ids=frozenset({303}), subject_id=103, module_id=3),
    )
    snapshot = _snapshot(
        assignments,
        slots=_grid_slots(*periods),
        class_building_ids={10: 1, 11: 2, 12: 3},
        room_building={301: 1, 302: 2, 303: 3},
        building_grid={1: 1, 2: 2, 3: 3},
    )
    lessons = (
        _lesson(1, 1, periods[0], room_id=301, module_id=1),
        _lesson(2, 2, periods[1], room_id=302, module_id=2),
        _lesson(3, 3, periods[2], room_id=303, module_id=3),
    )

    report = validate_candidate(snapshot, CandidateSchedule(lessons))

    assert not report.valid
    assert any(
        violation.code is ValidationViolationCode.TRAVEL_VIOLATION and violation.resource_id == 201
        for violation in report.violations
    )


def test_f3_r05_class_moves_building_on_cutoff_weekdays() -> None:
    assignment = _assignment(1, class_ids=(10,), room_ids=frozenset({301, 302}))
    pre_polo = _period(WEDNESDAY, time(9), time(10), building_id=1)
    pre_sede = _period(WEDNESDAY, time(8, 30), time(9, 30), building_id=2)
    post_polo = _period(CUTOFF_WEDNESDAY, time(9), time(10), building_id=1)
    post_sede = _period(CUTOFF_WEDNESDAY, time(8, 30), time(9, 30), building_id=2)
    snapshot = _snapshot(
        (assignment,),
        slots=_grid_slots(pre_polo, pre_sede, post_polo, post_sede),
        class_building_ids={10: 1},
        class_building_days=(ClassBuildingDayRule(10, 2, 2, valid_from=CUTOFF_WEDNESDAY),),
        room_building={301: 1, 302: 2},
        building_grid={1: 1, 2: 2},
    )

    assert snapshot.class_building_on(10, WEDNESDAY) == 1
    assert snapshot.class_building_on(10, CUTOFF_WEDNESDAY) == 2
    assert snapshot.class_building_on(10, date(2026, 9, 22)) == 1
    assert snapshot.grid_building_for_class_on(10, WEDNESDAY) == 1
    assert snapshot.grid_building_for_class_on(10, CUTOFF_WEDNESDAY) == 2
    assert rooms_for(snapshot, assignment, pre_polo) == frozenset({301})
    assert rooms_for(snapshot, assignment, post_sede) == frozenset({302})

    eligible = eligible_periods(snapshot, assignment, (pre_polo, pre_sede, post_polo, post_sede))

    assert [
        (period.school_date, period.start_local, period.building_id) for period in eligible
    ] == [
        (WEDNESDAY, time(9), 1),
        (CUTOFF_WEDNESDAY, time(8, 30), 2),
    ]

    before = CandidateSchedule((_lesson(1, 1, pre_polo, room_id=301),))
    assert validate_candidate(snapshot, before).valid

    polo_room_after = CandidateSchedule((_lesson(2, 1, post_sede, room_id=301),))
    after_report = validate_candidate(snapshot, polo_room_after)
    assert not after_report.valid
    assert ValidationViolationCode.INELIGIBLE_ROOM in _codes(after_report)

    polo_hour_after = CandidateSchedule((_lesson(3, 1, post_polo, room_id=302),))
    hour_report = validate_candidate(snapshot, polo_hour_after)
    assert not hour_report.valid
    assert ValidationViolationCode.NOT_IN_GRID in _codes(hour_report)


def test_f3_r06_joint_lesson_is_not_eligible_when_classes_split_buildings() -> None:
    assignment = _assignment(1, class_ids=(10, 11), room_ids=frozenset({301}))
    pre_polo = _period(WEDNESDAY, time(9), time(10), building_id=1)
    pre_sede = _period(WEDNESDAY, time(8, 30), time(9, 30), building_id=2)
    post_polo = _period(CUTOFF_WEDNESDAY, time(9), time(10), building_id=1)
    post_sede = _period(CUTOFF_WEDNESDAY, time(8, 30), time(9, 30), building_id=2)
    snapshot = _snapshot(
        (assignment,),
        slots=_grid_slots(pre_polo, pre_sede, post_polo, post_sede),
        class_building_ids={10: 1, 11: 1},
        class_building_days=(ClassBuildingDayRule(11, 2, 2, valid_from=CUTOFF_WEDNESDAY),),
        room_building={301: 1, 302: 2},
        building_grid={1: 1, 2: 2},
    )

    eligible = eligible_periods(snapshot, assignment, (pre_polo, pre_sede, post_polo, post_sede))

    assert [(period.school_date, period.building_id) for period in eligible] == [(WEDNESDAY, 1)]
    assert eligible_periods(snapshot, assignment, (post_polo, post_sede)) == ()

    candidate = CandidateSchedule((_lesson(1, 1, post_polo, room_id=301),))

    report = validate_candidate(snapshot, candidate)

    assert not report.valid
    assert ValidationViolationCode.INELIGIBLE_ROOM in _codes(report)


def test_f3_r27_exterior_venue_uses_home_grid_and_exterior_rooms() -> None:
    assignment = _assignment(1, class_ids=(10,), room_ids=frozenset({301, 303}))
    monday = _period(MONDAY, time(9), time(10), building_id=1)
    wednesday_home_grid = _period(WEDNESDAY, time(9), time(10), building_id=1)
    wednesday_exterior_period = _period(WEDNESDAY, time(8), time(9), building_id=3)
    snapshot = _snapshot(
        (assignment,),
        slots=_grid_slots(monday, wednesday_home_grid, wednesday_exterior_period),
        class_building_ids={10: 1},
        class_building_days=(ClassBuildingDayRule(10, 2, 3),),
        room_building={301: 1, 303: 3},
        building_grid={1: 1},
    )

    assert snapshot.class_building_on(10, WEDNESDAY) == 3
    assert snapshot.grid_building_for_class_on(10, WEDNESDAY) == 1
    assert rooms_for(snapshot, assignment, wednesday_home_grid) == frozenset({303})
    assert rooms_for(snapshot, assignment, monday) == frozenset({301})

    eligible = eligible_periods(
        snapshot, assignment, (monday, wednesday_home_grid, wednesday_exterior_period)
    )

    assert [
        (period.school_date, period.start_local, period.building_id) for period in eligible
    ] == [
        (MONDAY, time(9), 1),
        (WEDNESDAY, time(9), 1),
    ]

    exterior_lesson = CandidateSchedule((_lesson(1, 1, wednesday_home_grid, room_id=303),))
    assert validate_candidate(snapshot, exterior_lesson).valid

    home_room_on_wednesday = CandidateSchedule((_lesson(2, 1, wednesday_home_grid, room_id=301),))
    report = validate_candidate(snapshot, home_room_on_wednesday)
    assert not report.valid
    assert ValidationViolationCode.INELIGIBLE_ROOM in _codes(report)


def test_f3_r27_travel_between_home_and_exterior_venue_is_counted() -> None:
    first = _period(WEDNESDAY, time(9), time(10), building_id=1)
    too_close = _period(WEDNESDAY, time(10, 15), time(11, 15), building_id=1)
    on_time = _period(WEDNESDAY, time(10, 30), time(11, 30), building_id=1)
    assignments = (
        _assignment(1, class_ids=(10,), room_ids=frozenset({303}), module_id=1),
        _assignment(
            2,
            class_ids=(11,),
            room_ids=frozenset({301}),
            subject_id=102,
            module_id=2,
        ),
    )
    building_fields = {
        "class_building_ids": {10: 1, 11: 1},
        "class_building_days": (ClassBuildingDayRule(10, 2, 3),),
        "room_building": {301: 1, 303: 3},
        "building_grid": {1: 1},
    }
    snapshot = _snapshot(
        assignments,
        slots=_grid_slots(first, too_close, on_time),
        **building_fields,
    )
    candidate = CandidateSchedule(
        (
            _lesson(1, 1, first, room_id=303, module_id=1),
            _lesson(2, 2, too_close, room_id=301, module_id=2),
        )
    )

    report = validate_candidate(snapshot, candidate)

    assert not report.valid
    assert any(
        violation.code is ValidationViolationCode.TRAVEL_VIOLATION and violation.resource_id == 201
        for violation in report.violations
    )

    snapshot_ok = _snapshot(
        assignments,
        slots=_grid_slots(first, on_time),
        **building_fields,
    )
    candidate_ok = CandidateSchedule(
        (
            _lesson(1, 1, first, room_id=303, module_id=1),
            _lesson(2, 2, on_time, room_id=301, module_id=2),
        )
    )

    report_ok = validate_candidate(snapshot_ok, candidate_ok)

    assert report_ok.valid, report_ok.violations


def test_f3_i08_legacy_snapshot_without_buildings_keeps_behavior_and_digest() -> None:
    when = _period(MONDAY, time(9), time(10))
    assignment = _assignment(1, class_ids=(10,), room_ids=frozenset({301}))
    legacy = _snapshot((assignment,), slots=(GridSlot(0, time(9), time(10)),))
    explicit = _snapshot(
        (assignment,),
        slots=(GridSlot(0, time(9), time(10), None),),
        class_building_ids={},
        class_building_days=(),
        room_building={},
        building_grid={},
        travel_minutes=30,
    )

    assert dict(legacy.class_building_ids) == {}
    assert legacy.class_building_days == ()
    assert dict(legacy.room_building) == {}
    assert dict(legacy.building_grid) == {}
    assert legacy.travel_minutes == 30
    assert legacy.class_building_on(10, MONDAY) is None
    assert legacy.grid_building_for_class_on(10, MONDAY) is None
    assert rooms_for(legacy, assignment, when) == assignment.eligible_room_ids
    assert eligible_periods(legacy, assignment, (when,)) == (when,)

    lesson = _lesson(1, 1, when, room_id=301)
    report = validate_candidate(legacy, CandidateSchedule((lesson,)))
    assert report.valid, report.violations

    payload = snapshot_to_dict(legacy)
    for key in (
        "class_building_ids",
        "class_building_days",
        "room_building",
        "building_grid",
        "travel_minutes",
    ):
        assert key not in payload
    assert period_to_dict(when) == ["2026-09-21", "09:00", "10:00", TZ]
    assert len(payload["grid_slots"][0]) == 3
    assert snapshot_to_dict(explicit) == payload
    assert payload_digest(snapshot_to_dict(explicit)) == payload_digest(payload)
    assert snapshot_from_dict(payload) == legacy
    assert period_from_dict(period_to_dict(when)) == when


def test_building_day_uses_its_own_grid_when_building_grid_is_unspecified() -> None:
    assignment = _assignment(1, class_ids=(10,), room_ids=frozenset({301, 302}))
    when = _period(WEDNESDAY, time(9), time(10), building_id=2)
    snapshot = _snapshot(
        (assignment,),
        slots=_grid_slots(when),
        class_building_ids={10: 1},
        class_building_days=(ClassBuildingDayRule(10, 2, 2),),
        room_building={301: 1, 302: 2},
    )

    assert snapshot.class_building_on(10, WEDNESDAY) == 2
    assert snapshot.grid_building_for_class_on(10, WEDNESDAY) == 2
    assert eligible_periods(snapshot, assignment, (when,)) == (when,)


def test_building_fields_round_trip_through_serialization() -> None:
    assignment = _assignment(1, class_ids=(10,), room_ids=frozenset({301, 302}))
    when = _period(WEDNESDAY, time(8, 30), time(9, 30), building_id=2)
    snapshot = _snapshot(
        (assignment,),
        slots=(GridSlot(2, time(8, 30), time(9, 30), 2),),
        class_building_ids={10: 1},
        class_building_days=(
            ClassBuildingDayRule(
                10, 2, 2, valid_from=CUTOFF_WEDNESDAY, valid_until=date(2026, 12, 31)
            ),
        ),
        room_building={301: 1, 302: 2},
        building_grid={1: 1, 2: 2},
        travel_minutes=25,
    )

    payload = snapshot_to_dict(snapshot)
    restored = snapshot_from_dict(payload)

    assert restored == snapshot
    assert payload["travel_minutes"] == 25
    assert payload["class_building_days"] == [[10, 2, 2, "2026-09-30", "2026-12-31"]]
    assert payload["grid_slots"] == [[2, "08:30", "09:30", 2]]
    assert period_from_dict(period_to_dict(when)) == when


def test_travel_helpers_expose_switches_and_occupied_intervals() -> None:
    from app.scheduler.domain import travel

    first = _period(MONDAY, time(9), time(10), building_id=1)
    second = _period(MONDAY, time(10, 40), time(11, 40), building_id=2)
    assignments = (
        _assignment(1, class_ids=(10,), room_ids=frozenset({301}), module_id=1),
        _assignment(
            2,
            class_ids=(11,),
            room_ids=frozenset({302}),
            subject_id=102,
            module_id=2,
        ),
    )
    snapshot = _snapshot(
        assignments,
        slots=_grid_slots(first, second),
        class_building_ids={10: 1, 11: 2},
        room_building={301: 1, 302: 2},
        building_grid={1: 1, 2: 2},
    )
    lessons = (
        _lesson(1, 1, first, room_id=301, module_id=1),
        _lesson(2, 2, second, room_id=302, module_id=2),
    )

    switches = travel.building_switches(snapshot, lessons)

    assert len(switches) == 1
    assert switches[0].gap_minutes == 40
    assert travel.lesson_building(snapshot, lessons[0]) == 1
    assert travel.lesson_building(snapshot, lessons[1]) == 2
    assert travel.travel_occupied_intervals(snapshot, lessons) == ((600, 630),)
    assert travel.day_travel_violation(snapshot, lessons) is None


def test_lunch_then_travel_is_accepted_alongside_travel_then_lunch() -> None:
    from app.scheduler.domain import travel

    rule = LunchRule(
        window_start=time(12, 0),
        window_end=time(13, 30),
        minimum_minutes=60,
    )
    morning = _period(MONDAY, time(11, 15), time(12, 15), building_id=1)
    afternoon = _period(MONDAY, time(13, 45), time(14, 45), building_id=2)
    snapshot, candidate = _two_building_setup(morning, afternoon, lunch_rule=rule)
    lessons = candidate.lessons

    report = validate_candidate(snapshot, candidate)

    assert report.valid, report.violations
    assert travel.travel_occupied_options(snapshot, lessons) == (
        ((735, 765),),
        ((795, 825),),
    )
    presence_lessons = (
        PresenceLesson(start_minute=675, end_minute=735, protected=False),
        PresenceLesson(start_minute=825, end_minute=885, protected=False),
    )
    presence_rule = TeacherPresenceRule(teacher_id=201, minimum_minutes=30, max_gap_minutes=30)
    assert teacher_day_complies(
        presence_lessons,
        presence_rule,
        lunch_rule=rule,
        extra_occupied_options=travel.travel_occupied_options(snapshot, lessons),
    )


def test_own_lunch_with_travel_requires_a_free_lunch_placement() -> None:
    rule = LunchRule(
        window_start=time(12, 0),
        window_end=time(14, 30),
        minimum_minutes=60,
    )
    own_block = Unavailability(
        UnavailableResource.TEACHER,
        201,
        normalize_period(MONDAY, time(12, 30), time(13, 30), TZ),
    )
    own_fields = {
        "lunch_rule": rule,
        "teacher_lunch_days": frozenset({(201, MONDAY)}),
        "teacher_lunch_blocks": (own_block,),
    }
    morning = _period(MONDAY, time(11, 25), time(12, 25), building_id=1)
    too_early = _period(MONDAY, time(13, 30), time(14, 30), building_id=2)
    snapshot, candidate = _two_building_setup(morning, too_early, **own_fields)

    report = validate_candidate(snapshot, candidate)

    assert not report.valid
    assert any(
        violation.code is ValidationViolationCode.LUNCH_BREAK_VIOLATION
        and violation.resource_type == "teacher"
        and violation.resource_id == 201
        for violation in report.violations
    )

    lunch_first = _period(MONDAY, time(14, 0), time(15, 0), building_id=2)
    snapshot_ok, candidate_ok = _two_building_setup(morning, lunch_first, **own_fields)

    report_ok = validate_candidate(snapshot_ok, candidate_ok)

    assert report_ok.valid, report_ok.violations


def test_grid_slot_matches_requires_the_same_building_when_both_name_one() -> None:
    period_b2 = _period(MONDAY, time(9), time(10), building_id=2)
    period_b1 = _period(MONDAY, time(9), time(10), building_id=1)
    slot_b1 = GridSlot(0, time(9), time(10), 1)

    assert not slot_b1.matches(period_b2)
    assert slot_b1.matches(period_b1)
    assert GridSlot(0, time(9), time(10)).matches(period_b2)


def test_period_outside_the_building_grid_is_rejected() -> None:
    assignment = _assignment(1, class_ids=(10,), room_ids=frozenset({301}))
    snapshot = _snapshot(
        (assignment,),
        slots=(GridSlot(0, time(9), time(10), 1),),
        class_building_ids={10: 1},
        room_building={301: 1},
        building_grid={1: 1},
    )
    wrong_building = _period(MONDAY, time(9), time(10), building_id=2)
    wrong_report = validate_candidate(
        snapshot, CandidateSchedule((_lesson(1, 1, wrong_building, room_id=301),))
    )
    assert not wrong_report.valid
    assert ValidationViolationCode.NOT_IN_GRID in _codes(wrong_report)

    untagged = _period(MONDAY, time(9), time(10))
    untagged_report = validate_candidate(
        snapshot, CandidateSchedule((_lesson(2, 1, untagged, room_id=301),))
    )
    assert not untagged_report.valid
    assert ValidationViolationCode.NOT_IN_GRID in _codes(untagged_report)


def test_zero_travel_minutes_allows_back_to_back_but_still_one_switch_per_day() -> None:
    first = _period(MONDAY, time(9), time(10), building_id=1)
    second = _period(MONDAY, time(10), time(11), building_id=2)
    snapshot, candidate = _two_building_setup(first, second, travel_minutes=0)

    report = validate_candidate(snapshot, candidate)

    assert report.valid, report.violations

    periods = (
        _period(MONDAY, time(9), time(10), building_id=1),
        _period(MONDAY, time(10), time(11), building_id=2),
        _period(MONDAY, time(11), time(12), building_id=1),
    )
    assignments = (
        _assignment(1, class_ids=(10,), room_ids=frozenset({301}), module_id=1),
        _assignment(2, class_ids=(11,), room_ids=frozenset({302}), subject_id=102, module_id=2),
        _assignment(3, class_ids=(12,), room_ids=frozenset({303}), subject_id=103, module_id=3),
    )
    round_trip = _snapshot(
        assignments,
        slots=_grid_slots(*periods),
        class_building_ids={10: 1, 11: 2, 12: 1},
        room_building={301: 1, 302: 2, 303: 1},
        building_grid={1: 1, 2: 2},
        travel_minutes=0,
    )
    lessons = (
        _lesson(1, 1, periods[0], room_id=301, module_id=1),
        _lesson(2, 2, periods[1], room_id=302, module_id=2),
        _lesson(3, 3, periods[2], room_id=303, module_id=3),
    )

    round_trip_report = validate_candidate(round_trip, CandidateSchedule(lessons))

    assert not round_trip_report.valid
    assert any(
        violation.code is ValidationViolationCode.TRAVEL_VIOLATION and violation.resource_id == 201
        for violation in round_trip_report.violations
    )


def test_protected_to_editable_short_gap_reports_travel_without_spurious_lunch() -> None:
    rule = LunchRule(
        window_start=time(12, 0),
        window_end=time(13, 20),
        minimum_minutes=55,
    )
    protected_period = _period(MONDAY, time(11, 30), time(12, 0), building_id=1)
    editable_period = _period(MONDAY, time(12, 10), time(12, 25), building_id=2)
    protected = _lesson(1, 1, protected_period, room_id=301, module_id=1)
    editable = _lesson(2, 2, editable_period, room_id=302, module_id=2)
    snapshot = _snapshot(
        (
            _assignment(1, class_ids=(10,), room_ids=frozenset({301}), module_id=1, minutes=30),
            _assignment(
                2,
                class_ids=(11,),
                room_ids=frozenset({302}),
                subject_id=102,
                module_id=2,
                minutes=15,
            ),
        ),
        slots=_grid_slots(protected_period, editable_period),
        class_building_ids={10: 1, 11: 2},
        room_building={301: 1, 302: 2},
        building_grid={1: 1, 2: 2},
        lunch_rule=rule,
        protected_lessons=(protected,),
    )

    report = validate_candidate(snapshot, CandidateSchedule((protected, editable)))

    assert not report.valid
    assert ValidationViolationCode.TRAVEL_VIOLATION in _codes(report)
    assert ValidationViolationCode.LUNCH_BREAK_VIOLATION not in _codes(report)


def test_canonical_periods_orders_same_instant_buildings_deterministically() -> None:
    first = _period(MONDAY, time(9), time(10), building_id=1)
    second = _period(MONDAY, time(9), time(10), building_id=2)
    untagged = _period(MONDAY, time(9), time(10))

    forward = canonical_periods((untagged, first, second))
    backward = canonical_periods((second, first, untagged))

    assert forward == backward == (untagged, first, second)
    assert [period.building_id for period in backward] == [None, 1, 2]


def _blank(period, *, teacher_id: int = 201) -> Unavailability:
    return Unavailability(UnavailableResource.TEACHER, teacher_id, period)


@pytest.mark.parametrize(
    ("row_building", "period_building", "expected"),
    [(1, 1, True), (1, 2, False), (None, 2, True), (1, None, True)],
)
def test_unavailability_of_one_building_never_reaches_another(
    row_building, period_building, expected
) -> None:
    row = _blank(_period(MONDAY, time(9), time(10), building_id=row_building))
    other = _period(MONDAY, time(8, 30), time(9, 30), building_id=period_building)

    assert row.overlaps(other) is expected


@pytest.mark.parametrize(("blank_building", "valid"), [(2, True), (1, False)])
def test_a_blank_mark_forbids_only_lessons_of_its_own_building(blank_building, valid) -> None:
    lesson_a = _period(MONDAY, time(9), time(10), building_id=1)
    hours_b = _period(MONDAY, time(8, 30), time(9, 30), building_id=2)
    blank = lesson_a if blank_building == 1 else hours_b
    snapshot = _snapshot(
        (_assignment(1, class_ids=(10,), room_ids=frozenset({301})),),
        slots=_grid_slots(lesson_a, hours_b),
        class_building_ids={10: 1},
        room_building={301: 1},
        building_grid={1: 1, 2: 2},
        unavailable=(_blank(blank),),
    )

    report = validate_candidate(snapshot, CandidateSchedule((_lesson(1, 1, lesson_a),)))

    assert (ValidationViolationCode.RESOURCE_UNAVAILABLE not in _codes(report)) is valid


def test_the_recovery_scenario_cancellation_is_busy_in_every_building() -> None:
    lesson_b = _period(MONDAY, time(8, 30), time(9, 30), building_id=2)
    hours_a = _period(MONDAY, time(9), time(10), building_id=1)
    snapshot = _snapshot(
        (_assignment(1, class_ids=(10,), room_ids=frozenset({302})),),
        slots=_grid_slots(hours_a, lesson_b),
        class_building_ids={10: 2},
        room_building={302: 2},
        building_grid={1: 1, 2: 2},
    )
    seen = []

    def search(perturbed, periods, **_):
        seen.append(perturbed)
        return SimpleNamespace(status=OUTCOME_INFEASIBLE)

    recovery_assessment(
        snapshot,
        (hours_a, lesson_b),
        CandidateSchedule((_lesson(1, 1, lesson_b, room_id=302),)),
        search=search,
    )

    assert {(row.resource_type, row.resource_id) for row in seen[0].unavailable} == {
        (UnavailableResource.TEACHER, 201),
        (UnavailableResource.CLASS, 10),
    }
    assert all(row.overlaps(hours_a) for row in seen[0].unavailable)


def test_availability_capacity_keeps_the_neutral_building_at_a_shared_hour() -> None:
    polo = _period(MONDAY, time(9), time(10), building_id=1)
    sede = _period(MONDAY, time(9), time(10), building_id=2)
    assignments = (
        _assignment(1, class_ids=(10,)),
        _assignment(2, class_ids=(11,), subject_id=102, module_id=2),
    )
    snapshot = _snapshot(
        assignments,
        slots=_grid_slots(polo, sede),
        class_building_ids={10: 1, 11: 2},
        building_grid={1: 1, 2: 2},
        soft_unavailable=(_blank(polo),),
    )

    ledger = AvailabilityLedger.build(snapshot, {1: (polo,), 2: (sede,)}, {1: 60, 2: 60})

    assert ledger.neutral_capacity((TEACHER, 201), polo) == 60


def test_substitute_capacity_counts_an_unavailable_rule_in_every_building() -> None:
    """The rule names the hours of building 1; building 2 overlaps them with other hours."""
    tuesday = MONDAY + timedelta(days=1)
    week = SubstituteWeekFacts(
        monday=MONDAY,
        sunday=MONDAY + timedelta(days=6),
        iso_year=MONDAY.isocalendar().year,
        iso_week=MONDAY.isocalendar().week,
        timezone_name=TZ,
        week_start=ORIGIN,
        week_end=HARD,
        weeks_per_year=1,
        margin_percent=0,
        lunch_minimum=None,
        grid_by_day={
            MONDAY: (WeekGridBlock(1, 1, 0, 540, 600), WeekGridBlock(2, 2, 0, 510, 570)),
            tuesday: (WeekGridBlock(3, 2, 1, 510, 570),),
        },
        blocked_dates=frozenset(),
        meetings=(),
        role_rows_by_teacher={201: (TeacherRole(201, 1, 30, False),)},
        slot_templates_by_teacher={},
        availability_by_teacher={},
        lunch_preferences_by_teacher={},
        published_intervals_by_teacher={},
        block_intervals_by_teacher={},
        school_rules=(
            SchoolRule(
                kind=RuleKind.UNAVAILABLE,
                targets=(RuleTarget(TargetKind.TEACHER, 201),),
                target_count=1,
                weekdays=(0,),
                start_time=time(9),
                end_time=time(10),
            ),
        ),
        has_buildings=True,
        class_building_ids={},
        class_building_days=(),
        timeslot_keys={
            1: (None, time(9), time(10)),
            2: (None, time(8, 30), time(9, 30)),
            3: (None, time(8, 30), time(9, 30)),
        },
        timeslot_by_key={
            (None, 0, time(9), time(10)): 1,
            (None, 0, time(8, 30), time(9, 30)): 2,
            (None, 1, time(8, 30), time(9, 30)): 3,
        },
    )
    hour = _period(tuesday, time(8, 30), time(9, 30))
    effects = translate_rules(
        week.school_rules,
        RuleScope(
            timezone_name=week.timezone_name,
            dates=tuple(week.monday + timedelta(days=offset) for offset in range(7)),
            assignments=(LessonScope(0, 201, None, ()),),
            building_on=lambda class_id, day: None,
            has_buildings=week.has_buildings,
        ),
    )

    exclusions = role_meeting_exclusions(
        week,
        TeacherFact(201, False, None),
        LessonFact(tuesday, hour.start_utc, hour.end_utc, time(8, 30), time(9, 30), 301),
        swapped_days=effects.swapped_days,
        unavailable=effects.unavailable,
        school_rules=None,
    )

    assert [row["code"] for row in exclusions] == ["role"]
