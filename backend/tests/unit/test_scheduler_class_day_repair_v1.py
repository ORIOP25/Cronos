"""The repair of class days that break their shape (Phase 4 S7, W10).

Every test ends in the independent validator: the repair may move or release
lessons, but never hand back a timetable that breaks a hard rule.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from time import monotonic

import pytest

from app.scheduler.application.generation import generate_complete
from app.scheduler.domain.candidate import (
    CandidateSchedule,
    ModuleSlice,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import accepted_short_days, validate_candidate
from app.scheduler.domain.results import OUTCOME_PARTIAL
from app.scheduler.domain.rule_primitives import ClassHourRules
from app.scheduler.infrastructure import search as search_module
from app.scheduler.infrastructure.annual_model import plan_annual_quotas
from app.scheduler.infrastructure.class_day_repair import repair_class_days
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import STATUS_PARTIAL, solve_placement
from app.scheduler.infrastructure.search import search_complete_schedule
from tests.unit.test_scheduler_class_hours_construction_v1 import (
    MONDAY,
    OWN,
    SHARED,
    SHORT,
    STARTS,
    TURNS,
    _clock,
    _school,
)
from tests.unit.test_scheduler_search_fallback_v1 import POLICY

SHORT_RULES = ClassHourRules(short_day=SHORT)


def _day_hours(periods, day_offset: int, count: int) -> list:
    day = MONDAY + timedelta(days=day_offset)
    return [p for p in periods if p.building_id == 1 and p.school_date == day][:count]


def _lessons(assignment_id: int, periods) -> CandidateSchedule:
    return CandidateSchedule(
        tuple(
            ScheduledLesson(
                lesson_id=number,
                assignment_id=assignment_id,
                period=period,
                room_id=301,
                credit_minutes=60,
                slices=(),
            )
            for number, period in enumerate(periods, start=1)
        )
    )


def _positions(candidate: CandidateSchedule) -> set:
    return {(row.assignment_id, row.period) for row in candidate.lessons}


def _assert_valid(snapshot, candidate) -> None:
    report = validate_candidate(snapshot, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]


def _minutes(candidate: CandidateSchedule) -> int:
    return sum(row.credit_minutes for row in candidate.lessons)


def _only_two_mornings():
    """The teacher can teach Monday and Tuesday at 09:00 only, so no day can be long."""
    snapshot, periods = _school({1: [(OWN, 5)]}, SHORT_RULES, weeks=3)
    blocked = tuple(
        Unavailability(UnavailableResource.TEACHER, OWN, period)
        for period in periods
        if period.building_id == 1
        and not (period.school_date.weekday() < 2 and period.start_local == _clock(540))
    )
    return replace(snapshot, unavailable=snapshot.unavailable + blocked), periods


def test_placement_with_unplaced_hours_is_partial_and_valid() -> None:
    snapshot, periods = _only_two_mornings()
    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=20.0)

    outcome = solve_placement(
        snapshot, periods, distribution=plan.distribution, time_limit_seconds=30.0
    )

    assert outcome.status == STATUS_PARTIAL, outcome.message
    _assert_valid(snapshot, outcome.candidate)
    assert (_minutes(outcome.candidate), sum(u.minutes for u in outcome.candidate.unplaced)) == (
        120,
        180,
    )


def test_generation_returns_the_valid_partial_schedule() -> None:
    snapshot, periods = _only_two_mornings()

    result = generate_complete(
        snapshot,
        periods,
        search=search_complete_schedule,
        time_limit_seconds=30.0,
        assess_recovery=False,
        allow_partial=True,
    )

    assert result.outcome == OUTCOME_PARTIAL, result.message
    _assert_valid(snapshot, result.candidate)
    assert _minutes(result.candidate) == 120


@pytest.mark.parametrize("update", [False, True], ids=["generation", "update"])
def test_a_partial_placement_is_kept_when_the_partial_construction_builds_nothing(
    monkeypatch, update
) -> None:
    snapshot, periods = _only_two_mornings()
    for name in ("construct_schedule", "construct_recovery"):
        monkeypatch.setattr(search_module, name, lambda *args, **kwargs: None)

    if update:
        snapshot = replace(snapshot, strategy=SchedulingStrategy.ADAPTIVE_RECOVERY)
        outcome = search_module.search_adaptive_schedule(
            snapshot,
            periods,
            CandidateSchedule(()),
            POLICY,
            time_limit_seconds=30.0,
            stop_at_first_complete=True,
            allow_partial=True,
        )
    else:
        outcome = search_complete_schedule(
            snapshot, periods, time_limit_seconds=30.0, allow_partial=True
        )

    assert outcome.status == OUTCOME_PARTIAL, outcome.message
    _assert_valid(snapshot, outcome.candidate)
    assert _minutes(outcome.candidate) == 120


def test_release_keeps_the_teacher_presence_minimum() -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 5)], 3: [(SHARED, 5), (OWN, 15)]}, SHORT_RULES, weeks=3
    )
    open_hours = {_clock(STARTS[1][0]), _clock(STARTS[1][1])}
    closed = tuple(
        Unavailability(UnavailableResource.TEACHER, SHARED, period)
        for period in periods
        if period.building_id == 1 and period.start_local not in open_hours
    )
    snapshot = replace(
        snapshot,
        unavailable=snapshot.unavailable + closed,
        teacher_presence=(TeacherPresenceRule(SHARED, False, 120, 600),),
    )

    candidate = construct_schedule(snapshot, periods, deadline=monotonic() + 60, allow_partial=True)

    assert candidate is not None
    _assert_valid(snapshot, candidate)


def _week_with_a_single_monday():
    """Monday 1 lesson, Tuesday and Wednesday 4, Thursday 3."""
    snapshot, periods = _school({1: [(OWN, 12)]}, SHORT_RULES, weeks=1)
    hours = [
        *_day_hours(periods, 0, 1),
        *_day_hours(periods, 1, 4),
        *_day_hours(periods, 2, 4),
        *_day_hours(periods, 3, 3),
    ]
    return snapshot, periods, _lessons(100 + OWN, hours)


def test_one_move_fixes_a_short_day_and_keeps_the_other_days() -> None:
    snapshot, periods, candidate = _week_with_a_single_monday()

    result = repair_class_days(snapshot, periods, candidate)

    _assert_valid(snapshot, result)
    assert len(_positions(candidate) - _positions(result)) == 1
    assert not result.unplaced
    assert accepted_short_days(snapshot, result) == []


def test_after_the_deadline_it_only_releases() -> None:
    snapshot, periods, candidate = _week_with_a_single_monday()

    result = repair_class_days(snapshot, periods, candidate, deadline=monotonic() - 1)

    _assert_valid(snapshot, result)
    assert _positions(result) < _positions(candidate)


def test_a_strict_pass_moves_no_lesson_into_evitar() -> None:
    snapshot, periods, candidate = _week_with_a_single_monday()
    used = _positions(candidate)
    avoided = tuple(
        Unavailability(UnavailableResource.TEACHER, OWN, period)
        for period in periods
        if period.building_id == 1 and (100 + OWN, period) not in used
    )
    snapshot = replace(snapshot, soft_unavailable=avoided)

    result = repair_class_days(snapshot, periods, candidate, strict=True)

    _assert_valid(snapshot, result)
    assert _positions(result) <= used


def test_a_protected_day_can_receive_lessons() -> None:
    snapshot, periods = _school({1: [(OWN, 5)]}, SHORT_RULES, weeks=1)
    hours = [
        *_day_hours(periods, 0, 1),
        *_day_hours(periods, 1, 1),
        *_day_hours(periods, 2, 3),
    ]
    candidate = _lessons(100 + OWN, hours)
    monday = replace(candidate.lessons[0], slices=(ModuleSlice(1, 100 + OWN, 0, 60),))
    candidate = replace(candidate, lessons=(monday, *candidate.lessons[1:]))
    snapshot = replace(snapshot, protected_lessons=(monday,))
    blocked = tuple(
        Unavailability(UnavailableResource.TEACHER, OWN, period)
        for period in periods
        if period.building_id == 1
        and period.school_date != MONDAY
        and period not in {row.period for row in candidate.lessons}
    )
    snapshot = replace(snapshot, unavailable=snapshot.unavailable + blocked)

    result = repair_class_days(snapshot, periods, candidate)

    _assert_valid(snapshot, result)
    dates = [row.period.school_date for row in result.lessons]
    assert dates.count(MONDAY) == 2
    assert MONDAY + timedelta(days=1) not in dates


def test_a_day_with_both_lunch_turns_taken_is_repaired() -> None:
    rules = ClassHourRules(lunch_turns=((1, TURNS),))
    snapshot, periods = _school({1: [(OWN, 9)]}, rules, weeks=1)
    both_turns = _day_hours(periods, 0, 5)  # 12:20 and 13:30 lie in both turns
    candidate = _lessons(100 + OWN, [*both_turns, *_day_hours(periods, 1, 4)])

    result = repair_class_days(snapshot, periods, candidate)

    _assert_valid(snapshot, result)
    assert not result.unplaced


def test_a_joint_hour_that_only_one_class_can_complete_stays_unplaced() -> None:
    """Class 1 can complete the joint Monday, class 3 cannot: the hour is left out."""
    joint, partner = 5, 6
    snapshot, periods = _school(
        {1: [(OWN, 5), (joint, 1)], 3: [(partner, 3)]}, SHORT_RULES, weeks=1
    )
    third_and_fourth = {_clock(STARTS[1][2]), _clock(STARTS[1][3])}

    def closed(teacher: int, period) -> bool:
        monday = period.school_date == MONDAY
        if teacher == joint:
            return not monday
        return monday and (teacher == partner or period.start_local not in third_and_fourth)

    snapshot = replace(
        snapshot,
        assignments=tuple(
            replace(row, class_ids=(1, 3)) if row.teacher_id == joint else row
            for row in snapshot.assignments
        ),
        unavailable=tuple(
            Unavailability(UnavailableResource.TEACHER, teacher, period)
            for teacher in (OWN, joint, partner)
            for period in periods
            if period.building_id == 1 and closed(teacher, period)
        ),
    )
    broken = CandidateSchedule(
        tuple(
            ScheduledLesson(
                lesson_id=number,
                assignment_id=assignment_id,
                period=period,
                room_id=301 if assignment_id != 306 else 303,
                credit_minutes=60,
                slices=(),
            )
            for number, (assignment_id, period) in enumerate(
                [(105, _day_hours(periods, 0, 1)[0])]
                + [(100 + OWN, period) for period in _day_hours(periods, 1, 5)]
                + [(306, period) for period in _day_hours(periods, 1, 3)],
                start=1,
            )
        )
    )

    repaired = repair_class_days(snapshot, periods, broken)

    _assert_valid(snapshot, repaired)
    assert [(row.assignment_id, row.minutes) for row in repaired.unplaced] == [(105, 60)]
    assert _minutes(repaired) == 8 * 60
