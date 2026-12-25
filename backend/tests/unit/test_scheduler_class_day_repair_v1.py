"""The repair of class days that break their shape (Phase 4 S7, W10).

Every test ends in the independent validator: the repair may move or release
lessons, but never hand back a timetable that breaks a hard rule.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import time, timedelta
from time import monotonic

import pytest

from app.scheduler.application.generation import generate_complete
from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    GridSlot,
    LunchRule,
    ModuleSlice,
    PlanningSnapshot,
    ScheduledLesson,
    SchedulingStrategy,
    TeacherPresenceRule,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import accepted_short_days, validate_candidate
from app.scheduler.domain.class_day_shape import ShortDay
from app.scheduler.domain.priorities import DEFAULT_LEVELS, PriorityWeights
from app.scheduler.domain.priority_value import _gap_minutes, _local_interval
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.domain.results import OUTCOME_PARTIAL
from app.scheduler.domain.rule_primitives import ClassHourRules, ModuleHold, Pin, SchoolRuleSet
from app.scheduler.infrastructure import search as search_module
from app.scheduler.infrastructure.annual_model import plan_annual_quotas
from app.scheduler.infrastructure.class_day_repair import repair_class_days
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import STATUS_PARTIAL, solve_placement
from app.scheduler.infrastructure.search import search_complete_schedule
from tests.unit.test_scheduler_buildings_construction_v1 import ORIGIN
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
from tests.unit.test_scheduler_groups_v1 import _calendar, _unit
from tests.unit.test_scheduler_groups_v1 import _school as _school_of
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


_TZ = "Europe/Lisbon"
TUESDAY = MONDAY + timedelta(days=1)


def _repair_assignment(identity, class_id, teacher_id, room_id):
    return Assignment(
        identity,
        (class_id,),
        identity,
        teacher_id,
        frozenset({room_id}),
        (ModuleRequirement(identity * 10, 1, 60),),
    )


def _repair_lesson(lesson_id, assignment_id, day, hour, room_id, *, module_id=None, offset=0):
    return ScheduledLesson(
        lesson_id,
        assignment_id,
        normalize_period(day, time(hour), time(hour + 1), _TZ),
        room_id,
        60,
        (
            ModuleSlice(
                lesson_id, assignment_id * 10 if module_id is None else module_id, offset, 60
            ),
        ),
    )


def _repair_periods(hours):
    return tuple(
        normalize_period(day, time(hour), time(hour + 1), _TZ)
        for day in (MONDAY, TUESDAY)
        for hour in hours
    )


def _closed(teacher_id, periods, open_periods):
    return tuple(
        Unavailability(UnavailableResource.TEACHER, teacher_id, period)
        for period in periods
        if period not in open_periods
    )


def _repair_snapshot(assignments, rules, unavailable, *, hours, paper=(), holds=()):
    return PlanningSnapshot(
        strategy=SchedulingStrategy.COMPLETE_GENERATION,
        origin=MONDAY,
        preferred_end_date=TUESDAY,
        hard_end_date=TUESDAY,
        timezone_name=_TZ,
        grid_slots=tuple(
            GridSlot(weekday, time(hour), time(hour + 1)) for weekday in (0, 1) for hour in hours
        ),
        assignments=assignments,
        executed_minutes={},
        blocked_dates=frozenset(),
        unavailable=tuple(unavailable),
        baseline_lessons=tuple(paper),
        school_rules=SchoolRuleSet.of((), rules, (), (), None, holds),
    )


def _class_day_gap(snapshot, candidate, class_id, day):
    intervals = [
        _local_interval(row.period)
        for row in candidate.lessons
        if row.period.school_date == day
        and class_id in snapshot.assignment_for(row.assignment_id).class_ids
    ]
    return _gap_minutes(intervals, snapshot.day_grid(day.weekday()), snapshot.lunch_rule)


def _middle_lesson_school():
    hours = (9, 10, 11, 12)
    periods = _repair_periods(hours)
    assignments = (
        _repair_assignment(1, 1, 1, 101),
        _repair_assignment(2, 1, 2, 102),
        _repair_assignment(3, 1, 3, 103),
        _repair_assignment(4, 1, 4, 104),
    )
    unavailable = (
        *_closed(
            3,
            periods,
            {p for p in periods if p.school_date == MONDAY and p.start_local.hour == 12},
        ),
        *_closed(
            4,
            periods,
            {p for p in periods if p.school_date == TUESDAY and p.start_local.hour == 9},
        ),
    )
    snapshot = _repair_snapshot(
        assignments,
        ClassHourRules(lunch_turns=((None, ((600, 660),)),)),
        unavailable,
        hours=hours,
    )
    candidate = CandidateSchedule(
        (
            _repair_lesson(1, 1, MONDAY, 9, 101),
            _repair_lesson(2, 2, MONDAY, 10, 102),
            _repair_lesson(3, 3, MONDAY, 12, 103),
            _repair_lesson(4, 4, TUESDAY, 9, 104),
        )
    )
    return snapshot, periods, candidate


def test_repair_does_not_move_the_middle_lesson_that_opens_two_gap_hours() -> None:
    snapshot, periods, candidate = _middle_lesson_school()

    result = repair_class_days(
        snapshot,
        periods,
        candidate,
        weights=PriorityWeights(dict(DEFAULT_LEVELS)),
    )

    _assert_valid(snapshot, result)
    assert _class_day_gap(snapshot, result, 1, MONDAY) <= 60


def _published_two_gap_school():
    hours = (9, 10, 11, 12, 13)
    periods = _repair_periods(hours)
    assignments = (
        _repair_assignment(1, 1, 1, 101),
        _repair_assignment(2, 1, 2, 102),
        _repair_assignment(3, 1, 3, 103),
        _repair_assignment(4, 1, 4, 104),
    )
    unavailable = (
        *_closed(
            1,
            periods,
            {p for p in periods if p.school_date == TUESDAY and p.start_local.hour == 9},
        ),
        *_closed(
            3,
            periods,
            {p for p in periods if p.school_date == TUESDAY and p.start_local.hour == 13},
        ),
        *_closed(
            4,
            periods,
            {p for p in periods if p.school_date == MONDAY and p.start_local.hour == 9},
        ),
    )
    lessons = (
        _repair_lesson(1, 1, TUESDAY, 9, 101),
        _repair_lesson(2, 2, TUESDAY, 11, 102),
        _repair_lesson(3, 3, TUESDAY, 13, 103),
        _repair_lesson(4, 4, MONDAY, 9, 104),
    )
    snapshot = _repair_snapshot(
        assignments,
        ClassHourRules(short_day=ShortDay(120, 120, 180)),
        unavailable,
        hours=hours,
        paper=lessons[:3],
    )
    return snapshot, periods, CandidateSchedule(lessons)


def _trim_school(holds):
    hours = (9, 10, 11, 12)
    periods = _repair_periods(hours)
    assignments = (
        _repair_assignment(1, 1, 1, 101),
        _repair_assignment(2, 1, 2, 102),
        Assignment(
            3,
            (1,),
            3,
            3,
            frozenset({103}),
            (ModuleRequirement(30, 1, 60), ModuleRequirement(31, 2, 60)),
        ),
    )
    rules = ClassHourRules(lunch_turns=((None, ((540, 600), (660, 720))),))
    snapshot = _repair_snapshot(assignments, rules, (), hours=hours, holds=holds)
    candidate = CandidateSchedule(
        (
            _repair_lesson(1, 1, MONDAY, 9, 101),
            _repair_lesson(2, 2, MONDAY, 10, 102),
            _repair_lesson(3, 3, MONDAY, 11, 103, module_id=30),
            _repair_lesson(4, 3, TUESDAY, 9, 103, module_id=31),
        )
    )
    return snapshot, periods, candidate


def test_trim_picks_the_first_lesson_when_the_last_carries_the_hold() -> None:
    snapshot, periods, candidate = _trim_school((ModuleHold(3, 30, (TUESDAY,)),))

    result = repair_class_days(snapshot, periods, candidate, deadline=monotonic() - 1)

    _assert_valid(snapshot, result)
    assert accepted_short_days(snapshot, result) == []
    assert _positions(result) == {
        (2, normalize_period(MONDAY, time(10), time(11), _TZ)),
        (3, normalize_period(MONDAY, time(11), time(12), _TZ)),
        (3, normalize_period(TUESDAY, time(9), time(10), _TZ)),
    }
    assert [(row.assignment_id, row.minutes) for row in result.unplaced] == [(1, 60)]
    assert _minutes(result) == 180


def test_trim_without_holds_keeps_the_last_lesson_choice() -> None:
    snapshot, periods, candidate = _trim_school(())

    result = repair_class_days(snapshot, periods, candidate, deadline=monotonic() - 1)

    _assert_valid(snapshot, result)
    assert accepted_short_days(snapshot, result) == []
    assert _positions(result) == {
        (1, normalize_period(MONDAY, time(9), time(10), _TZ)),
        (2, normalize_period(MONDAY, time(10), time(11), _TZ)),
        (3, normalize_period(TUESDAY, time(9), time(10), _TZ)),
    }
    assert [(row.assignment_id, row.module_id, row.minutes) for row in result.unplaced] == [
        (3, 31, 60)
    ]
    assert _minutes(result) == 180


def test_a_published_two_gap_day_keeps_its_lessons_in_an_update() -> None:
    snapshot, periods, candidate = _published_two_gap_school()

    result = repair_class_days(
        snapshot,
        periods,
        candidate,
        weights=PriorityWeights(dict(DEFAULT_LEVELS)),
    )

    _assert_valid(snapshot, result)
    assert _class_day_gap(snapshot, result, 1, TUESDAY) == 120
    assert {
        (row.assignment_id, row.period.start_local.hour)
        for row in result.lessons
        if row.period.school_date == TUESDAY
    } == {(1, 9), (2, 11), (3, 13)}
    assert {row.assignment_id for row in result.unplaced} == {4}


_WEIGHTS = PriorityWeights(dict(DEFAULT_LEVELS))


def _opened_gap_school(*, absent=(), only_the_plan_fits=False):
    """Published Monday 9 to 13 without a gap; the plan lost the lessons at 10 and 11.

    Assignment 5 (teacher 5) taught both and now has them on Tuesday, where it fits.
    """
    hours = (9, 10, 11, 12, 13)
    periods = _repair_periods(hours)
    assignments = (
        _repair_assignment(1, 1, 1, 101),
        _repair_assignment(2, 1, 2, 102),
        _repair_assignment(3, 1, 3, 103),
        Assignment(5, (1,), 5, 5, frozenset({105}), (ModuleRequirement(50, 1, 120),)),
    )
    published = (
        _repair_lesson(1, 1, MONDAY, 9, 101),
        _repair_lesson(2, 5, MONDAY, 10, 105),
        _repair_lesson(3, 5, MONDAY, 11, 105, offset=60),
        _repair_lesson(4, 2, MONDAY, 12, 102),
        _repair_lesson(5, 3, MONDAY, 13, 103),
    )
    unavailable = [
        Unavailability(UnavailableResource.TEACHER, 5, period)
        for period in periods
        if period.school_date == MONDAY and period.start_local.hour in absent
    ]
    if only_the_plan_fits:
        plan_hours = {1: (MONDAY, 9), 2: (MONDAY, 12), 3: (MONDAY, 13)}
        for teacher, (day, hour) in plan_hours.items():
            unavailable += _closed(
                teacher,
                periods,
                {p for p in periods if p.school_date == day and p.start_local.hour == hour},
            )
        unavailable += _closed(5, periods, {p for p in periods if p.school_date == TUESDAY})
    snapshot = _repair_snapshot(assignments, None, unavailable, hours=hours, paper=published)
    plan = CandidateSchedule(
        (
            published[0],
            published[3],
            published[4],
            _repair_lesson(6, 5, TUESDAY, 9, 105),
            _repair_lesson(7, 5, TUESDAY, 10, 105, offset=60),
        )
    )
    return snapshot, periods, plan


def test_a_gap_the_plan_opened_is_closed_with_a_lesson_of_another_day() -> None:
    snapshot, periods, candidate = _opened_gap_school()
    assert _class_day_gap(snapshot, candidate, 1, MONDAY) == 120

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    _assert_valid(snapshot, result)
    assert _class_day_gap(snapshot, result, 1, MONDAY) <= 60
    assert not result.unplaced
    assert len(_positions(candidate) - _positions(result)) == 1


def test_a_gap_of_an_absence_waits_for_a_substitution() -> None:
    snapshot, periods, candidate = _opened_gap_school(absent=(10, 11))

    assert repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS) is candidate


def test_no_lesson_is_left_out_to_close_a_gap() -> None:
    snapshot, periods, candidate = _opened_gap_school(only_the_plan_fits=True)

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    assert result is candidate


def test_a_move_inside_the_day_does_not_open_two_gap_hours() -> None:
    """The afternoon needs a second hour: the 9:00 lesson moves, not the one at 10:00."""
    hours = (9, 10, 11, 12, 13, 14, 15)
    taught = {1: 9, 2: 10, 3: 12, 4: 14}
    periods = _repair_periods(hours)
    open_hours = {1: {9, 15}, 2: {10, 15}, 3: {12}, 4: {14}}
    snapshot = _repair_snapshot(
        tuple(_repair_assignment(row, 1, row, 100 + row) for row in taught),
        ClassHourRules(short_day=ShortDay(180, 120, 180), lunch_turns=((None, ((780, 840),)),)),
        tuple(
            mark
            for teacher, allowed in open_hours.items()
            for mark in _closed(
                teacher,
                periods,
                {p for p in periods if p.school_date == MONDAY and p.start_local.hour in allowed},
            )
        ),
        hours=hours,
    )
    snapshot = replace(snapshot, lunch_rule=LunchRule(time(13), time(14), 60))
    candidate = CandidateSchedule(
        tuple(_repair_lesson(row, row, MONDAY, hour, 100 + row) for row, hour in taught.items())
    )

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    _assert_valid(snapshot, result)
    assert not result.unplaced
    assert _class_day_gap(snapshot, result, 1, MONDAY) == 60


@pytest.mark.parametrize(("other_hour", "closes"), [(12, True), (14, False)])
def test_a_joint_lesson_closes_a_gap_only_when_every_class_accepts_it(other_hour, closes) -> None:
    """The joint lesson of Tuesday fits class 1's Monday; class 2 has its own Monday."""
    hours = (9, 10, 11, 12, 13, 14)
    periods = _repair_periods(hours)
    joint = Assignment(5, (1, 2), 5, 5, frozenset({105}), (ModuleRequirement(50, 1, 60),))
    fixed = {1: (1, 9), 2: (1, 12), 3: (1, 13), 4: (2, other_hour)}
    assignments = (
        *(
            _repair_assignment(row, class_id, row, 100 + row)
            for row, (class_id, _) in fixed.items()
        ),
        joint,
    )
    unavailable = tuple(
        mark
        for teacher, (_class_id, hour) in fixed.items()
        for mark in _closed(
            teacher,
            periods,
            {p for p in periods if p.school_date == MONDAY and p.start_local.hour == hour},
        )
    )
    snapshot = _repair_snapshot(assignments, None, unavailable, hours=hours)
    lessons = tuple(
        _repair_lesson(row, row, MONDAY, hour, 100 + row) for row, (_, hour) in fixed.items()
    )
    candidate = CandidateSchedule((*lessons, _repair_lesson(5, 5, TUESDAY, 9, 105)))

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    _assert_valid(snapshot, result)
    assert not result.unplaced
    assert (result is not candidate) == closes
    for class_id in (1, 2):
        gap = _class_day_gap(snapshot, result, class_id, MONDAY)
        assert gap <= 60 or (class_id == 1 and not closes)


def test_a_whole_morning_moves_when_one_lesson_would_leave_it_too_short() -> None:
    """9:00 and 12:00 stand around the gap: neither may stay alone before lunch."""
    hours = (9, 10, 11, 12, 13, 14, 15)
    periods = _repair_periods(hours)
    monday = {1: 9, 2: 12, 3: 14, 4: 15}
    tuesday = {1: 9, 2: 12}
    assignments = (
        *(_repair_assignment(row, 1, row, 100 + row) for row in monday),
        Assignment(5, (1,), 5, 5, frozenset({105}), (ModuleRequirement(50, 1, 120),)),
    )
    open_hours = {
        **{
            row: {(MONDAY, monday[row]), *([(TUESDAY, tuesday[row])] if row in tuesday else [])}
            for row in monday
        },
        5: {(TUESDAY, 10), (TUESDAY, 11)},
    }
    unavailable = tuple(
        mark
        for teacher, allowed in open_hours.items()
        for mark in _closed(
            teacher,
            periods,
            {p for p in periods if (p.school_date, p.start_local.hour) in allowed},
        )
    )
    snapshot = replace(
        _repair_snapshot(
            assignments, ClassHourRules(short_day=ShortDay(120, 120, 180)), unavailable, hours=hours
        ),
        lunch_rule=LunchRule(time(13), time(14), 60),
    )
    candidate = CandidateSchedule(
        (
            *(_repair_lesson(row, row, MONDAY, hour, 100 + row) for row, hour in monday.items()),
            _repair_lesson(5, 5, TUESDAY, 10, 105),
            _repair_lesson(6, 5, TUESDAY, 11, 105, offset=60),
        )
    )

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    _assert_valid(snapshot, result)
    assert not result.unplaced
    assert {
        (row.assignment_id, row.period.start_local.hour)
        for row in result.lessons
        if row.period.school_date == MONDAY
    } == {(3, 14), (4, 15)}


def _two_edges_school(last_hour, *, fixed_hours=(), published_hours=()):
    """Monday 9:00, 10:00 when fixed, and ``last_hour``; every teacher can also teach Tuesday."""
    hours = (9, 10, 11, 12, 13)
    periods = _repair_periods(hours)
    lessons = tuple(
        _repair_lesson(row, row, MONDAY, hour, 100 + row)
        for row, hour in enumerate(sorted({9, *fixed_hours, last_hour}), start=1)
    )
    monday = {row.assignment_id: row.period for row in lessons}
    unavailable = tuple(
        mark
        for teacher, own in monday.items()
        for mark in _closed(
            teacher, periods, {p for p in periods if p.school_date == TUESDAY or p == own}
        )
    )

    def at(chosen):
        return tuple(row for row in lessons if row.period.start_local.hour in chosen)

    snapshot = _repair_snapshot(
        tuple(_repair_assignment(row, 1, row, 100 + row) for row in monday),
        None,
        unavailable,
        hours=hours,
        paper=at(published_hours),
    )
    # A lesson on Tuesday, because the class moves only to days it already has.
    extra = _repair_assignment(9, 1, 9, 109)
    snapshot = replace(
        snapshot,
        assignments=(*snapshot.assignments, extra),
        unavailable=(
            *snapshot.unavailable,
            *_closed(9, periods, {p for p in periods if p.start_local.hour == 9}),
        ),
        protected_lessons=at(fixed_hours),
    )
    return (
        snapshot,
        periods,
        CandidateSchedule((*lessons, _repair_lesson(9, 9, TUESDAY, 9, 109))),
    )


def _monday_hours(result) -> set[int]:
    return {
        row.period.start_local.hour for row in result.lessons if row.period.school_date == MONDAY
    }


def test_the_only_free_lesson_of_a_day_with_started_lessons_moves() -> None:
    snapshot, periods, candidate = _two_edges_school(13, fixed_hours=(9, 10))

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    _assert_valid(snapshot, result)
    assert not result.unplaced
    assert _monday_hours(result) == {9, 10}


def test_a_new_lesson_moves_before_a_published_one() -> None:
    snapshot, periods, candidate = _two_edges_school(12, published_hours=(12,))

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    _assert_valid(snapshot, result)
    assert not result.unplaced
    assert _monday_hours(result) == {12}


@pytest.mark.parametrize(
    "options",
    [{"fill": True}, {"should_cancel": lambda: True}],
    ids=["last_attempt_at_a_complete_year", "cancelled"],
)
def test_a_pass_that_keeps_its_gaps_returns_the_same_plan(options) -> None:
    snapshot, periods, candidate = _opened_gap_school()

    assert repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS, **options) is candidate


def _new_monday_and_published_tuesday(tuesday_minutes, *, published_can_move):
    """New lessons on Monday at 9:00 and 12:00; only the second can also go to Tuesday."""

    def slot(day, hour):
        minutes = 60 if day == MONDAY else tuesday_minutes
        return normalize_period(day, time(hour), _clock(hour * 60 + minutes), _TZ)

    hours = (9, 10, 11, 12)
    periods = tuple(slot(day, hour) for day in (MONDAY, TUESDAY) for hour in hours)
    places = {1: (MONDAY, 9), 2: (MONDAY, 12), 3: (TUESDAY, 9)}
    extra = {2: {slot(TUESDAY, 10)}, 3: {slot(MONDAY, 10)} if published_can_move else set()}
    minutes = {1: 60, 2: 60, 3: tuesday_minutes}
    lessons = tuple(
        ScheduledLesson(
            row,
            row,
            slot(day, hour),
            100 + row,
            minutes[row],
            (ModuleSlice(row, row * 10, 0, minutes[row]),),
        )
        for row, (day, hour) in places.items()
    )
    assignments = tuple(
        replace(
            _repair_assignment(row, 1, row, 100 + row),
            modules=(ModuleRequirement(row * 10, 1, minutes[row]),),
        )
        for row in places
    )
    unavailable = tuple(
        mark
        for row, place in places.items()
        for mark in _closed(row, periods, {slot(*place), *extra.get(row, ())})
    )
    snapshot = replace(
        _repair_snapshot(assignments, None, unavailable, hours=hours, paper=lessons[2:]),
        grid_slots=tuple(
            GridSlot(row.school_date.weekday(), row.start_local, row.end_local) for row in periods
        ),
    )
    return snapshot, periods, CandidateSchedule(lessons)


def test_a_published_lesson_stays_when_a_new_one_can_close_the_gap() -> None:
    snapshot, periods, candidate = _new_monday_and_published_tuesday(60, published_can_move=True)

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    _assert_valid(snapshot, result)
    assert not result.unplaced
    assert {
        (row.assignment_id, row.period.school_date, row.period.start_local.hour)
        for row in result.lessons
    } == {(1, MONDAY, 9), (2, TUESDAY, 10), (3, TUESDAY, 9)}


def test_no_minute_is_lost_in_a_shorter_hour_to_close_a_gap() -> None:
    snapshot, periods, candidate = _new_monday_and_published_tuesday(45, published_can_move=False)

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    _assert_valid(snapshot, result)
    assert not result.unplaced


def test_the_next_lesson_is_tried_when_the_first_would_lose_minutes() -> None:
    """Monday 10:00 is a 45-minute hour: the 60-minute lesson of Tuesday does not fit it."""

    def slot(day, hour, minutes):
        return normalize_period(day, time(hour), _clock(hour * 60 + minutes), _TZ)

    free = slot(MONDAY, 10, 45)
    places = {
        1: slot(MONDAY, 9, 60),
        2: slot(MONDAY, 12, 60),
        3: slot(TUESDAY, 9, 45),
        4: slot(TUESDAY, 10, 60),
    }
    periods = (places[1], free, slot(MONDAY, 11, 45), places[2], places[3], places[4])
    snapshot = replace(
        _repair_snapshot(
            tuple(
                replace(
                    _repair_assignment(row, 1, row, 100 + row),
                    modules=(ModuleRequirement(row * 10, 1, place.duration_minutes),),
                )
                for row, place in places.items()
            ),
            None,
            tuple(
                mark
                for row, place in places.items()
                for mark in _closed(row, periods, {place, free} if row > 2 else {place})
            ),
            hours=(9, 10, 11, 12),
        ),
        grid_slots=tuple(
            GridSlot(row.school_date.weekday(), row.start_local, row.end_local) for row in periods
        ),
    )
    candidate = CandidateSchedule(
        tuple(
            ScheduledLesson(
                row,
                row,
                place,
                100 + row,
                place.duration_minutes,
                (ModuleSlice(row, row * 10, 0, place.duration_minutes),),
            )
            for row, place in places.items()
        )
    )

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    _assert_valid(snapshot, result)
    assert not result.unplaced
    assert (3, free) in _positions(result)


def test_a_gap_that_a_later_move_closes_costs_no_hour() -> None:
    """Every lesson fits only through a step that leaves two gap hours for a moment."""
    hours = (9, 10, 11, 12, 13)
    periods = _repair_periods(hours)
    open_hours = {
        1: {(MONDAY, 10), (MONDAY, 13), (TUESDAY, 9), (TUESDAY, 13)},
        2: {(TUESDAY, 9)},
        3: {(MONDAY, 9), (MONDAY, 12), (TUESDAY, 11)},
        4: {(MONDAY, 10), (MONDAY, 13), (TUESDAY, 9), (TUESDAY, 11)},
        5: {(MONDAY, 9), (MONDAY, 10)},
        6: {(MONDAY, 9), (MONDAY, 11), (TUESDAY, 10), (TUESDAY, 12)},
    }
    snapshot = _repair_snapshot(
        tuple(_repair_assignment(row, 1, row, 100 + row) for row in open_hours),
        ClassHourRules(lunch_turns=((None, ((600, 660),)),)),
        tuple(
            mark
            for row, allowed in open_hours.items()
            for mark in _closed(
                row,
                periods,
                {p for p in periods if (p.school_date, p.start_local.hour) in allowed},
            )
        ),
        hours=hours,
    )
    start = {
        1: (MONDAY, 10),
        2: (TUESDAY, 9),
        3: (MONDAY, 12),
        4: (TUESDAY, 11),
        5: (MONDAY, 9),
        6: (TUESDAY, 12),
    }
    candidate = CandidateSchedule(
        tuple(_repair_lesson(row, row, *start[row], 100 + row) for row in start)
    )

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    _assert_valid(snapshot, result)
    assert not result.unplaced
    assert _class_day_gap(snapshot, result, 1, MONDAY) <= 60
    assert _class_day_gap(snapshot, result, 1, TUESDAY) <= 60


def test_saving_an_hour_never_leaves_a_new_day_with_two_gap_hours() -> None:
    """All three lessons fit only at 10:00, 11:00 and 14:00: one waits instead."""
    hours = (9, 10, 11, 12, 13, 14)
    periods = _repair_periods(hours)
    open_hours = {
        1: {(MONDAY, 12), (TUESDAY, 10), (TUESDAY, 12)},
        2: {(TUESDAY, 11)},
        3: {(TUESDAY, 14)},
    }
    snapshot = _repair_snapshot(
        tuple(_repair_assignment(row, 1, row, 100 + row) for row in open_hours),
        ClassHourRules(lunch_turns=((None, ((720, 780),)),)),
        tuple(
            mark
            for row, allowed in open_hours.items()
            for mark in _closed(
                row,
                periods,
                {p for p in periods if (p.school_date, p.start_local.hour) in allowed},
            )
        ),
        hours=hours,
    )
    candidate = CandidateSchedule(
        (
            _repair_lesson(1, 1, TUESDAY, 12, 101),
            _repair_lesson(2, 2, TUESDAY, 11, 102),
            _repair_lesson(3, 3, TUESDAY, 14, 103),
        )
    )

    result = repair_class_days(snapshot, periods, candidate, weights=_WEIGHTS)

    _assert_valid(snapshot, result)
    assert _class_day_gap(snapshot, result, 1, TUESDAY) <= 60
    assert [row.minutes for row in result.unplaced] == [60]


_UNEVEN_HOURS = {
    None: ((time(8), time(9)), (time(9), time(10)), (time(10), time(12)), (time(12), time(13)))
}


def _uneven_lessons(periods, rows) -> CandidateSchedule:
    """``(unit, day offset, start hour, credit)`` rows."""
    by_start = {(p.school_date - ORIGIN, p.start_local.hour): p for p in periods}
    return CandidateSchedule(
        tuple(
            ScheduledLesson(
                number, unit, by_start[timedelta(days=day), hour], 300 + unit, credit, ()
            )
            for number, (unit, day, hour, credit) in enumerate(rows, start=1)
        )
    )


# In date order the two hour lesson takes all it can: the last lesson of the unit has
# no hours left, so the candidate leaves it out.
@pytest.mark.parametrize(
    ("rows", "pinned_day"),
    [
        (((1, 0, 10, 60), (1, 1, 8, 60), (1, 2, 8, 60)), 2),
        (
            ((1, 0, 9, 60), (1, 0, 10, 60), (1, 3, 9, 60), (2, 1, 9, 60))
            + ((2, 2, 9, 60), (2, 7, 12, 60), (2, 8, 9, 60), (2, 8, 10, 60)),
            None,
        ),
    ],
    ids=["a pinned lesson left over ends", "a day is judged as it is written"],
)
def test_a_shorter_credit_before_others_never_breaks_the_repair(rows, pinned_day) -> None:
    periods = _calendar(weeks=2, hours=_UNEVEN_HOURS)
    units = (_unit(1, 10, minutes=180), _unit(2, 10, minutes=300, subject_id=102))
    candidate = _uneven_lessons(periods, rows)
    pins = tuple(
        Pin((1,), (row.period,), 1, None, "Aula marcada")
        for row in candidate.lessons
        if pinned_day is not None and row.period.school_date == ORIGIN + timedelta(days=pinned_day)
    )
    snapshot, _ = _school_of(
        units[: len({row.assignment_id for row in candidate.lessons})],
        periods=periods,
        school_rules=SchoolRuleSet(class_hours=SHORT_RULES, pins=pins),
    )

    result = repair_class_days(snapshot, periods, candidate, deadline=monotonic() + 10)

    _assert_valid(snapshot, result)
