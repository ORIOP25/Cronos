"""Generation and recovery build timetables that keep class hours and lunch turns (Phase 4 S7)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date, time, timedelta
from time import monotonic

import pytest

from app.scheduler.domain.calendar import normalize_period
from app.scheduler.domain.candidate import (
    Assignment,
    CandidateSchedule,
    ClassBuildingDayRule,
    GridSlot,
    PlanningSnapshot,
    SchedulingStrategy,
    Unavailability,
    UnavailableResource,
)
from app.scheduler.domain.candidate_validation import accepted_short_days, validate_candidate
from app.scheduler.domain.class_day_shape import ShortDay
from app.scheduler.domain.projection import ModuleRequirement
from app.scheduler.domain.rule_primitives import ClassHourRules, SchoolRuleSet
from app.scheduler.domain.serialization import candidate_digest
from app.scheduler.infrastructure.annual_model import plan_annual_quotas
from app.scheduler.infrastructure.constructive import construct_schedule
from app.scheduler.infrastructure.placement_model import STATUS_COMPLETE, solve_placement
from app.scheduler.infrastructure.recovery_construction import construct_recovery
from app.scheduler.lab.typology import build_typology_fixture

TZ = "Europe/Lisbon"
MONDAY = date(2026, 9, 21)
WEDNESDAY = MONDAY + timedelta(days=2)
STARTS = {
    1: (540, 610, 680, 750, 820, 890, 960, 1030),  # 09:00, 10:10...
    2: (510, 580, 650, 720, 790, 860, 930, 1000),  # 08:30, 09:40...
}
TURNS = ((750, 810), (810, 870))  # 12:30-13:30 and 13:30-14:30
SHORT = ShortDay(180, 120, 180)
SHARED, OWN = 9, 10


def _clock(minute: int) -> time:
    return time(minute // 60, minute % 60)


def _school(
    hours: dict[int, list[tuple[int, int]]],
    rules: ClassHourRules | None,
    *,
    weeks: int = 3,
    origin: date = MONDAY,
    blocked_class_periods: dict[int, list[tuple[int, int]]] | None = None,
    wednesday_in_two: bool = False,
    **changes,
):
    """``hours[class]`` is ``[(teacher, hours)]``; class 2 is in building 2, the others in 1."""
    buildings = {class_id: 2 if class_id == 2 else 1 for class_id in hours}
    end = origin + timedelta(days=7 * weeks - 1)
    days = [origin + timedelta(days=i) for i in range((end - origin).days + 1)]
    days = [day for day in days if day.weekday() < 5]
    periods = tuple(
        normalize_period(day, _clock(start), _clock(start + 60), TZ, building_id=building)
        for building, starts in STARTS.items()
        for day in days
        for start in starts
    )
    assignments = tuple(
        Assignment(
            assignment_id=class_id * 100 + teacher,
            class_ids=(class_id,),
            subject_id=teacher,
            teacher_id=teacher,
            eligible_room_ids=frozenset({300 + class_id, 400 + class_id}),
            modules=(ModuleRequirement(class_id * 100 + teacher, 1, total * 60),),
        )
        for class_id, rows in sorted(hours.items())
        for teacher, total in rows
    )
    # The shared teacher teaches in both buildings and has marks in building 1 only.
    unavailable = [
        Unavailability(UnavailableResource.TEACHER, SHARED, period)
        for period in periods
        if period.building_id == 1
        and period.school_date.weekday() == 1
        and period.start_local == _clock(STARTS[1][7])
    ]
    for class_id, open_hours in (blocked_class_periods or {}).items():
        allowed = {(weekday, _clock(STARTS[1][index])) for weekday, index in open_hours}
        unavailable.extend(
            Unavailability(UnavailableResource.CLASS, class_id, period)
            for period in periods
            if period.building_id == 1
            and period.school_date.weekday() == 4
            and (4, period.start_local) not in allowed
        )
    values = {
        "strategy": SchedulingStrategy.COMPLETE_GENERATION,
        "origin": origin,
        "preferred_end_date": end,
        "hard_end_date": end,
        "timezone_name": TZ,
        "grid_slots": tuple(
            GridSlot(weekday, _clock(start), _clock(start + 60), building)
            for building, starts in STARTS.items()
            for weekday in range(5)
            for start in starts
        ),
        "assignments": assignments,
        "executed_minutes": {},
        "blocked_dates": frozenset(),
        "unavailable": tuple(unavailable),
        "class_building_ids": buildings,
        "class_building_days": (ClassBuildingDayRule(1, 2, 2, None, None),)
        if wednesday_in_two
        else (),
        "room_building": {
            **{300 + class_id: building for class_id, building in buildings.items()},
            **{400 + class_id: 2 if wednesday_in_two else b for class_id, b in buildings.items()},
        },
        "building_grid": {1: 1, 2: 2},
        "travel_minutes": 30,
        "school_rules": SchoolRuleSet.of((), rules),
    }
    values.update(changes)
    return PlanningSnapshot(**values), periods


def _minutes(candidate: CandidateSchedule, class_id: int, key) -> dict:
    total: dict = defaultdict(int)
    for lesson in candidate.lessons:
        if lesson.assignment_id // 100 == class_id:
            total[key(lesson.period.school_date)] += lesson.period.duration_minutes
    return dict(total)


def _week(day: date) -> int:
    return day.isocalendar().week


def _generate(snapshot, periods) -> CandidateSchedule:
    candidate = construct_schedule(snapshot, periods, deadline=monotonic() + 120)
    assert candidate is not None
    return _checked(snapshot, candidate)


def _solve(snapshot, periods) -> CandidateSchedule:
    """The CP route: annual quotas, then the exact placement."""
    plan = plan_annual_quotas(snapshot, periods, time_limit_seconds=30.0)
    assert plan.distribution is not None, plan.status
    outcome = solve_placement(
        snapshot, periods, distribution=plan.distribution, time_limit_seconds=60.0
    )
    assert outcome.status == STATUS_COMPLETE, outcome.message
    return _checked(snapshot, outcome.candidate)


def _checked(snapshot, candidate: CandidateSchedule) -> CandidateSchedule:
    report = validate_candidate(snapshot, candidate)
    assert report.valid, [row.message for row in report.violations[:5]]
    assert not candidate.unplaced
    return candidate


ROUTES = pytest.mark.parametrize("build", [_generate, _solve], ids=["constructive", "cp"])
WEEK_35 = ClassHourRules(max_week_minutes=2100)
TWO_CLASSES = {1: [(SHARED, 15), (OWN, 60)], 2: [(SHARED, 6)]}


@ROUTES
def test_r01_week_limit(build) -> None:
    snapshot, periods = _school(TWO_CLASSES, WEEK_35)

    candidate = build(snapshot, periods)

    weeks = _minutes(candidate, 1, _week)
    assert max(weeks.values()) == 2100
    assert sum(weeks.values()) == 75 * 60


def test_r02_day_limit() -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 15), (OWN, 45)], 2: [(SHARED, 6)]},
        ClassHourRules(max_day_minutes=420),
        weeks=2,
    )

    candidate = _generate(snapshot, periods)

    assert max(_minutes(candidate, 1, lambda day: day).values()) == 420


@ROUTES
def test_r03_no_short_friday_when_the_hours_fit_elsewhere(build) -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 10), (OWN, 21)], 2: [(SHARED, 6)]},
        ClassHourRules(short_day=SHORT),
        weeks=1,
        blocked_class_periods={1: [(4, 0)]},
    )

    candidate = build(snapshot, periods)

    assert MONDAY + timedelta(days=4) not in _minutes(candidate, 1, lambda day: day)


def test_r04_last_two_hours_are_one_exception() -> None:
    snapshot, periods = _school(
        {1: [(SHARED, 10), (OWN, 32)], 2: [(SHARED, 6)]},
        ClassHourRules(short_day=SHORT),
        weeks=2,
    )

    candidate = _generate(snapshot, periods)

    assert [row for row in accepted_short_days(snapshot, candidate) if row[0] == 1] == [
        (1, MONDAY + timedelta(days=7), 120)
    ]


@ROUTES
def test_r05_two_turns_never_leave_one_hour_alone(build) -> None:
    rules = ClassHourRules(max_day_minutes=300, short_day=SHORT, lunch_turns=((1, TURNS),))
    snapshot, periods = _school({1: [(SHARED, 10), (OWN, 30)], 2: [(SHARED, 6)]}, rules, weeks=2)

    candidate = build(snapshot, periods)

    days: dict[date, list[int]] = defaultdict(list)
    for lesson in candidate.lessons:
        if lesson.assignment_id // 100 == 1:
            days[lesson.period.school_date].append(lesson.period.start_local.hour * 60)
    for starts in days.values():
        morning = sum(1 for start in starts if start < 780)
        afternoon = len(starts) - morning
        if morning and afternoon:
            assert min(morning, afternoon) >= 2, days
    assert sum(len(starts) for starts in days.values()) == 40


def test_r30_both_buildings_add_to_one_limit() -> None:
    rules = ClassHourRules(max_day_minutes=420, max_week_minutes=2100)
    snapshot, periods = _school(TWO_CLASSES, rules, wednesday_in_two=True)

    candidate = _generate(snapshot, periods)

    assert any(
        lesson.period.building_id == 2 and lesson.assignment_id // 100 == 1
        for lesson in candidate.lessons
    )
    assert max(_minutes(candidate, 1, lambda day: day).values()) <= 420
    assert max(_minutes(candidate, 1, _week).values()) == 2100


@ROUTES
def test_r32_iso_week_split_between_solver_windows(build) -> None:
    snapshot, periods = _school(TWO_CLASSES, WEEK_35, origin=WEDNESDAY, weeks=4)

    candidate = build(snapshot, periods)

    weeks = _minutes(candidate, 1, _week)
    assert max(weeks.values()) <= 2100
    assert sum(weeks.values()) == 75 * 60


def test_r42_no_rules_keeps_the_same_candidate() -> None:
    fixture = build_typology_fixture(6)

    candidate = construct_schedule(fixture.snapshot, fixture.periods)

    assert candidate_digest(candidate) == (
        "6672871fcd2ce65a59ca790ccd2fbcccd798a38dc672efab10f04815a5eec247"
    )


def test_recovery_applies_a_limit_switched_on_after_publishing() -> None:
    snapshot, periods = _school(TWO_CLASSES, None)
    published = _generate(snapshot, periods)
    protected = tuple(lesson for lesson in published.lessons if lesson.period.school_date == MONDAY)
    rules = ClassHourRules(max_day_minutes=420, short_day=SHORT)
    updated = replace(
        snapshot,
        strategy=SchedulingStrategy.ADAPTIVE_RECOVERY,
        protected_lessons=protected,
        baseline_lessons=published.lessons,
        school_rules=SchoolRuleSet.of((), rules),
    )

    candidate = construct_recovery(updated, periods, deadline=monotonic() + 120)

    assert candidate is not None
    _checked(updated, candidate)
    positions = {(row.assignment_id, row.period, row.room_id) for row in candidate.lessons}
    assert all((row.assignment_id, row.period, row.room_id) in positions for row in protected)
    before = _days(published)
    after = _days(candidate)
    complying = [key for key, rows in before.items() if 3 <= len(rows) <= 7]
    assert complying
    assert all(before[key] <= after[key] for key in complying)


def _days(candidate: CandidateSchedule) -> dict:
    days: dict = defaultdict(set)
    for row in candidate.lessons:
        days[(row.assignment_id // 100, row.period.school_date)].add(
            (row.assignment_id, row.period.start_utc)
        )
    return days
